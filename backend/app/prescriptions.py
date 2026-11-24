from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import Field
from sqlalchemy import delete, func, select

from app.core import (
    Db,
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
    require,
)
from app.encounters import owned_encounter
from app.identity import Current, need
from app.models import Medication, Prescription, PrescriptionLine

router = APIRouter(tags=["Đơn thuốc"])
EDITABLE = ("IN_EXAM", "WAITING_CLS", "CLINICAL_DONE")
EFFECTIVE = ("CONFIRMED", "HANDED_OVER")


class MedicationLine(Input):
    medication_id: int = Field(gt=0)
    dose: str = Field(min_length=1, max_length=100)
    route: str = Field(min_length=1, max_length=100)
    frequency: str = Field(min_length=1, max_length=100)
    duration: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=99999, strict=True)
    instructions: str = Field(default="", max_length=500)


class PrescriptionInput(Input):
    items: list[MedicationLine] = Field(min_length=1, max_length=30)


class PrescriptionEdit(PrescriptionInput, Version):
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
        "doctor_id": row.doctor_id, "version": row.version, "replaces_id": row.replaces_id,
        "reason": row.reason, "confirmed_at": row.confirmed_at, "handed_over_at": row.handed_over_at,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "items": [{
            "id": item.id, "medication_id": item.medication_id, "medication_name": item.medication_name,
            "strength": item.strength, "dose": item.dose, "route": item.route, "frequency": item.frequency,
            "duration": item.duration, "quantity": item.quantity, "instructions": item.instructions,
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
    medications = active_medications(db, [item.medication_id for item in items])
    db.add_all([
        PrescriptionLine(
            prescription_id=prescription_id, medication_name=medications[item.medication_id].name,
            strength=medications[item.medication_id].strength, **item.model_dump(),
        ) for item in items
    ])


def access_prescription(db, actor, prescription_id, expected_version=None):
    encounter_id = db.scalar(select(Prescription.encounter_id).where(Prescription.id == prescription_id))
    if encounter_id is None:
        missing("Đơn thuốc")
    encounter = owned_encounter(db, actor, encounter_id, lock=expected_version is not None)
    row = db.get(Prescription, prescription_id, populate_existing=True)
    if expected_version is not None:
        require(encounter.status in EDITABLE, "Lượt khám chưa bắt đầu hoặc đã kết thúc.")
        checked_version(row, expected_version)
    return row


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
        "id": row.id, "code": row.code, "name": row.name, "strength": row.strength, "form": row.form, "active": row.active,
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


@router.post("/encounters/{encounter_id}/prescriptions", status_code=201)
def create_prescription(encounter_id: int, body: PrescriptionInput, request: Request, db: Db, actor: Current):
    encounter = owned_encounter(db, actor, encounter_id, lock=True)
    require(encounter.status in ("IN_EXAM", "WAITING_CLS"), "Chỉ lập đơn mới khi lượt đang khám.")
    row = Prescription(
        code=code("DT"), encounter_id=encounter.id, doctor_id=encounter.doctor_id, status="DRAFT",
    )
    db.add(row)
    db.flush()
    add_lines(db, row.id, body.items)
    prescription_audit(db, request, actor, row, "PRESCRIPTION_CREATED", item_count=len(body.items))
    db.commit()
    return prescription_view(db, row)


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
def confirm_prescription(prescription_id: int, body: Version, request: Request, db: Db, actor: Current):
    row = access_prescription(db, actor, prescription_id, body.expected_version)
    require(row.status == "DRAFT", "Chỉ được xác nhận đơn thuốc nháp.")
    lines = lines_for(db, row.id)
    require(lines, "Đơn thuốc cần ít nhất một dòng thuốc.")
    active_medications(db, [line.medication_id for line in lines])
    if row.replaces_id is not None:
        previous = db.get(Prescription, row.replaces_id)
        require(previous.encounter_id == row.encounter_id and previous.status in EFFECTIVE, "Đơn gốc đã thay đổi.")
        previous_status = previous.status
        previous.status = "REPLACED"
        bump(previous)
        prescription_audit(db, request, actor, previous, "PRESCRIPTION_SUPERSEDED", {"status": previous_status}, row.reason)
    row.status = "CONFIRMED"
    row.confirmed_at = now()
    bump(row)
    prescription_audit(db, request, actor, row, "PRESCRIPTION_CONFIRMED", {"status": "DRAFT"}, item_count=len(lines))
    db.commit()
    return prescription_view(db, row, lines)


@router.post("/prescriptions/{prescription_id}/handover")
def handover_prescription(prescription_id: int, body: Version, request: Request, db: Db, actor: Current):
    row = access_prescription(db, actor, prescription_id, body.expected_version)
    require(row.status == "CONFIRMED", "Chỉ được bàn giao đơn đã xác nhận.")
    row.status = "HANDED_OVER"
    row.handed_over_at = now()
    bump(row)
    prescription_audit(db, request, actor, row, "PRESCRIPTION_HANDED_OVER", {"status": "CONFIRMED"})
    db.commit()
    return prescription_view(db, row)


def replacement_draft(db, row):
    return db.scalar(select(Prescription.id).where(
        Prescription.replaces_id == row.id, Prescription.status == "DRAFT",
    ).limit(1))


@router.post("/prescriptions/{prescription_id}/replace", status_code=201)
def replace_prescription(prescription_id: int, body: Reason, request: Request, db: Db, actor: Current):
    previous = access_prescription(db, actor, prescription_id, body.expected_version)
    require(previous.status in EFFECTIVE, "Chỉ được thay thế đơn đã xác nhận hoặc đã bàn giao.")
    require(replacement_draft(db, previous) is None, "Đã có bản thay thế nháp cho đơn này.")
    original = prescription_view(db, previous)
    row = Prescription(
        code=code("DT"), encounter_id=previous.encounter_id, doctor_id=previous.doctor_id,
        status="DRAFT", replaces_id=previous.id, reason=body.reason,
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
    db.commit()
    return prescription_view(db, row)


@router.post("/prescriptions/{prescription_id}/cancel")
def cancel_prescription(prescription_id: int, body: Reason, request: Request, db: Db, actor: Current):
    row = access_prescription(db, actor, prescription_id, body.expected_version)
    require(row.status in ("DRAFT", "CONFIRMED"), "Trạng thái hiện tại không cho phép hủy đơn.")
    require(replacement_draft(db, row) is None, "Hãy xử lý bản thay thế nháp trước khi hủy đơn gốc.")
    before = {"status": row.status, "version": row.version, "reason": row.reason}
    row.status = "CANCELLED"
    if row.replaces_id is None:
        row.reason = body.reason
    bump(row)
    prescription_audit(db, request, actor, row, "PRESCRIPTION_CANCELLED", before, body.reason)
    db.commit()
    return prescription_view(db, row)
