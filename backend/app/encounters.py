from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import AliasChoices, Field
from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.catalog import doctors_query
from app.core import (
    LOCAL_TZ,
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
    local_day,
    mark_day,
    missing,
    now,
    once,
    require,
)
from app.identity import Current, need
from app.models import (
    AuditLog,
    Charge,
    Department,
    Doctor,
    DoctorRoom,
    Encounter,
    MedicalRecord,
    Patient,
    QueueCounter,
    Reconciliation,
    Room,
    ServiceItem,
    ServiceOrder,
    StatusEvent,
    User,
    UserRole,
)
from app.patients import by_patient, patient_data, patient_match

router = APIRouter(tags=["Tiếp nhận và lượt khám"])
EncounterStatus = Literal[
    "RECEIVED", "WAITING", "IN_EXAM", "WAITING_CLS", "CLINICAL_DONE", "COMPLETED", "CANCELLED"
]
TRANSITIONS = {
    "RECEIVED": {"WAITING", "CANCELLED"},
    "WAITING": {"IN_EXAM", "CANCELLED"},
    "IN_EXAM": {"WAITING_CLS", "CLINICAL_DONE"},
    "WAITING_CLS": {"IN_EXAM"},
    "CLINICAL_DONE": {"COMPLETED", "IN_EXAM", "WAITING_CLS"},
    "COMPLETED": {"CLINICAL_DONE", "IN_EXAM", "WAITING_CLS"},
}
FIRST_VISIT_ACTIVE = ("RECEIVED", "WAITING", "IN_EXAM", "WAITING_CLS", "CLINICAL_DONE")


def lock_encounter(db, encounter_id):
    row = db.get(Encounter, encounter_id, with_for_update=True, populate_existing=True)
    if not row:
        missing("Lượt khám")
    return row


def owned_encounter(db, actor, encounter_id, lock=False):
    need(actor, "DOCTOR")
    query = select(Encounter).join(Doctor, Doctor.id == Encounter.doctor_id)
    query = query.where(Encounter.id == encounter_id, Doctor.user_id == actor.user.id)
    if lock:
        query = query.with_for_update(of=Encounter).execution_options(populate_existing=True)
    row = db.scalar(query)
    if not row:
        missing("Lượt khám")
    return row


def allowed_encounters(actor):
    need(actor, "RECEPTION", "DOCTOR", "CASHIER", "MANAGER")
    doctor_available = User.active & exists().where(
        UserRole.user_id == User.id, UserRole.role_code == "DOCTOR"
    )
    query = (
        select(Encounter, Patient, Room, Doctor, User, doctor_available)
        .join(Patient, Patient.id == Encounter.patient_id)
        .join(Room, Room.id == Encounter.room_id)
        .join(Doctor, Doctor.id == Encounter.doctor_id)
        .join(User, User.id == Doctor.user_id)
    )
    if actor.roles.isdisjoint({"RECEPTION", "CASHIER", "MANAGER"}):
        query = query.where(Doctor.user_id == actor.user.id)
    return query


def card(parts, actor, financial=None):
    row, patient, room, doctor, professional, doctor_available = parts
    clinical_scope = "DOCTOR" in actor.roles and professional.id == actor.user.id
    administrative_scope = "RECEPTION" in actor.roles or clinical_scope
    person = patient_data(patient)
    if administrative_scope:
        person.update(dob=patient.dob, gender=patient.gender, phone=patient.phone)
    data = {
        "id": row.id,
        "code": row.code,
        "status": row.status,
        "version": row.version,
        "patient": person,
        "room": {"id": room.id, "code": room.code, "name": room.name, "department_id": room.department_id},
        "doctor": {
            "id": doctor.id,
            "code": doctor.code,
            "display_name": professional.display_name,
            "available": doctor_available,
        },
        "queue_date": row.queue_date,
        "queue_no": row.queue_no,
        "checked_in_at": row.checked_in_at,
        "started_at": row.started_at,
        "clinical_completed_at": row.clinical_completed_at,
        "completed_at": row.completed_at,
        "first_completed_at": row.first_completed_at,
    }
    if administrative_scope:
        data["reason"] = row.reason
    if clinical_scope:
        data["needs_clinical_review"] = row.needs_clinical_review
    if financial is not None and (actor.roles.intersection({"CASHIER", "MANAGER"}) or clinical_scope):
        data["financial"] = financial
    return data


def serialize_encounter(db, actor, row):
    from app.billing import financial_summary

    parts = db.execute(allowed_encounters(actor).where(Encounter.id == row.id)).one()
    summary = financial_summary(db, row) if actor.roles.intersection({"DOCTOR", "CASHIER", "MANAGER"}) else None
    return card(parts, actor, summary)


def paginated(db, actor, paging, query, status=None, oldest=False):
    from app.billing import financial_map

    counts = dict(
        db.execute(query.with_only_columns(Encounter.status, func.count()).group_by(Encounter.status)).all()
    )
    if status:
        query = query.where(Encounter.status == status)
    order = (
        (Encounter.queue_date, Room.code, Encounter.queue_no)
        if oldest
        else (Encounter.checked_in_at.desc(), Encounter.id.desc())
    )
    rows = db.execute(paging.apply(query.order_by(*order))).all()
    summaries = (
        financial_map(db, [parts[0] for parts in rows])
        if actor.roles.intersection({"DOCTOR", "CASHIER", "MANAGER"})
        else {}
    )
    return {
        **paging.pack(
            [card(parts, actor, summaries.get(parts[0].id)) for parts in rows],
            counts.get(status, 0) if status else sum(counts.values()),
        ),
        "counts": counts,
    }


@router.get("/encounters")
def list_encounters(
    actor: Current,
    db: Db,
    paging: Paging,
    status: EncounterStatus | None = None,
    q: Annotated[str, Query(max_length=120)] = "",
    on_date: date | None = None,
    visit_date: Annotated[date | None, Query(alias="date")] = None,
    room_id: int | None = None,
    doctor_id: int | None = None,
    include_overdue: bool | None = None,
    sort: Literal["newest", "queue"] = "newest",
):
    query = allowed_encounters(actor)
    if q.strip():
        condition = Encounter.code.icontains(q.strip(), autoescape=True) | Patient.full_name.icontains(
            q.strip(), autoescape=True
        )
        if actor.roles.intersection({"RECEPTION", "DOCTOR"}):
            condition = condition | patient_match(q)
        else:
            condition = condition | Patient.code.icontains(q.strip(), autoescape=True)
        query = query.where(condition)
    if day := visit_date or on_date:
        in_date = Encounter.queue_date == day
        show_overdue = include_overdue if include_overdue is not None else sort == "queue" or status in {"RECEIVED", "WAITING"}
        if show_overdue and day == local_day():
            in_date = in_date | ((Encounter.queue_date < day) & Encounter.status.in_(FIRST_VISIT_ACTIVE))
        query = query.where(in_date)
    if room_id:
        query = query.where(Encounter.room_id == room_id)
    if doctor_id:
        query = query.where(Encounter.doctor_id == doctor_id)
    if sort == "queue" and status is None and not q.strip():
        query = query.where(Encounter.status != "CANCELLED")
    return paginated(db, actor, paging, query, status, sort == "queue")


@router.get("/queues")
def queues(
    actor: Current, db: Db, paging: Paging, on_date: date | None = None, room_id: int | None = None,
    doctor_id: int | None = None, status: Literal["RECEIVED", "WAITING"] | None = None, include_overdue: bool = True,
):
    need(actor, "RECEPTION", "DOCTOR")
    today = local_day()
    day = on_date or today
    in_date = Encounter.queue_date <= day if day == today and include_overdue else Encounter.queue_date == day
    query = allowed_encounters(actor).where(in_date, Encounter.status.in_(("RECEIVED", "WAITING")))
    if room_id:
        query = query.where(Encounter.room_id == room_id)
    if doctor_id:
        query = query.where(Encounter.doctor_id == doctor_id)
    return paginated(db, actor, paging, query, status, oldest=True)


@router.get("/worklists")
def worklists(actor: Current, db: Db, paging: Paging, status: EncounterStatus | None = None):
    return paginated(db, actor, paging, allowed_encounters(actor), status)


@router.get("/patients/{patient_id}/encounters")
def patient_encounters(
    patient_id: int, actor: Current, db: Db, paging: Paging,
    status: EncounterStatus | None = None,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
):
    by_patient(db, actor, patient_id)
    query = allowed_encounters(actor).where(Encounter.patient_id == patient_id)
    if date_from is not None and date_to is not None and date_from > date_to:
        raise Problem(422, "INVALID_DATE_RANGE", "Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.")
    if date_from is not None:
        query = query.where(Encounter.queue_date >= date_from)
    if date_to is not None:
        query = query.where(Encounter.queue_date <= date_to)
    return paginated(db, actor, paging, query, status)


@router.get("/encounters/{encounter_id}")
def get_encounter(encounter_id: int, actor: Current, db: Db):
    from app.billing import financial_summary

    parts = db.execute(allowed_encounters(actor).where(Encounter.id == encounter_id)).one_or_none()
    if not parts:
        missing("Lượt khám")
    summary = financial_summary(db, parts[0]) if actor.roles.intersection({"DOCTOR", "CASHIER", "MANAGER"}) else None
    return card(parts, actor, summary)


def event(db, request, actor, row, previous, reason=None, *, automatic=False):
    actor_type = "SYSTEM" if automatic else "USER"
    db.add(
        StatusEvent(
            encounter_id=row.id,
            actor_id=actor.user.id,
            actor_type=actor_type,
            from_status=previous,
            to_status=row.status,
            reason=reason,
        )
    )
    audit(
        db,
        request,
        actor.user.id,
        "ENCOUNTER_STATUS",
        "encounter",
        row.id,
        encounter_id=row.id,
        before={"status": previous},
        after={"status": row.status, "version": row.version, "actor_type": actor_type,
               "triggered_by": actor.user.id if automatic else None},
        reason=reason,
    )


def transition(db, request, actor, encounter, status, reason=None, *, automatic=False):
    previous = encounter.status
    require(status in TRANSITIONS.get(previous, set()), "Trạng thái hiện tại không cho phép chuyển bước này.")
    moment = now()
    encounter.status = status
    if previous == "WAITING" and status == "IN_EXAM":
        encounter.started_at = moment
    if previous == "COMPLETED":
        encounter.completed_at = None
    if status in {"IN_EXAM", "WAITING_CLS"} and previous in {"CLINICAL_DONE", "COMPLETED"}:
        encounter.clinical_completed_at = None
    if status == "CLINICAL_DONE" and previous != "COMPLETED":
        encounter.clinical_completed_at = moment
    if status == "COMPLETED":
        encounter.completed_at = moment
        if encounter.first_completed_at is None:
            encounter.first_completed_at = moment
    bump(encounter)
    event(db, request, actor, encounter, previous, reason, automatic=automatic)
    if previous == "COMPLETED" or (previous == "WAITING" and status == "IN_EXAM") or status in {
        "WAITING", "COMPLETED", "CANCELLED",
    }:
        mark_day(db, encounter.queue_date)


def completion_blockers(db, encounter):
    from app.billing import financial_summary
    from app.clinical import clinical_blockers

    blockers = clinical_blockers(db, encounter.id)
    if encounter.clinical_completed_at is None:
        blockers.append("Bác sĩ chưa xác nhận kết thúc chuyên môn.")
    summary = financial_summary(db, encounter)
    if summary["balance"] or summary["financial_state"] not in {"PAID", "NO_PAYMENT_REQUIRED"}:
        blockers.append("Tài chính của lượt khám chưa hoàn tất.")
    if summary["reconciliation_required"]:
        blockers.append("Còn vấn đề đối chiếu đang mở.")
    return blockers


def evaluate_encounter(db, request, actor, encounter):
    from app.cls import cls_blockers

    if encounter.status in {"IN_EXAM", "WAITING_CLS"}:
        status = "WAITING_CLS" if cls_blockers(db, encounter.id) else "IN_EXAM"
        if status != encounter.status:
            transition(db, request, actor, encounter, status, automatic=True)
    elif encounter.status == "CLINICAL_DONE" and not completion_blockers(db, encounter):
        transition(db, request, actor, encounter, "COMPLETED", automatic=True)


class CreateEncounter(Input):
    patient_id: int = Field(gt=0)
    room_id: int = Field(gt=0)
    doctor_id: int = Field(gt=0)
    reason: str = Field(min_length=2, max_length=500)


class Reassign(Reason):
    room_id: int = Field(gt=0)
    doctor_id: int = Field(gt=0)
    visit_reason: str | None = Field(default=None, min_length=2, max_length=500)


class IntakeEdit(Version):
    room_id: int | None = Field(default=None, gt=0)
    doctor_id: int | None = Field(default=None, gt=0)
    reason: str | None = Field(default=None, min_length=2, max_length=500)
    change_reason: str = Field(min_length=3, max_length=500)


class ReassignDoctor(Reason):
    doctor_id: int = Field(gt=0)


def validate_assignment(db, room_id, doctor_id):
    room = db.scalar(
        select(Room)
        .join(Department, Department.id == Room.department_id)
        .where(Room.id == room_id, Room.active, Department.active)
        .with_for_update(read=True, of=Room)
        .execution_options(populate_existing=True)
    )
    if not room:
        raise Problem(
            422,
            "ROOM_UNAVAILABLE",
            "Phòng khám hiện không hoạt động.",
            {"room_id": "Chọn phòng đang hoạt động."},
        )
    doctor = db.execute(doctors_query().where(Doctor.id == doctor_id, User.department_id == room.department_id)
                        .with_for_update(read=True, of=Doctor)).first()
    assignment = db.get(DoctorRoom, (doctor_id, room_id), populate_existing=True) if doctor else None
    if assignment is None or not assignment.active:
        raise Problem(
            422,
            "DOCTOR_UNAVAILABLE",
            "Chọn bác sĩ đang hoạt động và được phân công tại phòng khám này.",
            {"doctor_id": "Bác sĩ cần được phân công tại phòng đã chọn."},
        )
    return room


def require_intake_slot(db, patient_id, room_id):
    duplicate = db.scalar(select(Encounter.id).where(
        Encounter.patient_id == patient_id, Encounter.room_id == room_id,
        Encounter.first_completed_at.is_(None), Encounter.status.in_(FIRST_VISIT_ACTIVE),
    ).limit(1))
    require(duplicate is None, "Bệnh nhân đã có lượt khám đang xử lý tại phòng này.", "ACTIVE_ENCOUNTER_EXISTS")


def consultation_charge(db, encounter_id):
    return db.scalar(select(Charge).where(Charge.encounter_id == encounter_id, Charge.source_kind == "CONSULTATION"))


def next_number(db, room_id, day):
    statement = insert(QueueCounter).values(room_id=room_id, queue_date=day, last_number=1)
    return db.scalar(
        statement.on_conflict_do_update(
            index_elements=[QueueCounter.room_id, QueueCounter.queue_date],
            set_={"last_number": QueueCounter.last_number + 1},
        ).returning(QueueCounter.last_number)
    )


@router.post("/encounters", status_code=201)
def create_encounter(body: CreateEncounter, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.billing import add_charge

    need(actor, "RECEPTION")

    def create():
        patient = db.get(Patient, body.patient_id, with_for_update=True, populate_existing=True)
        if not patient or not patient.active:
            raise Problem(
                422,
                "PATIENT_UNAVAILABLE",
                "Chọn hồ sơ bệnh nhân đang hoạt động.",
                {"patient_id": "Hồ sơ không hoạt động."},
            )
        room = validate_assignment(db, body.room_id, body.doctor_id)
        require_intake_slot(db, body.patient_id, body.room_id)
        checked_in = now()
        day = local_day(checked_in)
        row = Encounter(
            **body.model_dump(),
            code=code("LK"),
            status="RECEIVED",
            checked_in_at=checked_in,
            queue_date=day,
            queue_no=next_number(db, body.room_id, day),
        )
        db.add(row)
        db.flush()
        event(db, request, actor, row, None)
        add_charge(db, request, actor, row, "CONSULTATION", f"Phí khám · {room.name}", room.consultation_price)
        transition(db, request, actor, row, "WAITING")
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, "encounter:create", key, body, create)


@router.post("/encounters/{encounter_id}/queue")
def queue_encounter(encounter_id: int, body: Version, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.billing import add_charge

    need(actor, "RECEPTION")
    row = lock_encounter(db, encounter_id)

    def command():
        checked_version(row, body.expected_version)
        room = validate_assignment(db, row.room_id, row.doctor_id)
        transition(db, request, actor, row, "WAITING")
        if consultation_charge(db, row.id) is None:
            add_charge(db, request, actor, row, "CONSULTATION", f"Phí khám · {room.name}", room.consultation_price)
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:queue:{row.id}", key, body, command)


def lock_intake_encounter(db, actor, encounter_id):
    need(actor, "RECEPTION")
    patient_id = db.scalar(select(Encounter.patient_id).where(Encounter.id == encounter_id))
    if patient_id is None:
        missing("Lượt khám")
    db.get(Patient, patient_id, with_for_update=True)
    return lock_encounter(db, encounter_id)


@router.patch("/encounters/{encounter_id}")
def edit_intake(encounter_id: int, body: IntakeEdit, request: Request, actor: Current, db: Db):
    row = lock_intake_encounter(db, actor, encounter_id)
    require(row.status in {"RECEIVED", "WAITING"}, "Chỉ sửa thông tin tiếp nhận trước khi bắt đầu khám.")
    change = Reassign(room_id=body.room_id or row.room_id, doctor_id=body.doctor_id or row.doctor_id,
                      visit_reason=body.reason, reason=body.change_reason, expected_version=body.expected_version)
    result = update_intake(db, request, actor, row, change)
    db.commit()
    return result


@router.post("/encounters/{encounter_id}/reassign")
def reassign(encounter_id: int, body: Reassign, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    row = lock_intake_encounter(db, actor, encounter_id)
    return once(db, request, actor.user.id, f"encounter:reassign:{encounter_id}", key, body,
                lambda: update_intake(db, request, actor, row, body))


def update_intake(db, request, actor, row, body):
    from app.billing import bump_finance, charge_data, has_payments

    checked_version(row, body.expected_version)
    before_start = row.status in {"RECEIVED", "WAITING"}
    if before_start:
        require(not has_payments(db, row.id), "Không đổi phân công của lượt đã có khoản thu.", "PAYMENT_EXISTS")
    if not before_start:
        previous_available = db.scalar(
            select(
                exists().where(
                    Doctor.id == row.doctor_id,
                    Doctor.user_id == User.id,
                    User.active,
                    UserRole.user_id == User.id,
                    UserRole.role_code == "DOCTOR",
                )
            )
        )
        require(
            row.status in {"IN_EXAM", "WAITING_CLS", "CLINICAL_DONE"} and not previous_available,
            "Lượt đang xử lý chỉ được bàn giao nếu bác sĩ phụ trách đã mất quyền truy cập.",
        )
        require(
            body.room_id == row.room_id and body.visit_reason in {None, row.reason},
            "Giữ nguyên phòng và lý do đến khám khi bàn giao lượt đang xử lý.",
        )
    room = validate_assignment(db, body.room_id, body.doctor_id)
    before = {"doctor_id": row.doctor_id, "room_id": row.room_id, "queue_no": row.queue_no, "visit_reason": row.reason}
    if row.room_id != body.room_id:
        require_intake_slot(db, row.patient_id, body.room_id)
        row.intake_guard = True
        row.queue_no = next_number(db, body.room_id, row.queue_date)
        charge = consultation_charge(db, row.id)
        if charge is not None:
            fee_before = charge_data(charge)
            charge.description = f"Phí khám · {room.name}"
            charge.unit_price = room.consultation_price
            charge.reason = body.reason
            bump(charge)
            bump_finance(row)
            audit(
                db, request, actor.user.id, "UPDATE_CONSULTATION_CHARGE", "charge", charge.id,
                encounter_id=row.id, before=fee_before, after=charge_data(charge), reason=body.reason,
            )
    row.room_id, row.doctor_id = body.room_id, body.doctor_id
    if body.visit_reason is not None:
        row.reason = body.visit_reason
    bump(row)
    audit(
        db,
        request,
        actor.user.id,
        "REASSIGN",
        "encounter",
        row.id,
        encounter_id=row.id,
        before=before,
        after={"room_id": row.room_id, "doctor_id": row.doctor_id, "queue_no": row.queue_no, "visit_reason": row.reason},
        reason=body.reason,
    )
    db.add(
        StatusEvent(
            encounter_id=row.id,
            actor_id=actor.user.id,
            from_status=row.status,
            to_status=row.status,
            reason=body.reason,
        )
    )
    mark_day(db, row.queue_date)
    return serialize_encounter(db, actor, row)


@router.post("/encounters/{encounter_id}/reassign-doctor")
def hand_off_doctor(encounter_id: int, body: ReassignDoctor, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    need(actor, "MANAGER")
    row = lock_encounter(db, encounter_id)

    def command():
        checked_version(row, body.expected_version)
        require(row.status in FIRST_VISIT_ACTIVE, "Chỉ bàn giao lượt đang chờ hoặc đang xử lý.")
        require(body.doctor_id != row.doctor_id, "Chọn một bác sĩ khác để bàn giao.")
        validate_assignment(db, row.room_id, body.doctor_id)
        prior_doctor_id = row.doctor_id
        row.doctor_id = body.doctor_id
        bump(row)
        audit(db, request, actor.user.id, "HAND_OFF_DOCTOR", "encounter", row.id,
              encounter_id=row.id, before={"doctor_id": prior_doctor_id}, after={"doctor_id": row.doctor_id}, reason=body.reason)
        db.add(StatusEvent(encounter_id=row.id, actor_id=actor.user.id, from_status=row.status,
                           to_status=row.status, reason=body.reason))
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:reassign-doctor:{row.id}", key, body, command)


@router.post("/encounters/{encounter_id}/cancel")
def cancel_encounter(encounter_id: int, body: Reason, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.billing import bump_finance, charge_data, financial_summary, has_payments

    need(actor, "RECEPTION", "MANAGER")
    row = lock_encounter(db, encounter_id)
    prior_payment = has_payments(db, row.id)
    if prior_payment:
        require("MANAGER" in actor.roles, "Lượt đã thu cần được quản lý quyết toán trước khi hủy.", "PAYMENT_EXISTS")
    else:
        need(actor, "RECEPTION")

    def command():
        checked_version(row, body.expected_version)
        require(row.status in {"RECEIVED", "WAITING"} and row.started_at is None, "Chỉ hủy lượt chưa bắt đầu khám.")
        if prior_payment:
            pending = db.scalar(select(exists().where(
                ServiceOrder.encounter_id == row.id, ServiceOrder.sent_at.is_not(None),
                ServiceItem.order_id == ServiceOrder.id, ServiceItem.status.not_in(("CONFIRMED", "CANCELLED")),
            )))
            require(not pending, "Lượt vẫn còn dịch vụ cận lâm sàng đang xử lý.", "CLS_PENDING")
            financial = financial_summary(db, row)
            resolved = db.scalar(select(exists().where(
                Reconciliation.encounter_id == row.id, Reconciliation.kind == "ENCOUNTER_CANCEL", Reconciliation.status == "RESOLVED",
            )))
            require(
                resolved and not financial["has_open_reconciliation"] and financial["billed_total"] == financial["net_paid"] == 0,
                "Hoàn tất đối chiếu hủy và đưa phí, thu ròng về 0 trước khi hủy lượt.", "CANCELLATION_NOT_SETTLED",
            )
        else:
            orders_sent = db.scalar(select(exists().where(ServiceOrder.encounter_id == row.id, ServiceOrder.sent_at.is_not(None))))
            require(not orders_sent, "Lượt đã có chỉ định gửi đi.", "CLS_EXISTS")
            for charge in db.scalars(select(Charge).where(Charge.encounter_id == row.id, Charge.status == "ACTIVE")):
                before = charge_data(charge)
                charge.status = "CANCELLED"
                charge.reason = body.reason
                bump(charge)
                bump_finance(row)
                audit(
                    db, request, actor.user.id, "CANCEL_CHARGE", "charge", charge.id,
                    encounter_id=row.id, before=before, after=charge_data(charge), reason=body.reason,
                )
        transition(db, request, actor, row, "CANCELLED", body.reason)
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:cancel:{row.id}", key, body, command)


@router.post("/encounters/{encounter_id}/start")
def start(encounter_id: int, body: Version, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.billing import add_charge

    row = owned_encounter(db, actor, encounter_id, lock=True)

    def start_exam():
        checked_version(row, body.expected_version)
        require(row.status == "WAITING", "Chỉ lượt đang chờ mới được bắt đầu khám.")
        transition(db, request, actor, row, "IN_EXAM")
        if db.scalar(select(MedicalRecord.id).where(MedicalRecord.encounter_id == row.id)) is None:
            db.add(MedicalRecord(encounter_id=row.id))
        if consultation_charge(db, row.id) is None:
            # Older visits entered the queue before the system recorded consultation fees.
            room = db.get(Room, row.room_id, with_for_update={"read": True})
            add_charge(db, request, actor, row, "CONSULTATION", f"Phí khám · {room.name}", room.consultation_price)
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:start:{row.id}", key, body, start_exam)


@router.post("/encounters/{encounter_id}/resume")
def resume(encounter_id: int, body: Version, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.cls import cls_blockers

    row = owned_encounter(db, actor, encounter_id, lock=True)

    def command():
        checked_version(row, body.expected_version)
        require(row.status in {"WAITING_CLS", "IN_EXAM"}, "Lượt khám chưa ở trạng thái chờ cận lâm sàng.")
        blockers = cls_blockers(db, row.id)
        if blockers:
            raise Problem(
                409, "CLS_PENDING", "Lượt khám còn mục cận lâm sàng cần xử lý.", details={"blockers": blockers}
            )
        evaluate_encounter(db, request, actor, row)
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:resume:{row.id}", key, body, command)


class ReopenClinical(Reason):
    mode: Literal["CLINICAL"] = "CLINICAL"


@router.post("/encounters/{encounter_id}/reopen")
def reopen_clinical(encounter_id: int, body: ReopenClinical, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.clinical import open_clinical_review
    from app.cls import cls_blockers

    row = owned_encounter(db, actor, encounter_id, lock=True)

    def command():
        checked_version(row, body.expected_version)
        require(row.status in {"CLINICAL_DONE", "COMPLETED"}, "Chỉ mở lại lượt đã kết thúc chuyên môn.")
        open_clinical_review(
            db, request, actor, row, body.reason, "ENCOUNTER_REOPEN", waiting=bool(cls_blockers(db, row.id)), automatic=False,
        )
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:reopen:{row.id}", key, body, command)


class ClinicalComplete(Version):
    expected_version: int = Field(ge=1, validation_alias=AliasChoices("expected_encounter_version", "expected_version"))
    result_version_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=1000)
    review_note: str | None = Field(default=None, max_length=1000)
    draft_version_id: int | None = Field(default=None, gt=0)
    no_change_review: bool = False


@router.post("/encounters/{encounter_id}/clinical-complete")
@router.post("/encounters/{encounter_id}/clinical-confirmation")
def clinical_complete(encounter_id: int, body: ClinicalComplete, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    from app.clinical import (
        apply_result_review,
        checked_clinical_results,
        clinical_blockers,
        confirm_record_draft,
        finish_result_review,
        record_for,
    )

    row = owned_encounter(db, actor, encounter_id, lock=True)

    def command():
        checked_version(row, body.expected_version)
        if body.draft_version_id is not None:
            if body.no_change_review:
                raise Problem(422, "CLINICAL_CONFIRMATION_MODE", "Chọn xác nhận bản nháp hoặc giữ kết luận đã xác nhận.")
            result_ids = checked_clinical_results(db, row.id, body.result_version_ids)
            record = record_for(db, row.id)
            require(record is not None, "Lượt khám chưa có hồ sơ.")
            draft = confirm_record_draft(db, request, actor, record, body.draft_version_id)
            draft.review_note = body.review_note
            apply_result_review(db, actor, row, draft, result_ids, body.review_note or draft.revision_reason)
        blockers = clinical_blockers(db, row.id, include_review=False)
        if blockers:
            raise Problem(
                409, "CLINICAL_PENDING", "Còn nội dung chuyên môn cần xử lý.", details={"blockers": blockers}
            )
        if body.draft_version_id is None:
            finish_result_review(db, request, actor, row, body.result_version_ids, body.review_note, force=body.no_change_review)
        transition(db, request, actor, row, "CLINICAL_DONE")
        evaluate_encounter(db, request, actor, row)
        return serialize_encounter(db, actor, row)

    defaults = {"draft_version_id": None, "no_change_review": False}
    payload = body.model_dump(exclude={field for field, default in defaults.items() if getattr(body, field) == default})
    return once(db, request, actor.user.id, f"encounter:clinical-complete:{row.id}", key, payload, command)


@router.post("/encounters/{encounter_id}/complete")
def complete(encounter_id: int, body: Version, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    row = (
        lock_encounter(db, encounter_id) if actor.roles.intersection({"CASHIER", "MANAGER"})
        else owned_encounter(db, actor, encounter_id, lock=True)
    )

    def command():
        if row.status != "COMPLETED":
            checked_version(row, body.expected_version)
        require(row.status != "CANCELLED", "Lượt khám đã hủy.")
        blockers = completion_blockers(db, row)
        if blockers:
            raise Problem(
                409, "CLOSE_BLOCKED", "Chưa đủ điều kiện đóng lượt khám.", details={"blockers": blockers}
            )
        evaluate_encounter(db, request, actor, row)
        return serialize_encounter(db, actor, row)

    return once(db, request, actor.user.id, f"encounter:complete:{row.id}", key, body, command)


@router.get("/encounters/{encounter_id}/status-history")
@router.get("/encounters/{encounter_id}/timeline")
def status_history(
    encounter_id: int, actor: Current, db: Db, paging: Paging,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
):
    parts = db.execute(allowed_encounters(actor).where(Encounter.id == encounter_id)).one_or_none()
    if not parts:
        missing("Lượt khám")
    doctor = "DOCTOR" in actor.roles and parts[4].id == actor.user.id
    reception = "RECEPTION" in actor.roles
    query = (
        select(StatusEvent, User.display_name)
        .join(User, User.id == StatusEvent.actor_id)
        .where(StatusEvent.encounter_id == encounter_id)
    )
    if date_to == date.max or (date_from is not None and date_to is not None and date_from > date_to):
        raise Problem(422, "INVALID_DATE_RANGE", "Chọn khoảng ngày hợp lệ cho lịch sử trạng thái.")
    if date_from is not None:
        query = query.where(StatusEvent.created_at >= datetime.combine(date_from, time.min, LOCAL_TZ))
    if date_to is not None:
        query = query.where(StatusEvent.created_at < datetime.combine(date_to + timedelta(days=1), time.min, LOCAL_TZ))
    rows = db.execute(paging.apply(query.order_by(StatusEvent.id.desc()))).all()
    items = [
        {
            "id": row.id,
            "from_status": row.from_status,
            "to_status": row.to_status,
            "actor": name,
            "actor_type": row.actor_type,
            "triggered_by": row.actor_id if row.actor_type == "SYSTEM" else None,
            "created_at": row.created_at,
            "reason": row.reason if doctor or (reception and intake_status_event(row.from_status, row.to_status)) else None,
        }
        for row, name in rows
    ]
    return paging.pack(items, db.scalar(select(func.count()).select_from(query.subquery())))


def intake_status_event(previous, current):
    return previous in {None, "RECEIVED", "WAITING"} and current in {"RECEIVED", "WAITING", "CANCELLED"}


@router.get("/audit-logs")
def audit_logs(
    actor: Current, db: Db, paging: Paging,
    encounter_id: Annotated[int | None, Query(gt=0)] = None,
    target_type: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
    target_id: Annotated[int | None, Query(gt=0)] = None,
    actor_id: Annotated[int | None, Query(gt=0)] = None,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
):
    employee = aliased(User)
    query = select(AuditLog, employee.display_name).join(employee, employee.id == AuditLog.actor_id)
    can_read_clinical_reason = False
    if encounter_id is None:
        need(actor, "ADMIN")
        query = query.where(AuditLog.target_type.in_(("user", "catalog")))
    else:
        need(actor, "RECEPTION", "DOCTOR", "CASHIER", "MANAGER")
        encounter = db.execute(allowed_encounters(actor).where(Encounter.id == encounter_id)).one_or_none()
        if not encounter:
            missing("Lượt khám")
        query = query.where(AuditLog.encounter_id == encounter_id)
        targets = set()
        can_read_clinical_reason = "DOCTOR" in actor.roles and encounter[4].id == actor.user.id
        if can_read_clinical_reason:
            targets.update(
                {"encounter", "medical_record", "clinical_review", "prescription", "service_order", "service_item", "result"}
            )
        if "RECEPTION" in actor.roles:
            targets.add("encounter")
        if actor.roles.intersection({"CASHIER", "MANAGER"}):
            targets.update({"charge", "payment", "reconciliation", "charge_adjustment", "refund", "payment_correction"})
        visible = AuditLog.target_type.in_(targets)
        if "MANAGER" in actor.roles:
            visible = visible | ((AuditLog.target_type == "encounter") & (AuditLog.action == "HAND_OFF_DOCTOR"))
        query = query.where(visible)
    end = date_to or local_day()
    start = date_from or date.fromordinal(max(1, end.toordinal() - 89))
    if not start <= end < date.max or (end - start).days >= 90:
        raise Problem(422, "AUDIT_DATE_RANGE", "Chọn khoảng thời gian hợp lệ, tối đa 90 ngày.")
    query = query.where(
        AuditLog.created_at >= datetime.combine(start, time.min, LOCAL_TZ),
        AuditLog.created_at < datetime.combine(end + timedelta(days=1), time.min, LOCAL_TZ),
    )
    for column, value in ((AuditLog.target_type, target_type), (AuditLog.target_id, target_id), (AuditLog.actor_id, actor_id)):
        if value is not None:
            query = query.where(column == value)
    rows = db.execute(paging.apply(query.order_by(AuditLog.id.desc()))).all()
    data = [
        {
            "id": row.id,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "action": row.action,
            "actor": name,
            "actor_id": row.actor_id,
            "created_at": row.created_at,
            "before": row.before,
            "after": row.after,
            "reason": row.reason if can_read_clinical_reason or row.action != "ENCOUNTER_STATUS" or intake_status_event(
                (row.before or {}).get("status"), (row.after or {}).get("status"),
            ) else None,
            "correlation_id": row.correlation_id,
        }
        for row, name in rows
    ]
    return paging.pack(data, db.scalar(select(func.count()).select_from(query.subquery())))
