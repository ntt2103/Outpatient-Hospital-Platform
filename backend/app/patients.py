import re
import unicodedata
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import String, and_, cast, exists, func, or_, select

from app.core import (
    Db,
    IdempotencyKey,
    Input,
    Paging,
    Problem,
    audit,
    bump,
    checked_version,
    code,
    local_day,
    missing,
    once,
)
from app.identity import Current, need
from app.models import AuditLog, Doctor, Encounter, Patient, User

router = APIRouter(tags=["Hồ sơ bệnh nhân"])
PATIENT_FIELDS = {
    "full_name", "dob", "gender", "phone", "external_id", "address", "contact_name", "contact_phone", "contact_relationship",
}
IDENTITY_FIELDS = {"full_name", "dob", "gender", "external_id"}
Gender = Literal["FEMALE", "MALE", "OTHER", "UNKNOWN"]


def normalize_name(value):
    value = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return " ".join("".join(char for char in value if not unicodedata.combining(char)).split())


def normalize_phone(value):
    digits = re.sub(r"[\s.()\-]", "", value)
    return "0" + digits[3:] if re.fullmatch(r"\+84[0-9]{9}", digits) else digits


def normalize_external(value):
    return "".join(value.upper().split()) if value else None


def external_key():
    return func.regexp_replace(func.upper(Patient.external_id), "[[:space:]]+", "", "g")


class PatientInput(Input):
    full_name: str = Field(min_length=2, max_length=120)
    dob: date
    gender: Gender
    phone: str | None = Field(default=None, max_length=28)
    external_id: str | None = Field(default=None, max_length=48)
    address: str | None = Field(default=None, max_length=240)
    contact_name: str | None = Field(default=None, max_length=120)
    contact_phone: str | None = Field(default=None, max_length=28)
    contact_relationship: str | None = Field(default=None, max_length=40)
    duplicate_override_reason: str | None = Field(default=None, min_length=3, max_length=500)

    @field_validator("dob")
    @classmethod
    def valid_dob(cls, value):
        if value is None or not date(1900, 1, 1) <= value <= local_day():
            raise ValueError("Ngày sinh phải từ năm 1900 đến hôm nay.")
        return value

    @field_validator("phone", "contact_phone")
    @classmethod
    def valid_phone(cls, value):
        if not value:
            return None
        digits = normalize_phone(value)
        if not re.fullmatch(r"\+?[0-9]{8,15}", digits):
            raise ValueError("Số điện thoại phải có từ 8 đến 15 chữ số.")
        return digits

    @field_validator("external_id", mode="before")
    @classmethod
    def normalize_id(cls, value):
        return (normalize_external(value) or None) if isinstance(value, str) else value

    @field_validator("full_name")
    @classmethod
    def check_normalized_name(cls, value):
        if value is None or not 1 <= len(normalize_name(value)) <= 160:
            raise ValueError("Họ tên sau chuẩn hóa phải có từ 1 đến 160 ký tự.")
        return value


class PatientEdit(PatientInput):
    expected_version: int = Field(ge=1)
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    dob: date | None = None
    gender: Gender | None = None
    active: bool | None = None
    reason: str | None = Field(default=None, min_length=3, max_length=500)

    @field_validator("gender")
    @classmethod
    def valid_gender(cls, value):
        if value is None:
            raise ValueError("Chọn giới tính hoặc chọn Không rõ.")
        return value


def patient_data(row, full=False):
    data = {"id": row.id, "code": row.code, "full_name": row.full_name}
    if full:
        data.update({field: getattr(row, field) for field in PATIENT_FIELDS - {"full_name"}})
        data.update(active=row.active, version=row.version)
    return data


def patient_query(actor):
    query = select(Patient)
    if "RECEPTION" not in actor.roles:
        query = query.where(doctor_treatment_scope(actor))
    return query


def doctor_treatment_scope(actor):
    doctor_id = select(Doctor.id).where(Doctor.user_id == actor.user.id).scalar_subquery()
    previous_assignment = exists(select(AuditLog.id).where(
        AuditLog.encounter_id == Encounter.id,
        AuditLog.target_type == "encounter",
        AuditLog.action.in_(("HAND_OFF_DOCTOR", "REASSIGN")),
        AuditLog.before["doctor_id"].as_string() == cast(doctor_id, String),
    ))
    return exists(select(Encounter.id).where(
        Encounter.patient_id == Patient.id,
        or_(Encounter.doctor_id == doctor_id, previous_assignment),
    ))


def by_patient(db, actor, patient_id):
    need(actor, "RECEPTION", "DOCTOR")
    row = db.scalar(patient_query(actor).where(Patient.id == patient_id))
    if not row:
        missing("Hồ sơ bệnh nhân")
    return row


def patient_match(q):
    needle = q.strip()
    pattern = normalize_name(needle)
    phone = normalize_phone(needle) if re.fullmatch(r"[+0-9().\s-]+", needle) else None
    return or_(
        Patient.code.icontains(needle, autoescape=True),
        Patient.name_key.contains(pattern, autoescape=True) if pattern else False,
        Patient.phone.contains(phone, autoescape=True) if phone else False,
        external_key().contains(normalize_external(needle) or needle, autoescape=True),
    )


@router.get("/patients")
def list_patients(
    actor: Current,
    db: Db,
    paging: Paging,
    q: Annotated[str, Query(max_length=120)] = "",
    active: bool | None = None,
    dob: date | None = None,
    sort: Literal["name", "recent"] = "name",
):
    need(actor, "RECEPTION", "DOCTOR")
    query = patient_query(actor)
    if q.strip():
        query = query.where(patient_match(q))
    if active is not None:
        query = query.where(Patient.active == active)
    if dob is not None:
        query = query.where(Patient.dob == dob)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    order = (Patient.full_name, Patient.id) if sort == "name" else (Patient.created_at.desc(), Patient.id.desc())
    rows = db.scalars(paging.apply(query.order_by(*order))).all()
    return paging.pack([patient_data(row, True) for row in rows], total)


@router.get("/patients/{patient_id}")
def get_patient(patient_id: int, actor: Current, db: Db):
    return patient_data(by_patient(db, actor, patient_id), True)


def candidate_rows(db, body, exclude=None):
    name_match = Patient.name_key == normalize_name(body.full_name)
    birth_match = Patient.dob == body.dob
    conditions = [and_(name_match, birth_match)]
    if body.phone:
        conditions.append(and_(Patient.phone == body.phone, or_(name_match, birth_match)))
    query = select(Patient)
    if exclude:
        query = query.where(Patient.id != exclude)
    exact = (
        db.scalar(query.where(external_key() == body.external_id).order_by(Patient.id).limit(1)) if body.external_id else None
    )
    rows = db.scalars(query.where(or_(*conditions)).order_by(Patient.id)).all()
    return exact, rows


def duplicate_data(exact, rows):
    return {
        "exact": patient_data(exact, True) if exact else None,
        "candidates": [patient_data(row, True) for row in rows[:20]],
        "candidate_count": len(rows),
    }


@router.post("/patients/duplicate-check")
def duplicate_check(body: PatientInput, actor: Current, db: Db):
    need(actor, "RECEPTION")
    return duplicate_data(*candidate_rows(db, body))


def safe_patient_values(db, body, existing=None):
    name_key = normalize_name(body.full_name)
    external_id = body.external_id
    if existing is not None and normalize_external(existing.external_id) == external_id:
        external_id = existing.external_id
    elif external_id and not re.fullmatch(r"[A-Z0-9.-]{6,48}", external_id):
        raise Problem(422, "EXTERNAL_ID_INVALID", "Mã định danh phải từ 6 đến 48 ký tự hợp lệ.", {
            "external_id": "Dùng chữ, số, dấu chấm hoặc dấu gạch nối.",
        })
    values = body.model_dump(include=PATIENT_FIELDS)
    for field in ("address", "contact_name", "contact_relationship"):
        values[field] = values[field] or None
    values.update(external_id=external_id, name_key=name_key)
    duplicate_fields = ("name_key", "dob", "phone", "external_id")
    if existing is not None and all(getattr(existing, field) == values[field] for field in duplicate_fields):
        return values, []
    return values, check_duplicate_patient(db, body, name_key, existing.id if existing else None)


def check_duplicate_patient(db, body, name_key, exclude):
    locks = [f"patient:name:{name_key}:{body.dob}"]
    for field in ("phone", "external_id"):
        if value := getattr(body, field):
            locks.append(f"patient:{field}:{value}")
    for key in sorted(locks):
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    exact, matches = candidate_rows(db, body, exclude)
    if exact:
        raise Problem(409, "DUPLICATE_EXTERNAL_ID", "Mã định danh đã thuộc một hồ sơ khác.", details=duplicate_data(exact, matches))
    if matches and not body.duplicate_override_reason:
        raise Problem(
            409,
            "POSSIBLE_DUPLICATE",
            "Tìm thấy hồ sơ nghi trùng. Hãy kiểm tra trước khi lưu.",
            {"duplicate_override_reason": "Ghi lý do sau khi đối chiếu hồ sơ nghi trùng."},
            details=duplicate_data(None, matches),
        )
    return [row.id for row in matches]


@router.post("/patients", status_code=201)
def create_patient(body: PatientInput, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    need(actor, "RECEPTION")

    def command():
        values, candidates = safe_patient_values(db, body)
        row = Patient(code=code("BN"), **values)
        db.add(row)
        db.flush()
        audit(
            db, request, actor.user.id, "CREATE_PATIENT", "patient", row.id,
            after={"code": row.code, "candidate_ids": candidates}, reason=body.duplicate_override_reason,
        )
        return patient_data(row, True)

    return once(db, request, actor.user.id, "patient:create", key, body, command)


@router.patch("/patients/{patient_id}")
def edit_patient(patient_id: int, body: PatientEdit, request: Request, actor: Current, db: Db):
    need(actor, "RECEPTION")
    row = db.get(Patient, patient_id, with_for_update=True, populate_existing=True)
    if not row:
        missing("Hồ sơ bệnh nhân")
    checked_version(row, body.expected_version)
    preserved = {field: getattr(row, field) for field in PATIENT_FIELDS - body.model_fields_set}
    if "external_id" in preserved:
        preserved["external_id"] = normalize_external(preserved["external_id"])
    changes, candidates = safe_patient_values(db, body.model_copy(update=preserved), row)
    if body.active is not None:
        changes["active"] = body.active
    fields = {key for key, value in changes.items() if getattr(row, key) != value and key != "name_key"}
    if not fields:
        return patient_data(row, True)
    if fields.intersection(IDENTITY_FIELDS) and not body.reason:
        raise Problem(422, "PATIENT_EDIT_REASON_REQUIRED", "Ghi lý do khi đổi thông tin định danh.", {"reason": "Nhập lý do cập nhật."})
    previous = {"version": row.version, **{field: getattr(row, field) for field in fields}}
    for key, value in changes.items():
        setattr(row, key, value)
    bump(row)
    audit(
        db,
        request,
        actor.user.id,
        "UPDATE_PATIENT",
        "patient",
        row.id,
        before=previous,
        after={"version": row.version, **{field: changes[field] for field in fields}, "candidate_ids": candidates,
               "duplicate_override_reason": body.duplicate_override_reason},
        reason=body.reason,
    )
    db.commit()
    return patient_data(row, True)


@router.get("/patients/{patient_id}/history")
def patient_edit_history(patient_id: int, actor: Current, db: Db, paging: Paging):
    need(actor, "RECEPTION")
    by_patient(db, actor, patient_id)
    query = select(AuditLog, User.display_name).join(User, User.id == AuditLog.actor_id).where(
        AuditLog.target_type == "patient", AuditLog.target_id == patient_id,
    )
    rows = db.execute(paging.apply(query.order_by(AuditLog.id.desc()))).all()
    return paging.pack([
        {"id": row.id, "action": row.action, "target_type": row.target_type, "target_id": row.target_id,
         "actor": employee, "actor_id": row.actor_id, "created_at": row.created_at, "reason": row.reason,
         "before": row.before, "after": row.after, "correlation_id": row.correlation_id}
        for row, employee in rows
    ], db.scalar(select(func.count()).select_from(query.subquery())))
