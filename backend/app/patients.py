import re
import unicodedata
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import and_, exists, func, or_, select

from app.core import Db, Input, Paging, Problem, audit, bump, checked_version, code, local_day, missing
from app.identity import Current, need
from app.models import Doctor, Encounter, Patient

router = APIRouter(tags=["Hồ sơ bệnh nhân"])


def normalize_name(value):
    value = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return " ".join("".join(char for char in value if not unicodedata.combining(char)).split())


class PatientInput(Input):
    full_name: str = Field(min_length=2, max_length=120)
    dob: date
    gender: Literal["FEMALE", "MALE", "OTHER", "UNKNOWN"]
    phone: str | None = Field(default=None, max_length=28)
    external_id: str | None = Field(default=None, max_length=48)
    address: str | None = Field(default=None, max_length=240)
    duplicate_ack: bool = False

    @field_validator("dob")
    @classmethod
    def valid_dob(cls, value):
        if not date(1900, 1, 1) <= value <= local_day():
            raise ValueError("Ngày sinh phải từ năm 1900 đến hôm nay.")
        return value

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value):
        if not value:
            return None
        digits = re.sub(r"[ .()\-]", "", value)
        if not re.fullmatch(r"\+?[0-9]{8,15}", digits):
            raise ValueError("Số điện thoại phải có từ 8 đến 15 chữ số.")
        return "0" + digits[3:] if digits.startswith("+84") else digits

    @field_validator("external_id", mode="before")
    @classmethod
    def normalize_id(cls, value):
        return (value.strip().upper() or None) if isinstance(value, str) else value

    @field_validator("full_name")
    @classmethod
    def check_normalized_name(cls, value):
        if not 1 <= len(normalize_name(value)) <= 160:
            raise ValueError("Họ tên sau chuẩn hóa phải có từ 1 đến 160 ký tự.")
        return value


class PatientEdit(PatientInput):
    expected_version: int = Field(ge=1)
    active: bool = True
    reason: str = Field(min_length=3, max_length=500)


def patient_data(row, full=False):
    data = {"id": row.id, "code": row.code, "full_name": row.full_name}
    if full:
        data.update(
            dob=row.dob,
            gender=row.gender,
            phone=row.phone,
            address=row.address,
            external_id=row.external_id,
            active=row.active,
            version=row.version,
        )
    return data


def patient_query(actor):
    query = select(Patient)
    if "RECEPTION" not in actor.roles:
        query = query.where(
            exists(
                select(Encounter.id)
                .join(Doctor, Doctor.id == Encounter.doctor_id)
                .where(Encounter.patient_id == Patient.id, Doctor.user_id == actor.user.id)
            )
        )
    return query


def by_patient(db, actor, patient_id):
    need(actor, "RECEPTION", "DOCTOR")
    row = db.scalar(patient_query(actor).where(Patient.id == patient_id))
    if not row:
        missing("Hồ sơ bệnh nhân")
    return row


def patient_match(q):
    needle = q.strip()
    pattern = normalize_name(needle)
    return or_(
        Patient.code.icontains(needle, autoescape=True),
        Patient.name_key.contains(pattern, autoescape=True) if pattern else False,
        Patient.phone.contains(needle, autoescape=True),
        Patient.external_id.icontains(needle, autoescape=True),
    )


@router.get("/patients")
def list_patients(
    actor: Current,
    db: Db,
    paging: Paging,
    q: Annotated[str, Query(max_length=120)] = "",
    active: bool | None = None,
):
    need(actor, "RECEPTION", "DOCTOR")
    query = patient_query(actor)
    if q.strip():
        query = query.where(patient_match(q))
    if active is not None:
        query = query.where(Patient.active == active)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(paging.apply(query.order_by(Patient.full_name, Patient.id))).all()
    return paging.pack([patient_data(row, True) for row in rows], total)


@router.get("/patients/{patient_id}")
def get_patient(patient_id: int, actor: Current, db: Db):
    return patient_data(by_patient(db, actor, patient_id), True)


def candidates(db, body, exclude=None):
    name_match = and_(Patient.name_key == normalize_name(body.full_name), Patient.dob == body.dob)
    conditions = [name_match]
    if body.phone:
        conditions.append(Patient.phone == body.phone)
    if body.external_id:
        conditions.append(Patient.external_id == body.external_id)
    query = select(Patient).where(or_(*conditions))
    if exclude:
        query = query.where(Patient.id != exclude)
    exact = (
        db.scalar(query.where(Patient.external_id == body.external_id).limit(1)) if body.external_id else None
    )
    rows = db.scalars(query.order_by(Patient.id).limit(5)).all()
    return {
        "exact": patient_data(exact, True) if exact else None,
        "candidates": [patient_data(row, True) for row in rows],
    }


@router.post("/patients/duplicate-check")
def duplicate_check(body: PatientInput, actor: Current, db: Db):
    need(actor, "RECEPTION")
    return candidates(db, body)


def safe_patient_values(db, body, exclude=None):
    name_key = normalize_name(body.full_name)
    locks = [f"patient:name:{name_key}:{body.dob}"]
    for field in ("phone", "external_id"):
        field_value = getattr(body, field)
        if field_value:
            locks.append(f"patient:{field}:{field_value}")
    for key in sorted(locks):
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    matches = candidates(db, body, exclude)
    if matches["exact"]:
        raise Problem(409, "DUPLICATE_EXTERNAL_ID", "Mã định danh đã thuộc một hồ sơ khác.", details=matches)
    if matches["candidates"] and not body.duplicate_ack:
        raise Problem(
            409,
            "POSSIBLE_DUPLICATE",
            "Tìm thấy hồ sơ nghi trùng. Hãy kiểm tra trước khi lưu.",
            details=matches,
        )
    return {
        **body.model_dump(include={"full_name", "dob", "gender", "phone", "external_id", "address"}),
        "name_key": name_key,
    }


@router.post("/patients", status_code=201)
def create_patient(body: PatientInput, request: Request, actor: Current, db: Db):
    need(actor, "RECEPTION")
    row = Patient(code=code("BN"), **safe_patient_values(db, body))
    db.add(row)
    db.flush()
    audit(
        db,
        request,
        actor.user.id,
        "CREATE_PATIENT",
        "patient",
        row.id,
        after={"code": row.code, "duplicate_ack": body.duplicate_ack},
    )
    db.commit()
    return patient_data(row, True)


@router.patch("/patients/{patient_id}")
def edit_patient(patient_id: int, body: PatientEdit, request: Request, actor: Current, db: Db):
    need(actor, "RECEPTION")
    row = db.get(Patient, patient_id, with_for_update=True, populate_existing=True)
    if not row:
        missing("Hồ sơ bệnh nhân")
    checked_version(row, body.expected_version)
    changes = {**safe_patient_values(db, body, row.id), "active": body.active}
    fields = [key for key, value in changes.items() if getattr(row, key) != value and key != "name_key"]
    previous = row.version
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
        before={"version": previous},
        after={"version": row.version, "fields": fields, "duplicate_ack": body.duplicate_ack},
        reason=body.reason,
    )
    db.commit()
    return patient_data(row, True)
