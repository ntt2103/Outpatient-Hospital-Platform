from typing import Literal

from fastapi import APIRouter, Request
from pydantic import AliasChoices, Field
from sqlalchemy import func, select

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
    missing,
    now,
    once,
    require,
)
from app.encounters import owned_encounter, transition
from app.identity import CLS_ROLES, Current, need
from app.models import (
    ClinicalReviewTask,
    Encounter,
    MedicalRecord,
    MedicalResultRef,
    MedicalVersion,
    Patient,
    Prescription,
    Result,
    Service,
    ServiceItem,
    ServiceOrder,
)
from app.patients import doctor_treatment_scope

router = APIRouter(tags=["Hồ sơ khám"])
EDITABLE = ("IN_EXAM", "WAITING_CLS", "CLINICAL_DONE")
CONTENT_FIELDS = {
    "symptoms", "exam_notes", "diagnoses", "vitals", "allergy_status", "allergy_notes", "conclusion",
    "disposition", "follow_up", "no_diagnosis_reason",
}


class Diagnosis(Input):
    code: str | None = Field(default=None, max_length=20)
    description: str = Field(min_length=1, max_length=255, validation_alias=AliasChoices("name", "description"))
    is_primary: bool = False


class Vitals(Input):
    temperature_c: float | None = Field(default=None, strict=True, ge=0, le=60)
    pulse_bpm: float | None = Field(default=None, strict=True, gt=0)
    systolic_bp: float | None = Field(default=None, strict=True, gt=0)
    diastolic_bp: float | None = Field(default=None, strict=True, gt=0)
    spo2_percent: float | None = Field(default=None, strict=True, ge=0, le=100)
    weight_kg: float | None = Field(default=None, strict=True, gt=0)
    height_cm: float | None = Field(default=None, strict=True, gt=0)


class MedicalDraft(Input):
    expected_version: int = Field(default=0, ge=0)
    symptoms: str = Field(default="", max_length=8000)
    exam_notes: str = Field(default="", max_length=8000)
    diagnoses: list[Diagnosis] = Field(default_factory=list, max_length=20)
    vitals: Vitals = Field(default_factory=Vitals)
    allergy_status: Literal["UNKNOWN", "NONE_KNOWN", "HAS_ALLERGIES"] = "UNKNOWN"
    allergy_notes: str | None = Field(default=None, max_length=1000)
    conclusion: str = Field(default="", max_length=8000)
    disposition: Literal["COMPLETED", "LEFT_EARLY", "REFERRED"] | None = None
    follow_up: str | None = Field(default=None, max_length=1000)
    no_diagnosis_reason: str | None = Field(default=None, max_length=500)


class MedicalAmendment(Input):
    expected_encounter_version: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=500)


def versions_for(db, record_id):
    return db.scalars(
        select(MedicalVersion).where(MedicalVersion.record_id == record_id)
        .order_by(MedicalVersion.version_no.desc())
    ).all()


def version_view(row, result_ids):
    return {
        **{field: getattr(row, field) for field in CONTENT_FIELDS},
        "id": row.id, "version": row.version, "version_no": row.version_no, "status": row.status, "revision_reason": row.revision_reason,
        "supersedes_id": row.supersedes_id, "discard_reason": row.discard_reason,
        "result_version_ids": result_ids, "review_note": row.review_note,
        "author_id": row.author_id, "confirmed_by": row.confirmed_by, "confirmed_at": row.confirmed_at,
        "created_at": row.created_at, "updated_at": row.updated_at,
    }


def medical_versions_view(db, rows):
    refs = {row.id: [] for row in rows}
    if refs:
        query = select(MedicalResultRef.record_version_id, MedicalResultRef.result_version_id).where(
            MedicalResultRef.record_version_id.in_(refs),
        ).order_by(MedicalResultRef.result_version_id)
        for version_id, result_id in db.execute(query):
            refs[version_id].append(result_id)
    return [version_view(row, refs[row.id]) for row in rows]


def record_view(db, encounter_id, record=None):
    versions = medical_versions_view(db, versions_for(db, record.id)) if record else []
    reviews = db.scalars(select(ClinicalReviewTask).where(
        ClinicalReviewTask.encounter_id == encounter_id, ClinicalReviewTask.status == "OPEN",
    ).order_by(ClinicalReviewTask.id)).all()
    return {
        "id": record.id if record else None, "encounter_id": encounter_id, "version": record.version if record else 0,
        "draft": next((row for row in versions if row["status"] == "DRAFT"), None),
        "current": next((row for row in versions if row["status"] == "CONFIRMED"), None),
        "history": versions,
        "effective_results": effective_results(db, encounter_id),
        "review_tasks": [{"id": row.id, "item_id": row.item_id, "cause_type": row.cause_type,
                          "target_result_id": row.target_result_id, "reason": row.reason} for row in reviews],
    }


def record_for(db, encounter_id):
    return db.scalar(select(MedicalRecord).where(MedicalRecord.encounter_id == encounter_id))


def effective_results(db, encounter_id):
    from app.cls import item_service_name

    query = (
        select(Result.id, Result.version_no, item_service_name().label("service_name"))
        .join(ServiceItem, ServiceItem.id == Result.item_id)
        .join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
        .join(Service, Service.id == ServiceItem.service_id)
        .where(ServiceOrder.encounter_id == encounter_id, ServiceOrder.sent_at.is_not(None),
               ServiceItem.status != "CANCELLED", Result.status == "CONFIRMED")
        .order_by(Result.id)
    )
    return [dict(row) for row in db.execute(query).mappings()]


def open_clinical_review(
    db, request, actor, encounter, reason, cause_type, *, item_id=None, result_id=None, waiting=False, automatic=True,
):
    require(encounter.status in {*EDITABLE, "COMPLETED"}, "Lượt khám chưa bắt đầu hoặc đã hủy.")
    same_task = ClinicalReviewTask.item_id == item_id
    if item_id is None:
        same_task = same_task & (ClinicalReviewTask.cause_type == cause_type)
    task = db.scalar(select(ClinicalReviewTask).where(
        ClinicalReviewTask.encounter_id == encounter.id, ClinicalReviewTask.status == "OPEN", same_task,
    ))
    if task:
        task.status = "SUPERSEDED"
        task.resolved_at = now()
        db.flush()
    task = ClinicalReviewTask(
        encounter_id=encounter.id, item_id=item_id, target_result_id=result_id,
        cause_type=cause_type, reason=reason, opened_by=actor.user.id,
    )
    db.add(task)
    encounter.needs_clinical_review = True
    if encounter.status in {"COMPLETED", "CLINICAL_DONE"} or (waiting and encounter.status == "IN_EXAM"):
        transition(db, request, actor, encounter, "WAITING_CLS" if waiting else "IN_EXAM", reason, automatic=automatic)
    else:
        bump(encounter)
    db.flush()
    audit(
        db, request, actor.user.id, "CLINICAL_REVIEW_OPENED", "clinical_review", task.id, encounter_id=encounter.id,
        after={"cause_type": cause_type, "item_id": item_id, "target_result_id": result_id}, reason=reason,
    )


def checked_clinical_results(db, encounter_id, supplied_ids):
    latest_ids = [row["id"] for row in effective_results(db, encounter_id)]
    require(sorted(supplied_ids) == latest_ids, "Kết quả CLS đã thay đổi. Hãy tải lại và rà soát phiên bản hiện hành.",
            "RESULT_VERSION_CHANGED")
    return latest_ids


def apply_result_review(db, actor, encounter, reviewed, result_ids, note):
    db.add_all(MedicalResultRef(record_version_id=reviewed.id, result_version_id=result_id) for result_id in result_ids)
    for task in db.scalars(select(ClinicalReviewTask).where(
        ClinicalReviewTask.encounter_id == encounter.id, ClinicalReviewTask.status == "OPEN",
    )):
        task.status, task.resolved_at, task.resolved_by, task.resolution_note = "RESOLVED", now(), actor.user.id, note
    encounter.needs_clinical_review = False


def finish_result_review(db, request, actor, encounter, supplied_ids, note, force=False):
    latest_ids = checked_clinical_results(db, encounter.id, supplied_ids)
    record = record_for(db, encounter.id)
    versions = versions_for(db, record.id)
    current = next(row for row in versions if row.status == "CONFIRMED")
    prior_ids = db.scalars(select(MedicalResultRef.result_version_id).where(
        MedicalResultRef.record_version_id == current.id,
    ).order_by(MedicalResultRef.result_version_id)).all()
    if not force and not encounter.needs_clinical_review and prior_ids == latest_ids:
        return
    if not note:
        raise Problem(422, "CLINICAL_REVIEW_NOTE_REQUIRED", "Ghi nhận kết quả rà soát trước khi chốt chuyên môn.", {
            "review_note": "Nhập ghi chú rà soát.",
        })

    current.status = "SUPERSEDED"
    db.flush()
    reviewed_at = now()
    reviewed = MedicalVersion(
        record_id=record.id, version_no=versions[0].version_no + 1, status="CONFIRMED",
        **{field: getattr(current, field) for field in CONTENT_FIELDS},
        supersedes_id=current.id, author_id=actor.user.id, confirmed_by=actor.user.id,
        confirmed_at=reviewed_at, review_note=note,
    )
    db.add(reviewed)
    db.flush()
    apply_result_review(db, actor, encounter, reviewed, latest_ids, note)
    bump(record)
    audit(
        db, request, actor.user.id, "CLINICAL_REVIEW_CONFIRMED", "medical_record", record.id, encounter_id=encounter.id,
        before={"version_no": current.version_no}, after={"version_no": reviewed.version_no, "result_ids": latest_ids}, reason=note,
    )


def validate_confirmation(draft):
    fields = {}
    if not draft.conclusion:
        fields["conclusion"] = "Ghi kết luận chuyên môn."
    if not draft.disposition:
        fields["disposition"] = "Chọn tình trạng kết thúc khám."
    if draft.allergy_status == "HAS_ALLERGIES" and not draft.allergy_notes:
        fields["allergy_notes"] = "Ghi thông tin dị ứng đã biết."
    if draft.disposition == "LEFT_EARLY":
        if not draft.diagnoses and not draft.no_diagnosis_reason:
            fields["no_diagnosis_reason"] = "Ghi lý do chưa có chẩn đoán."
    else:
        if not draft.symptoms:
            fields["symptoms"] = "Ghi triệu chứng đã khai thác."
        if not draft.exam_notes:
            fields["exam_notes"] = "Ghi nội dung khám."
    if (draft.diagnoses or draft.disposition != "LEFT_EARLY") and sum(item["is_primary"] for item in draft.diagnoses) != 1:
        fields["diagnoses"] = "Cần đúng một chẩn đoán chính."
    if fields:
        raise Problem(422, "MEDICAL_RECORD_INCOMPLETE", "Hồ sơ chưa đủ nội dung để xác nhận.", fields)


def clinical_blockers(db, encounter_id, include_review=True):
    from app.cls import cls_blockers

    blockers = cls_blockers(db, encounter_id, include_drafts=True)
    record = record_for(db, encounter_id)
    states = {row.status for row in versions_for(db, record.id)} if record else set()
    if "CONFIRMED" not in states:
        blockers.append("Hồ sơ khám chưa được xác nhận.")
    if "DRAFT" in states:
        blockers.append("Hồ sơ khám còn bản nháp.")
    if include_review and db.get(Encounter, encounter_id).needs_clinical_review:
        blockers.append("Bác sĩ cần xác nhận đã rà soát chuyên môn.")
    if db.scalar(select(Prescription.id).where(
        Prescription.encounter_id == encounter_id, Prescription.status == "DRAFT",
    ).limit(1)):
        blockers.append("Còn đơn thuốc nháp.")
    return blockers


def editable(encounter):
    require(encounter.status in EDITABLE, "Lượt khám chưa bắt đầu hoặc đã kết thúc.")


def lock_record(db, actor, record_id):
    encounter_id = db.scalar(select(MedicalRecord.encounter_id).where(MedicalRecord.id == record_id))
    if encounter_id is None:
        missing("Hồ sơ khám")
    encounter = owned_encounter(db, actor, encounter_id, lock=True)
    record = db.get(MedicalRecord, record_id, populate_existing=True)
    return record, encounter


@router.get("/encounters/{encounter_id}/medical-record")
def read_medical_record(encounter_id: int, db: Db, actor: Current):
    owned_encounter(db, actor, encounter_id)
    return record_view(db, encounter_id, record_for(db, encounter_id))


@router.get("/encounters/{encounter_id}/medical-record/versions")
def list_medical_versions(encounter_id: int, db: Db, actor: Current, paging: Paging):
    owned_encounter(db, actor, encounter_id)
    record = record_for(db, encounter_id)
    if record is None:
        return paging.pack([], 0)
    query = select(MedicalVersion).where(MedicalVersion.record_id == record.id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(paging.apply(query.order_by(MedicalVersion.version_no.desc()))).all()
    return paging.pack(medical_versions_view(db, rows), total)


@router.get("/patients/{patient_id}/clinical-history")
def patient_clinical_history(patient_id: int, db: Db, actor: Current, paging: Paging):
    from app.cls import item_department, item_service_name, result_view

    need(actor, "DOCTOR", *CLS_ROLES)
    doctor_access = "DOCTOR" in actor.roles and db.scalar(
        select(Patient.id).where(Patient.id == patient_id, doctor_treatment_scope(actor)),
    ) is not None
    encounter_query = select(Encounter).where(Encounter.patient_id == patient_id)
    orders = (ServiceOrder.encounter_id == Encounter.id, ServiceOrder.sent_at.is_not(None))
    results = (
        select(ServiceOrder.encounter_id, item_service_name().label("service_name"), Result)
        .join(ServiceItem, ServiceItem.id == Result.item_id)
        .join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
        .join(Service, Service.id == ServiceItem.service_id)
        .where(ServiceOrder.sent_at.is_not(None), Result.confirmed_at.is_not(None))
    )
    if not doctor_access:
        if actor.roles.isdisjoint(CLS_ROLES) or actor.user.department_id is None:
            missing("Lịch sử chuyên môn")
        department_filter = item_department() == actor.user.department_id
        item_scope = (
            select(ServiceItem.id)
            .join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
            .join(Service, Service.id == ServiceItem.service_id)
            .where(*orders, department_filter).exists()
        )
        encounter_query = encounter_query.where(item_scope)
        results = results.where(department_filter)

    total = db.scalar(select(func.count()).select_from(encounter_query.subquery()))
    if not total:
        missing("Lịch sử chuyên môn")
    encounters = db.scalars(paging.apply(encounter_query.order_by(Encounter.created_at.desc(), Encounter.id.desc()))).all()
    history = {row.id: {"id": row.id, "code": row.code, "visit_date": row.queue_date,
                        "record": None, "results": []} for row in encounters}
    if doctor_access and history:
        record_query = select(MedicalRecord.encounter_id, MedicalVersion).join(MedicalVersion).where(
            MedicalRecord.encounter_id.in_(history), MedicalVersion.status == "CONFIRMED",
        )
        records = db.execute(record_query).all()
        references = {record.id: [] for _, record in records}
        if references:
            ref_query = select(MedicalResultRef.record_version_id, MedicalResultRef.result_version_id).where(
                MedicalResultRef.record_version_id.in_(references),
            ).order_by(MedicalResultRef.result_version_id)
            for version_id, result_id in db.execute(ref_query):
                references[version_id].append(result_id)
        for encounter_id, record in records:
            history[encounter_id]["record"] = version_view(record, references[record.id])
    if history:
        result_query = results.where(ServiceOrder.encounter_id.in_(history)).order_by(Result.confirmed_at.desc(), Result.id.desc())
        for encounter_id, service_name, result in db.execute(result_query):
            history[encounter_id]["results"].append({**result_view(result, []), "service_name": service_name})
    return paging.pack(list(history.values()), total)


@router.put("/encounters/{encounter_id}/medical-record")
@router.put("/encounters/{encounter_id}/medical-record/draft")
def save_medical_record(encounter_id: int, body: MedicalDraft, request: Request, db: Db, actor: Current):
    encounter = owned_encounter(db, actor, encounter_id, lock=True)
    editable(encounter)
    content = body.model_dump(include=CONTENT_FIELDS)
    content["vitals"] = body.vitals.model_dump(exclude_none=True)
    if sum(item["is_primary"] for item in content["diagnoses"]) > 1:
        raise Problem(422, "PRIMARY_DIAGNOSIS", "Chỉ được chọn một chẩn đoán chính.", {
            "diagnoses": "Chọn tối đa một chẩn đoán chính.",
        })
    record = record_for(db, encounter_id)
    existing_root = record is not None
    versions = versions_for(db, record.id) if record else []
    before = None
    if record is None:
        require(body.expected_version == 0, "Hãy tải lại hồ sơ khám.", "VERSION_CONFLICT")
        require(encounter.status != "CLINICAL_DONE", "Lượt khám này đã xác nhận chuyên môn.")
        record = MedicalRecord(encounter_id=encounter_id)
        db.add(record)
        db.flush()
    elif versions or body.expected_version != 0:
        checked_version(record, body.expected_version)
    draft = next((row for row in versions if row.status == "DRAFT"), None)
    if draft is None:
        require(not any(row.status == "CONFIRMED" for row in versions), "Hãy tạo bản bổ sung để sửa hồ sơ đã xác nhận.")
        draft = MedicalVersion(
            record_id=record.id, version_no=versions[0].version_no + 1 if versions else 1,
            status="DRAFT", author_id=actor.user.id,
        )
        db.add(draft)
        if existing_root:
            bump(record)
    else:
        before = {"version": record.version, "version_no": draft.version_no}
        bump(record)
    for field, value in content.items():
        setattr(draft, field, value)
    audit(
        db, request, actor.user.id, "MEDICAL_DRAFT_SAVED", "medical_record", record.id,
        encounter_id=encounter_id, before=before,
        after={"version": record.version, "version_no": draft.version_no, "diagnosis_count": len(draft.diagnoses)},
    )
    db.commit()
    return record_view(db, encounter_id, record)


@router.post("/medical-records/{record_id}/confirm")
def confirm_medical_record(record_id: int, body: Version, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    record, encounter = lock_record(db, actor, record_id)

    def command():
        editable(encounter)
        checked_version(record, body.expected_version)
        confirm_record_draft(db, request, actor, record)
        return record_view(db, record.encounter_id, record)

    return once(db, request, actor.user.id, f"medical-record:confirm:{record_id}", key, body, command)


def confirm_record_draft(db, request, actor, record, draft_id=None):
    versions = versions_for(db, record.id)
    draft = next((row for row in versions if row.status == "DRAFT"), None)
    require(draft is not None, "Hồ sơ khám chưa có bản nháp để xác nhận.")
    if draft_id is not None:
        require(draft.id == draft_id, "Bản nháp hồ sơ đã thay đổi. Hãy tải lại phiên bản hiện tại.", "VERSION_CONFLICT")
    validate_confirmation(draft)
    current = next((row for row in versions if row.status == "CONFIRMED"), None)
    if current:
        current.status = "SUPERSEDED"
        db.flush()
    draft.status = "CONFIRMED"
    draft.confirmed_at = now()
    draft.confirmed_by = actor.user.id
    bump(record)
    audit(
        db, request, actor.user.id, "MEDICAL_CONFIRMED", "medical_record", record.id,
        encounter_id=record.encounter_id, before={"version_no": draft.version_no, "status": "DRAFT"},
        after={"version_no": draft.version_no, "status": "CONFIRMED"}, reason=draft.revision_reason,
    )
    db.flush()
    return draft


def new_medical_amendment(db, request, actor, encounter, record, reason):
    versions = versions_for(db, record.id)
    require(not any(row.status == "DRAFT" for row in versions), "Hồ sơ đang có bản bổ sung nháp.")
    current = next((row for row in versions if row.status == "CONFIRMED"), None)
    require(current is not None, "Hồ sơ chưa có bản đã xác nhận để bổ sung.")
    draft = MedicalVersion(
        record_id=record.id, version_no=versions[0].version_no + 1, status="DRAFT",
        **{field: getattr(current, field) for field in CONTENT_FIELDS},
        revision_reason=reason, supersedes_id=current.id, author_id=actor.user.id,
    )
    db.add(draft)
    bump(record)
    if encounter.status in {"CLINICAL_DONE", "COMPLETED"}:
        open_clinical_review(db, request, actor, encounter, reason, "RECORD_AMENDMENT")
    else:
        bump(encounter)
    audit(
        db, request, actor.user.id, "MEDICAL_REVISED", "medical_record", record.id,
        encounter_id=record.encounter_id, before={"version_no": current.version_no},
        after={"version_no": draft.version_no, "status": "DRAFT"}, reason=reason,
    )
    return record_view(db, record.encounter_id, record)


@router.post("/medical-records/{record_id}/revise")
def revise_medical_record(record_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    record, encounter = lock_record(db, actor, record_id)

    def command():
        editable(encounter)
        checked_version(record, body.expected_version)
        return new_medical_amendment(db, request, actor, encounter, record, body.reason)

    return once(db, request, actor.user.id, f"medical-record:revise:{record_id}", key, body, command)


@router.post("/encounters/{encounter_id}/medical-record/amendments")
def amend_encounter_record(encounter_id: int, body: MedicalAmendment, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    encounter = owned_encounter(db, actor, encounter_id, lock=True)
    record = record_for(db, encounter.id)
    require(record is not None, "Lượt chưa có hồ sơ để bổ sung.")

    def command():
        require(encounter.status in {*EDITABLE, "COMPLETED"}, "Lượt khám chưa bắt đầu hoặc đã hủy.")
        checked_version(encounter, body.expected_encounter_version)
        return new_medical_amendment(db, request, actor, encounter, record, body.reason)

    return once(db, request, actor.user.id, f"medical-record:revise:{record.id}", key, body, command)


@router.post("/medical-record-versions/{version_id}/discard")
def discard_medical_draft(version_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    record_id = db.scalar(select(MedicalVersion.record_id).where(MedicalVersion.id == version_id))
    if record_id is None:
        missing("Phiên bản hồ sơ")
    record, encounter = lock_record(db, actor, record_id)

    def command():
        editable(encounter)
        checked_version(record, body.expected_version)
        draft = db.get(MedicalVersion, version_id, populate_existing=True)
        require(draft.status == "DRAFT", "Chỉ được bỏ phiên bản hồ sơ nháp.")
        draft.status, draft.discard_reason = "DISCARDED", body.reason
        bump(draft)
        bump(record)
        audit(
            db, request, actor.user.id, "MEDICAL_DRAFT_DISCARDED", "medical_record", record.id,
            encounter_id=record.encounter_id, before={"version_no": draft.version_no, "status": "DRAFT"},
            after={"version_no": draft.version_no, "status": draft.status}, reason=body.reason,
        )
        return record_view(db, record.encounter_id, record)

    return once(db, request, actor.user.id, f"medical-record:discard:{version_id}", key, body, command)
