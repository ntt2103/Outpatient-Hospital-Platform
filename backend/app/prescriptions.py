from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import delete, func, select

from app.core import (
    Db,
    IdempotencyKey,
    Input,
    Paging,
    Problem,
    Reason,
    Version,
    audit,
    bump,
    checked_version,
    code,
    missing,
    now,
    once,
    require,
)
from app.encounters import owned_encounter
from app.identity import Current, need
from app.models import Doctor, Encounter, Medication, Patient, Prescription, PrescriptionLine, User

router = APIRouter(tags=["Đơn thuốc"])
EDITABLE = ("IN_EXAM", "WAITING_CLS", "CLINICAL_DONE")
EFFECTIVE = ("CONFIRMED", "HANDED_OVER")


class MedicationLine(Input):
    medication_id: int = Field(gt=0)
    dose: str = Field(default="", max_length=100)
    route: str = Field(default="", max_length=100)
    frequency: str = Field(default="", max_length=100)
    duration_days: int | None = Field(default=None, ge=1, le=365, strict=True)
    quantity: int = Field(gt=0, le=100000, strict=True)
    instructions: str = Field(default="", max_length=500)
    line_note: str | None = Field(default=None, max_length=500)


class PrescriptionInput(Input):
    items: list[MedicationLine] = Field(default_factory=list, max_length=50)


class PrescriptionEdit(PrescriptionInput, Version):
    pass


class PrescriptionConfirmation(Version):
    expected_encounter_version: int | None = Field(default=None, ge=1)


class PrescriptionAmendment(Reason, PrescriptionConfirmation):
    pass


def lines_for(db, prescription_id):
    return db.scalars(
        select(PrescriptionLine).where(PrescriptionLine.prescription_id == prescription_id)
        .order_by(PrescriptionLine.id)
    ).all()


def prescription_view(db, row, lines=None):
    if lines is None:
        lines = lines_for(db, row.id)
    return {
        "id": row.id, "code": row.code, "status": row.status, "encounter_id": row.encounter_id,
        "doctor_id": row.doctor_id, "version": row.version, "revision_no": row.revision_no, "replaces_id": row.replaces_id,
        "confirmed_by": row.confirmed_by, "handed_over_by": row.handed_over_by,
        "reason": row.reason, "terminal_reason": row.terminal_reason,
        "confirmed_at": row.confirmed_at, "handed_over_at": row.handed_over_at,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "items": [{
            "id": item.id, "medication_id": item.medication_id, "medication_name": item.medication_name,
            "strength": item.strength, "dose": item.dose, "route": item.route, "frequency": item.frequency,
            "form": item.form, "dispensing_unit": item.dispensing_unit,
            "duration": item.duration, "duration_days": item.duration_days, "quantity": item.quantity,
            "instructions": item.instructions, "line_note": item.line_note,
        } for item in lines],
    }


def active_medications(db, ids):
    meds = {
        med.id: med for med in db.scalars(select(Medication).where(
            Medication.id.in_(ids), Medication.active.is_(True),
        ).with_for_update(read=True))
    }
    if len(meds) != len(set(ids)):
        raise Problem(422, "MEDICATION_INACTIVE", "Có thuốc không tồn tại hoặc đã ngừng sử dụng.", {
            "items": "Chọn thuốc đang sử dụng trong danh mục.",
        })
    return meds


def add_lines(db, prescription_id, items):
    require_repeat_notes(items)
    medications = active_medications(db, [item.medication_id for item in items])
    for item in items:
        medication = medications[item.medication_id]
        db.add(PrescriptionLine(
            prescription_id=prescription_id, medication_name=medication.name, strength=medication.strength,
            form=medication.form, dispensing_unit=medication.dispensing_unit,
            duration=f"{item.duration_days} ngày" if item.duration_days is not None else "", **item.model_dump(),
        ))


def require_repeat_notes(items):
    seen = set()
    fields = {}
    for index, item in enumerate(items):
        if item.medication_id in seen and not (item.line_note or "").strip():
            fields[f"items.{index}.line_note"] = "Ghi lý do kê thêm dòng cho cùng thuốc."
        seen.add(item.medication_id)
    if fields:
        raise Problem(422, "PRESCRIPTION_DUPLICATE_MEDICATION", "Thuốc xuất hiện nhiều lần trong đơn.", fields)


def find_prescription(db, encounter_id, statuses, except_id=0):
    return db.scalar(select(Prescription.id).where(
        Prescription.encounter_id == encounter_id, Prescription.status.in_(statuses), Prescription.id != except_id,
    ).limit(1))


def next_revision(db, encounter_id):
    return 1 + (db.scalar(select(func.max(Prescription.revision_no)).where(Prescription.encounter_id == encounter_id)) or 0)


def access_prescription(db, actor, prescription_id, expected_version=None, *, lock=False):
    encounter_id = db.scalar(select(Prescription.encounter_id).where(Prescription.id == prescription_id))
    if encounter_id is None:
        missing("Đơn thuốc")
    encounter = owned_encounter(db, actor, encounter_id, lock=lock or expected_version is not None)
    row = db.get(Prescription, prescription_id, populate_existing=True)
    if expected_version is not None:
        check_prescription_edit(encounter, row, expected_version)
    return row


def check_prescription_edit(encounter, row, expected_version, *, allow_completed=False):
    require(encounter.status in EDITABLE or (allow_completed and encounter.status == "COMPLETED"),
            "Lượt khám chưa bắt đầu hoặc đã kết thúc.")
    checked_version(row, expected_version)


def prescription_audit(db, request, actor, row, action, before=None, reason=None, item_count=None):
    after = {"code": row.code, "status": row.status, "version": row.version, "replaces_id": row.replaces_id}
    if item_count is not None:
        after["item_count"] = item_count
    audit(
        db, request, actor.user.id, action, "prescription", row.id, encounter_id=row.encounter_id,
        before=before, after=after, reason=reason,
    )


@router.get("/medications")
def medication_catalog(db: Db, actor: Current, paging: Paging, q: Annotated[str, Query(max_length=120)] = ""):
    need(actor, "DOCTOR")
    query = select(Medication).where(Medication.active.is_(True))
    if (q := q.strip()):
        query = query.where(Medication.name.icontains(q, autoescape=True) | Medication.code.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(paging.apply(query.order_by(Medication.name, Medication.id)))
    return paging.pack([{
        "id": row.id, "code": row.code, "name": row.name, "strength": row.strength, "form": row.form,
        "dispensing_unit": row.dispensing_unit, "active": row.active,
    } for row in rows], total)


@router.get("/encounters/{encounter_id}/prescriptions")
def list_prescriptions(encounter_id: int, db: Db, actor: Current, paging: Paging):
    owned_encounter(db, actor, encounter_id)
    filters = Prescription.encounter_id == encounter_id
    total = db.scalar(select(func.count(Prescription.id)).where(filters))
    rows = db.scalars(paging.apply(
        select(Prescription).where(filters).order_by(Prescription.id.desc()),
    )).all()
    lines_by_prescription = {row.id: [] for row in rows}
    if rows:
        for line in db.scalars(select(PrescriptionLine).where(
            PrescriptionLine.prescription_id.in_(lines_by_prescription),
        ).order_by(PrescriptionLine.id)):
            lines_by_prescription[line.prescription_id].append(line)
    return paging.pack([prescription_view(db, row, lines_by_prescription[row.id]) for row in rows], total)


@router.get("/prescriptions/{prescription_id}")
def read_prescription(prescription_id: int, db: Db, actor: Current):
    return prescription_view(db, access_prescription(db, actor, prescription_id))


def prescription_header(db, row, doctor_name):
    encounter = db.get(Encounter, row.encounter_id)
    patient = db.get(Patient, encounter.patient_id)
    return jsonable_encoder({
        "clinic_name": "Phòng khám ngoại trú", "encounter_code": encounter.code, "patient_code": patient.code,
        "patient_name": patient.full_name, "patient_dob": patient.dob, "doctor_name": doctor_name,
        "document_date": row.confirmed_at or row.created_at,
    })


@router.get("/prescriptions/{prescription_id}/print")
def print_prescription(prescription_id: int, db: Db, actor: Current):
    row = access_prescription(db, actor, prescription_id)
    header = row.document_snapshot
    if header is None:
        doctor_name = db.scalar(select(User.display_name).join(Doctor, Doctor.user_id == User.id).where(Doctor.id == row.doctor_id))
        header = prescription_header(db, row, doctor_name)
    return {
        **prescription_view(db, row), **header,
        "snapshot_status": "RECORDED" if row.document_snapshot else "LEGACY" if row.confirmed_at else "UNSIGNED",
    }


@router.post("/encounters/{encounter_id}/prescriptions", status_code=201)
def create_prescription(encounter_id: int, body: PrescriptionInput, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    encounter = owned_encounter(db, actor, encounter_id, lock=True)

    def command():
        require(encounter.status in ("IN_EXAM", "WAITING_CLS"), "Chỉ lập đơn mới khi lượt đang khám.")
        require(find_prescription(db, encounter.id, ("DRAFT",)) is None, "Lượt đã có đơn nháp.", "PRESCRIPTION_DRAFT_EXISTS")
        require(find_prescription(db, encounter.id, EFFECTIVE) is None, "Dùng chức năng thay thế đơn đang hiệu lực.", "PRESCRIPTION_EXISTS")
        row = Prescription(code=code("DT"), encounter_id=encounter.id, doctor_id=encounter.doctor_id, status="DRAFT",
                           revision_no=next_revision(db, encounter.id))
        db.add(row)
        db.flush()
        add_lines(db, row.id, body.items)
        prescription_audit(db, request, actor, row, "PRESCRIPTION_CREATED", item_count=len(body.items))
        return prescription_view(db, row)

    return once(db, request, actor.user.id, f"prescription:create:{encounter.id}", key, body, command)


@router.patch("/prescriptions/{prescription_id}")
def edit_prescription(prescription_id: int, body: PrescriptionEdit, request: Request, db: Db, actor: Current):
    row = access_prescription(db, actor, prescription_id, body.expected_version)
    require(row.status == "DRAFT", "Chỉ được sửa đơn thuốc nháp.")
    old_lines = lines_for(db, row.id)
    before = {"status": row.status, "version": row.version, "item_count": len(old_lines)}
    db.execute(delete(PrescriptionLine).where(PrescriptionLine.prescription_id == row.id))
    add_lines(db, row.id, body.items)
    bump(row)
    prescription_audit(db, request, actor, row, "PRESCRIPTION_EDITED", before, item_count=len(body.items))
    db.commit()
    return prescription_view(db, row)


@router.post("/prescriptions/{prescription_id}/confirm")
def confirm_prescription(prescription_id: int, body: PrescriptionConfirmation, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    row = access_prescription(db, actor, prescription_id, lock=True)
    encounter = db.get(Encounter, row.encounter_id)

    def command():
        check_prescription_edit(encounter, row, body.expected_version)
        if body.expected_encounter_version is not None:
            checked_version(encounter, body.expected_encounter_version)
        require(row.status == "DRAFT", "Chỉ được xác nhận đơn thuốc nháp.")
        lines = lines_for(db, row.id)
        if not lines:
            raise Problem(422, "PRESCRIPTION_EMPTY", "Đơn thuốc cần ít nhất một dòng thuốc.")
        for index, line in enumerate(lines):
            if not line.duration_days or any(not getattr(line, field).strip() for field in ("dose", "route", "frequency")):
                raise Problem(422, "PRESCRIPTION_INCOMPLETE", f"Dòng thuốc {index + 1} cần đủ liều, đường dùng, tần suất và số ngày.")
        require_repeat_notes(lines)
        require(
            find_prescription(db, row.encounter_id, EFFECTIVE, except_id=row.replaces_id or 0) is None,
            "Lượt còn đơn hiệu lực khác cần xử lý.", "PRESCRIPTION_EXISTS",
        )
        active_medications(db, [line.medication_id for line in lines])
        if row.replaces_id is not None:
            previous = db.get(Prescription, row.replaces_id)
            require(previous.encounter_id == row.encounter_id and previous.status in EFFECTIVE, "Đơn gốc đã thay đổi.")
            previous_status = previous.status
            previous.status = "SUPERSEDED"
            previous.terminal_reason = row.reason
            bump(previous)
            prescription_audit(db, request, actor, previous, "PRESCRIPTION_SUPERSEDED", {"status": previous_status}, row.reason)
            db.flush()
        row.status = "CONFIRMED"
        row.confirmed_at = now()
        row.confirmed_by = actor.user.id
        row.document_snapshot = prescription_header(db, row, actor.user.display_name)
        bump(row)
        prescription_audit(db, request, actor, row, "PRESCRIPTION_CONFIRMED", {"status": "DRAFT"}, item_count=len(lines))
        return prescription_view(db, row, lines)

    return once(db, request, actor.user.id, f"prescription:confirm:{prescription_id}", key, body, command)


@router.post("/prescriptions/{prescription_id}/handover")
def handover_prescription(prescription_id: int, body: Version, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    row = access_prescription(db, actor, prescription_id, lock=True)
    encounter = db.get(Encounter, row.encounter_id)

    def command():
        check_prescription_edit(encounter, row, body.expected_version, allow_completed=True)
        require(row.status == "CONFIRMED", "Chỉ được bàn giao đơn đã xác nhận.")
        row.status = "HANDED_OVER"
        row.handed_over_at = now()
        row.handed_over_by = actor.user.id
        bump(row)
        prescription_audit(db, request, actor, row, "PRESCRIPTION_HANDED_OVER", {"status": "CONFIRMED"})
        return prescription_view(db, row)

    return once(db, request, actor.user.id, f"prescription:handover:{prescription_id}", key, body, command)


def replacement_draft(db, row):
    return db.scalar(select(Prescription.id).where(
        Prescription.replaces_id == row.id, Prescription.status == "DRAFT",
    ).limit(1))


@router.post("/prescriptions/{prescription_id}/replace", status_code=201)
@router.post("/prescriptions/{prescription_id}/amendments", status_code=201)
def replace_prescription(prescription_id: int, body: PrescriptionAmendment, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    previous = access_prescription(db, actor, prescription_id, lock=True)
    encounter = db.get(Encounter, previous.encounter_id)

    def command():
        check_prescription_edit(encounter, previous, body.expected_version, allow_completed=True)
        if body.expected_encounter_version is not None:
            checked_version(encounter, body.expected_encounter_version)
        require(previous.status in EFFECTIVE, "Chỉ được thay thế đơn đã xác nhận hoặc đã bàn giao.")
        require(find_prescription(db, previous.encounter_id, ("DRAFT",)) is None, "Hãy xử lý bản nháp hiện có trước khi thay thế.")
        original = prescription_view(db, previous)
        row = Prescription(
            code=code("DT"), encounter_id=previous.encounter_id, doctor_id=encounter.doctor_id,
            status="DRAFT", replaces_id=previous.id, reason=body.reason, revision_no=next_revision(db, previous.encounter_id),
        )
        db.add(row)
        db.flush()
        for line in original["items"]:
            details = {field: value for field, value in line.items() if field != "id"}
            db.add(PrescriptionLine(prescription_id=row.id, **details))
        bump(previous)
        prescription_audit(
            db, request, actor, row, "PRESCRIPTION_REVISED", {"id": previous.id, "status": previous.status}, body.reason,
            item_count=len(original["items"]),
        )
        if encounter.status in {"CLINICAL_DONE", "COMPLETED"}:
            open_clinical_review(db, request, actor, encounter, body.reason, "PRESCRIPTION_CHANGE")
        return prescription_view(db, row)

    return once(db, request, actor.user.id, f"prescription:amend:{prescription_id}", key, body, command)


@router.post("/prescriptions/{prescription_id}/cancel")
def cancel_prescription(prescription_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    row = access_prescription(db, actor, prescription_id, lock=True)
    encounter = db.get(Encounter, row.encounter_id)

    def command():
        check_prescription_edit(encounter, row, body.expected_version, allow_completed=True)
        require(row.status in ("DRAFT", *EFFECTIVE), "Trạng thái hiện tại không cho phép hủy đơn.")
        require(replacement_draft(db, row) is None, "Hãy xử lý bản thay thế nháp trước khi hủy đơn gốc.")
        before = {"status": row.status, "version": row.version, "reason": row.reason}
        row.status = "DISCARDED" if row.status == "DRAFT" else "CANCELLED"
        row.terminal_reason = body.reason
        bump(row)
        action = "PRESCRIPTION_DISCARDED" if row.status == "DISCARDED" else "PRESCRIPTION_CANCELLED"
        prescription_audit(db, request, actor, row, action, before, body.reason)
        if row.status == "CANCELLED" and encounter.status in {"CLINICAL_DONE", "COMPLETED"}:
            open_clinical_review(db, request, actor, encounter, body.reason, "PRESCRIPTION_CHANGE")
        return prescription_view(db, row)

    return once(db, request, actor.user.id, f"prescription:cancel:{prescription_id}", key, body, command)
