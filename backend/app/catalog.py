from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import exists, select, text

from app.core import (
    MAX_VND,
    Db,
    IdempotencyKey,
    Input,
    Problem,
    Version,
    audit,
    bump,
    checked_version,
    mark_day,
    missing,
    once,
    require,
)
from app.identity import CLS_ROLES, Current, need
from app.models import Department, Doctor, DoctorRoom, Encounter, Medication, Room, Service, User, UserRole

router = APIRouter(tags=["Danh mục"])
CatalogKind = Literal["departments", "rooms", "services", "medications"]
CATALOGS = {
    "departments": (Department, ()),
    "rooms": (Room, ("department_id", "consultation_price")),
    "services": (Service, ("department_id", "kind", "result_kind", "current_price", "default_unit")),
    "medications": (Medication, ("strength", "form", "dispensing_unit")),
}
COMMON_FIELDS = ("code", "name", "active")


class CatalogInput(Input):
    code: str = Field(min_length=2, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=2, max_length=120)
    active: bool = True
    department_id: int | None = Field(default=None, gt=0)
    consultation_price: int | None = Field(default=None, ge=0, le=MAX_VND, strict=True)
    kind: Literal["LAB", "IMAGING", "OTHER"] | None = None
    result_kind: Literal["ANY", "TEXT", "NUMERIC", "FILE"] | None = None
    default_unit: str | None = Field(default=None, max_length=40)
    current_price: int | None = Field(default=None, ge=0, le=MAX_VND, strict=True)
    strength: str | None = Field(default=None, min_length=1, max_length=80)
    form: str | None = Field(default=None, min_length=1, max_length=80)
    dispensing_unit: str | None = Field(default=None, max_length=40)


class CatalogEdit(CatalogInput):
    expected_version: int = Field(ge=1)


def shape(row, fields):
    return {
        "id": row.id,
        "version": row.version,
        **{key: getattr(row, key) for key in (*COMMON_FIELDS, *fields)},
    }


def doctors_query():
    return (
        select(Doctor, User)
        .join(User, User.id == Doctor.user_id)
        .join(UserRole, UserRole.user_id == User.id)
        .join(Department, Department.id == User.department_id)
        .where(User.active, Department.active, UserRole.role_code == "DOCTOR")
    )


@router.get("/catalog")
def list_catalog(actor: Current, db: Db):
    need(actor, "ADMIN", "RECEPTION", "DOCTOR", *CLS_ROLES, "CASHIER", "MANAGER")
    can_manage = bool(actor.roles.intersection({"ADMIN", "MANAGER"}))
    payload = {}
    for kind, (model, fields) in CATALOGS.items():
        rows = select(model).order_by(model.name, model.id)
        if not can_manage:
            rows = rows.where(model.active)
            if "department_id" in fields:
                rows = rows.join(Department, Department.id == model.department_id).where(Department.active)
        payload[kind] = [shape(row, fields) for row in db.scalars(rows)]
    doctors = db.execute(doctors_query().order_by(User.display_name)).all()
    room_ids = {doctor.id: [] for doctor, _ in doctors}
    if doctors:
        for doctor_id, room_id in db.execute(select(DoctorRoom.doctor_id, DoctorRoom.room_id).where(
            DoctorRoom.active, DoctorRoom.doctor_id.in_(room_ids),
        ).order_by(DoctorRoom.room_id)):
            room_ids[doctor_id].append(room_id)
    payload["doctors"] = [
        {
            "id": doctor.id,
            "code": doctor.code,
            "display_name": user.display_name,
            "department_id": user.department_id,
            "version": doctor.version,
            "room_ids": room_ids[doctor.id],
        }
        for doctor, user in doctors
    ]
    return payload


class DoctorRoomsInput(Version):
    room_ids: set[int] = Field(max_length=100)


@router.put("/doctors/{doctor_id}/rooms")
def assign_doctor_rooms(doctor_id: int, body: DoctorRoomsInput, request: Request, actor: Current, db: Db):
    need(actor, "MANAGER")
    doctor = db.get(Doctor, doctor_id, with_for_update=True, populate_existing=True)
    if doctor is None:
        missing("Bác sĩ")
    checked_version(doctor, body.expected_version)
    match = db.execute(doctors_query().where(Doctor.id == doctor.id)).one_or_none()
    require(match is not None, "Bác sĩ cần còn hoạt động và có vai trò khám bệnh.", "DOCTOR_UNAVAILABLE")
    user = match[1]
    available = set(db.scalars(select(Room.id).where(Room.active, Room.department_id == user.department_id, Room.id.in_(body.room_ids))))
    if available != body.room_ids:
        raise Problem(422, "DOCTOR_ROOMS_INVALID", "Chọn phòng đang hoạt động thuộc cùng khoa với bác sĩ.")
    assigned = {row.room_id: row for row in db.scalars(select(DoctorRoom).where(DoctorRoom.doctor_id == doctor.id))}
    previous = sorted(room_id for room_id, row in assigned.items() if row.active)
    for room_id, row in assigned.items():
        row.active = room_id in available
    db.add_all(DoctorRoom(doctor_id=doctor.id, room_id=room_id) for room_id in available.difference(assigned))
    bump(doctor)
    result = {"id": doctor.id, "room_ids": sorted(available), "version": doctor.version}
    audit(db, request, actor.user.id, "ASSIGN_DOCTOR_ROOMS", "catalog", doctor.id,
          before={"kind": "doctor_rooms", "room_ids": previous}, after={"kind": "doctor_rooms", **result})
    db.commit()
    return result


def entry_values(kind, body, db):
    _, fields = CATALOGS[kind]
    values = {key: getattr(body, key) for key in (*COMMON_FIELDS, *fields)}
    values["code"] = body.code.upper()
    optional = {"dispensing_unit", "default_unit"}
    missing_fields = {key: "Bắt buộc nhập." for key, value in values.items() if value is None and key not in optional}
    if missing_fields:
        raise Problem(422, "CATALOG_FIELDS", "Vui lòng nhập đủ dữ liệu danh mục.", missing_fields)
    if "department_id" in fields and not db.get(Department, body.department_id):
        raise Problem(
            422, "DEPARTMENT_INVALID", "Bộ phận không tồn tại.", {"department_id": "Chọn bộ phận hợp lệ."}
        )
    return values


@router.post("/catalog/{kind}", status_code=201)
def add_entry(kind: CatalogKind, body: CatalogInput, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    need(actor, "ADMIN", "MANAGER")
    model, fields = CATALOGS[kind]

    def command():
        values = entry_values(kind, body, db)
        require(
            not db.scalar(select(model.id).where(model.code == values["code"])),
            "Mã danh mục đã được sử dụng.",
            "CATALOG_CODE_EXISTS",
        )
        row = model(**values)
        db.add(row)
        db.flush()
        data = shape(row, fields)
        audit(db, request, actor.user.id, "CREATE_CATALOG", "catalog", row.id, after={"kind": kind, **data})
        return data

    return once(db, request, actor.user.id, "catalog:create", key, body, command)


@router.patch("/catalog/{kind}/{entry_id}")
def edit_entry(kind: CatalogKind, entry_id: int, body: CatalogEdit, request: Request, actor: Current, db: Db):
    need(actor, "ADMIN", "MANAGER")
    model, fields = CATALOGS[kind]
    row = db.get(model, entry_id, with_for_update=True, populate_existing=True)
    if not row:
        missing("Mục danh mục")
    checked_version(row, body.expected_version)
    values = entry_values(kind, body, db)
    require(values["code"] == row.code, "Mã danh mục giữ nguyên sau khi tạo.", "CATALOG_CODE_IMMUTABLE")
    if "department_id" in fields:
        require(
            values["department_id"] == row.department_id,
            "Bộ phận giữ nguyên sau khi tạo.",
            "DEPARTMENT_IMMUTABLE",
        )
    if kind == "rooms" and row.active and not body.active:
        active_visits = db.scalar(select(exists().where(
            Encounter.room_id == row.id, Encounter.status.not_in(("COMPLETED", "CANCELLED")),
        )))
        require(not active_visits, "Phòng còn lượt chưa kết thúc. Xử lý các lượt trước khi ngừng phòng.", "ROOM_HAS_OPEN_VISITS")
    before = shape(row, fields)
    if kind == "departments" and row.name != values["name"]:
        days = db.scalars(
            text(
                "SELECT DISTINCT report_date FROM clinic_outpatient_daily WHERE department_code=:code ORDER BY report_date"
            ),
            {"code": row.code},
        )
        for day in days.all():
            mark_day(db, day)
    for key, value in values.items():
        setattr(row, key, value)
    bump(row)
    data = shape(row, fields)
    audit(
        db,
        request,
        actor.user.id,
        "UPDATE_CATALOG",
        "catalog",
        row.id,
        before={"kind": kind, **before},
        after={"kind": kind, **data},
    )
    db.commit()
    return data
