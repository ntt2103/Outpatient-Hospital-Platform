from typing import Literal

from fastapi import APIRouter, Request
from pydantic import AliasChoices, Field
from sqlalchemy import select

from app.core import Db, Input, Problem, Reason, Version, audit, bump, checked_version, missing, now, require
from app.encounters import owned_encounter
from app.identity import Current
from app.models import MedicalRecord, MedicalVersion, Prescription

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
    expected_version: int = Field(ge=0)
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


def versions_for(db, record_id):
    return db.scalars(
        select(MedicalVersion).where(MedicalVersion.record_id == record_id)
        .order_by(MedicalVersion.version_no.desc())
    ).all()


def version_view(row):
    return {
        **{field: getattr(row, field) for field in CONTENT_FIELDS},
        "id": row.id, "version_no": row.version_no, "status": row.status, "revision_reason": row.revision_reason,
        "supersedes_id": row.supersedes_id,
        "author_id": row.author_id, "confirmed_by": row.confirmed_by, "confirmed_at": row.confirmed_at,
        "created_at": row.created_at, "updated_at": row.updated_at,
    }


def record_view(db, encounter_id, record=None):
    versions = [version_view(row) for row in versions_for(db, record.id)] if record else []
    return {
        "id": record.id if record else None, "encounter_id": encounter_id, "version": record.version if record else 0,
        "draft": next((row for row in versions if row["status"] == "DRAFT"), None),
        "current": next((row for row in versions if row["status"] == "CONFIRMED"), None),
        "history": versions,
    }


def record_for(db, encounter_id):
    return db.scalar(select(MedicalRecord).where(MedicalRecord.encounter_id == encounter_id))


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


def clinical_blockers(db, encounter_id):
    from app.cls import cls_blockers

    blockers = cls_blockers(db, encounter_id, include_drafts=True)
    record = record_for(db, encounter_id)
    states = {row.status for row in versions_for(db, record.id)} if record else set()
    if "CONFIRMED" not in states:
        blockers.append("Hồ sơ khám chưa được xác nhận.")
    if "DRAFT" in states:
        blockers.append("Hồ sơ khám còn bản nháp.")
    if db.scalar(select(Prescription.id).where(
        Prescription.encounter_id == encounter_id, Prescription.status == "DRAFT",
    ).limit(1)):
        blockers.append("Còn đơn thuốc nháp.")
    return blockers


def editable(encounter):
    require(encounter.status in EDITABLE, "Lượt khám chưa bắt đầu hoặc đã kết thúc.")


def lock_record(db, actor, record_id, expected_version):
    encounter_id = db.scalar(select(MedicalRecord.encounter_id).where(MedicalRecord.id == record_id))
    if encounter_id is None:
        missing("Hồ sơ khám")
    encounter = owned_encounter(db, actor, encounter_id, lock=True)
    editable(encounter)
    record = db.get(MedicalRecord, record_id, populate_existing=True)
    checked_version(record, expected_version)
    return record


@router.get("/encounters/{encounter_id}/medical-record")
def read_medical_record(encounter_id: int, db: Db, actor: Current):
    owned_encounter(db, actor, encounter_id)
    return record_view(db, encounter_id, record_for(db, encounter_id))


@router.put("/encounters/{encounter_id}/medical-record")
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
    if not versions:
        draft = MedicalVersion(record_id=record.id, version_no=1, status="DRAFT", author_id=actor.user.id)
        db.add(draft)
        if existing_root:
            bump(record)
    else:
        draft = next((row for row in versions if row.status == "DRAFT"), None)
        require(draft is not None, "Hãy tạo bản bổ sung để sửa hồ sơ đã xác nhận.")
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
def confirm_medical_record(record_id: int, body: Version, request: Request, db: Db, actor: Current):
    record = lock_record(db, actor, record_id, body.expected_version)
    versions = versions_for(db, record.id)
    draft = next((row for row in versions if row.status == "DRAFT"), None)
    require(draft is not None, "Hồ sơ khám chưa có bản nháp để xác nhận.")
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
    db.commit()
    return record_view(db, record.encounter_id, record)


@router.post("/medical-records/{record_id}/revise")
def revise_medical_record(record_id: int, body: Reason, request: Request, db: Db, actor: Current):
    record = lock_record(db, actor, record_id, body.expected_version)
    versions = versions_for(db, record.id)
    require(not any(row.status == "DRAFT" for row in versions), "Hồ sơ đang có bản bổ sung nháp.")
    current = next((row for row in versions if row.status == "CONFIRMED"), None)
    require(current is not None, "Hồ sơ chưa có bản đã xác nhận để bổ sung.")
    draft = MedicalVersion(
        record_id=record.id, version_no=versions[0].version_no + 1, status="DRAFT",
        **{field: getattr(current, field) for field in CONTENT_FIELDS},
        revision_reason=body.reason, supersedes_id=current.id, author_id=actor.user.id,
    )
    db.add(draft)
    bump(record)
    audit(
        db, request, actor.user.id, "MEDICAL_REVISED", "medical_record", record.id,
        encounter_id=record.encounter_id, before={"version_no": current.version_no},
        after={"version_no": draft.version_no, "status": "DRAFT"}, reason=body.reason,
    )
    db.commit()
    return record_view(db, record.encounter_id, record)
