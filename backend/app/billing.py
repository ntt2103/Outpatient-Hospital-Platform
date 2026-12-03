from datetime import date, datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import AliasChoices, Field
from sqlalchemy import exists, func, select

from app.core import (
    LOCAL_TZ,
    MAX_VND,
    Db,
    IdempotencyKey,
    Input,
    Paging,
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
from app.encounters import lock_encounter, owned_encounter, transition
from app.identity import Current, need
from app.models import Charge, Encounter, Patient, Payment, Reconciliation, ServiceItem, ServiceOrder, User

router = APIRouter(tags=["Thu phí và đối chiếu"])
OPEN_BILLING = {"WAITING", "IN_EXAM", "WAITING_CLS", "CLINICAL_DONE"}
IssueKind = Literal["FEE_ERROR", "SERVICE_CANCEL", "RECEIPT_ERROR", "REFUND_ERROR", "CORRECTION_ERROR",
                    "ENCOUNTER_CANCEL", "OTHER"]


def financial_map(db, encounters):
    if not encounters:
        return {}
    ids = [row.id for row in encounters]
    due = (
        select(Charge.encounter_id, func.sum(Charge.unit_price * Charge.quantity).label("total"))
        .where(Charge.encounter_id.in_(ids), Charge.status == "ACTIVE")
        .group_by(Charge.encounter_id)
        .subquery()
    )
    paid = (
        select(Payment.encounter_id, func.sum(Payment.amount).label("collected"))
        .where(Payment.encounter_id.in_(ids))
        .group_by(Payment.encounter_id)
        .subquery()
    )
    flagged = exists().where(Reconciliation.encounter_id == Encounter.id, Reconciliation.status == "OPEN")
    snapshots = db.execute(
        select(
            Encounter.id,
            Encounter.status,
            func.coalesce(due.c.total, 0),
            func.coalesce(paid.c.collected, 0),
            flagged,
        )
        .outerjoin(due, due.c.encounter_id == Encounter.id)
        .outerjoin(paid, paid.c.encounter_id == Encounter.id)
        .where(Encounter.id.in_(ids))
    )
    summaries = {}
    for encounter_id, encounter_status, total, collected, requires_reconciliation in snapshots:
        total, collected = int(total), int(collected)
        if total == 0:
            status = "NOT_DUE" if encounter_status in {"CLINICAL_DONE", "COMPLETED"} else "NO_CHARGE"
        elif collected == total:
            status = "PAID"
        elif collected:
            status = "PARTIAL"
        else:
            status = "UNPAID"
        summaries[encounter_id] = {
            "total": total,
            "paid": collected,
            "balance": total - collected,
            "status": status,
            "reconciliation_required": requires_reconciliation,
        }
    return summaries


def financial_summary(db, encounter):
    return financial_map(db, [encounter])[encounter.id]


def has_payments(db, encounter_id):
    return db.scalar(select(exists().where(Payment.encounter_id == encounter_id)))


def charge_data(row):
    return {
        "id": row.id,
        "version": row.version,
        "encounter_id": row.encounter_id,
        "source_event_id": row.source_event_id,
        "source_kind": row.source_kind,
        "service_item_id": row.service_item_id,
        "description": row.description,
        "original_unit_price": row.original_unit_price,
        "unit_price": row.unit_price,
        "quantity": row.quantity,
        "amount": row.unit_price * row.quantity,
        "status": row.status,
        "reason": row.reason,
    }


def payment_data(row, cashier):
    return {
        "id": row.id,
        "code": row.code,
        "encounter_id": row.encounter_id,
        "amount": row.amount,
        "method": row.method,
        "reference": row.reference,
        "paid_at": row.paid_at,
        "cashier": cashier,
    }


def issue_data(row):
    return {
        "id": row.id,
        "version": row.version,
        "encounter_id": row.encounter_id,
        "kind": row.kind,
        "status": row.status,
        "reason": row.reason,
        "charge_id": row.charge_id,
        "payment_id": row.payment_id,
        "service_item_id": row.service_item_id,
        "created_at": row.created_at,
        "resolution_note": row.resolution_note,
        "resolved_at": row.resolved_at,
    }


def add_charge(db, request, actor, encounter, source_kind, description, unit_price, service_item_id=None):
    source_event = (
        f"consultation:{encounter.id}" if source_kind == "CONSULTATION" else f"cls:{service_item_id}"
    )
    row = Charge(
        encounter_id=encounter.id,
        source_kind=source_kind,
        service_item_id=service_item_id,
        source_event_id=source_event,
        description=description,
        original_unit_price=unit_price,
        unit_price=unit_price,
    )
    db.add(row)
    db.flush()
    audit(
        db,
        request,
        actor.user.id,
        "CREATE_CHARGE",
        "charge",
        row.id,
        encounter_id=encounter.id,
        after=charge_data(row),
    )
    return row


def open_issue(db, request, actor, encounter, reason, *, kind, charge_id=None, payment_id=None, service_item_id=None):
    require(encounter.status != "CANCELLED", "Lượt khám đã hủy.")
    if encounter.status == "COMPLETED":
        transition(db, request, actor, encounter, "CLINICAL_DONE", reason)
    row = Reconciliation(
        encounter_id=encounter.id,
        kind=kind,
        charge_id=charge_id,
        payment_id=payment_id,
        service_item_id=service_item_id,
        reason=reason,
        opened_by=actor.user.id,
    )
    db.add(row)
    db.flush()
    audit(
        db,
        request,
        actor.user.id,
        "OPEN_RECONCILIATION",
        "reconciliation",
        row.id,
        encounter_id=encounter.id,
        after={
            "kind": row.kind,
            "status": row.status,
            "charge_id": charge_id,
            "payment_id": payment_id,
            "service_item_id": service_item_id,
        },
        reason=reason,
    )
    return row


def billing_encounter(db, actor, encounter_id, lock=False):
    need(actor, "CASHIER", "MANAGER")
    if lock:
        return lock_encounter(db, encounter_id)
    row = db.get(Encounter, encounter_id)
    if not row:
        missing("Lượt khám")
    return row


def payment_query(encounter_id):
    return (
        select(Payment, User.display_name)
        .join(User, User.id == Payment.cashier_id)
        .where(Payment.encounter_id == encounter_id)
    )


@router.get("/encounters/{encounter_id}/financial-summary")
def summary(encounter_id: int, actor: Current, db: Db):
    encounter = (
        billing_encounter(db, actor, encounter_id)
        if actor.roles.intersection({"CASHIER", "MANAGER"})
        else owned_encounter(db, actor, encounter_id)
    )
    return financial_summary(db, encounter)


@router.get("/encounters/{encounter_id}/billing")
def billing(encounter_id: int, actor: Current, db: Db):
    encounter = billing_encounter(db, actor, encounter_id)
    charges = db.scalars(select(Charge).where(Charge.encounter_id == encounter.id).order_by(Charge.id))
    payments = db.execute(payment_query(encounter.id).order_by(Payment.id.desc())).all()
    issues = db.scalars(
        select(Reconciliation)
        .where(Reconciliation.encounter_id == encounter.id)
        .order_by(Reconciliation.id.desc())
    )
    return {
        "financial": financial_summary(db, encounter),
        "charges": [charge_data(row) for row in charges],
        "payments": [payment_data(row, cashier) for row, cashier in payments],
        "reconciliation_issues": [issue_data(row) for row in issues],
    }


@router.get("/encounters/{encounter_id}/charges")
def charges(encounter_id: int, actor: Current, db: Db, paging: Paging):
    billing_encounter(db, actor, encounter_id)
    query = select(Charge).where(Charge.encounter_id == encounter_id)
    rows = db.scalars(paging.apply(query.order_by(Charge.id))).all()
    return paging.pack(
        [charge_data(row) for row in rows], db.scalar(select(func.count()).select_from(query.subquery()))
    )


@router.get("/encounters/{encounter_id}/payments")
def payments(encounter_id: int, actor: Current, db: Db, paging: Paging):
    billing_encounter(db, actor, encounter_id)
    query = payment_query(encounter_id)
    rows = db.execute(paging.apply(query.order_by(Payment.id.desc()))).all()
    return paging.pack(
        [payment_data(row, cashier) for row, cashier in rows],
        db.scalar(select(func.count()).select_from(query.subquery())),
    )


@router.get("/payments/{payment_id}")
def get_payment(payment_id: int, actor: Current, db: Db):
    need(actor, "CASHIER", "MANAGER")
    parts = db.execute(
        select(Payment, User.display_name, Encounter.code, Patient.full_name, Patient.code)
        .join(User, User.id == Payment.cashier_id)
        .join(Encounter, Encounter.id == Payment.encounter_id)
        .join(Patient, Patient.id == Encounter.patient_id)
        .where(Payment.id == payment_id)
    ).one_or_none()
    if not parts:
        missing("Giao dịch")
    row, cashier, encounter_code, patient, patient_code = parts
    return {
        **payment_data(row, cashier),
        "encounter_code": encounter_code,
        "patient_name": patient,
        "patient_code": patient_code,
    }


class NewPayment(Version):
    amount: int = Field(gt=0, le=MAX_VND, strict=True)
    method: Literal["CASH", "TRANSFER"]
    reference: str | None = Field(default=None, max_length=120)


@router.post("/encounters/{encounter_id}/payments", status_code=201)
def record_payment(
    encounter_id: int, body: NewPayment, actor: Current, db: Db, request: Request, key: IdempotencyKey
):
    need(actor, "CASHIER")
    encounter = lock_encounter(db, encounter_id)

    def record():
        checked_version(encounter, body.expected_version)
        require(encounter.status in OPEN_BILLING, "Lượt khám chưa mở thu phí hoặc đã kết thúc.")
        values = financial_summary(db, encounter)
        require(
            body.amount <= values["balance"],
            "Số tiền thu vượt số dư còn phải thu.",
            "PAYMENT_EXCEEDS_BALANCE",
        )
        paid_at = now()
        row = Payment(
            encounter_id=encounter.id,
            code=code("PT"),
            amount=body.amount,
            method=body.method,
            reference=body.reference or None,
            paid_at=paid_at,
            cashier_id=actor.user.id,
        )
        db.add(row)
        bump(encounter)
        db.flush()
        payment = payment_data(row, actor.user.display_name)
        audit(
            db,
            request,
            actor.user.id,
            "RECORD_PAYMENT",
            "payment",
            row.id,
            encounter_id=encounter.id,
            before={"balance": values["balance"]},
            after={"code": row.code, "amount": row.amount, "balance": values["balance"] - row.amount},
        )
        mark_day(db, local_day(paid_at))
        return {
            **payment,
            "payment": payment,
            "financial": financial_summary(db, encounter),
            "encounter_version": encounter.version,
        }

    return once(db, actor.user.id, f"payment:{encounter.id}", key, body, record)


class AdjustCharge(Reason):
    unit_price: int = Field(ge=0, le=MAX_VND, strict=True)
    quantity: int = Field(ge=1, le=99, strict=True)


def change_charge(db, request, actor, charge_id, body, cancel=False):
    need(actor, "CASHIER", "MANAGER")
    encounter_id = db.scalar(select(Charge.encounter_id).where(Charge.id == charge_id))
    if not encounter_id:
        missing("Khoản phí")
    encounter = lock_encounter(db, encounter_id)
    charge = db.get(Charge, charge_id, with_for_update=True, populate_existing=True)
    checked_version(charge, body.expected_version)
    require(charge.status == "ACTIVE", "Khoản phí đã hủy.")
    before = charge_data(charge)
    if has_payments(db, encounter.id):
        issue = open_issue(db, request, actor, encounter, body.reason, kind="FEE_ERROR", charge_id=charge.id)
        bump(charge)
        bump(encounter)
        db.commit()
        return {"charge": charge_data(charge), "issue": issue_data(issue)}
    require(encounter.status in OPEN_BILLING, "Lượt khám không mở để điều chỉnh phí.")
    if cancel:
        charge.status = "CANCELLED"
    else:
        charge.unit_price, charge.quantity = body.unit_price, body.quantity
    charge.reason = body.reason
    bump(charge)
    bump(encounter)
    data = charge_data(charge)
    audit(
        db,
        request,
        actor.user.id,
        "CANCEL_CHARGE" if cancel else "ADJUST_CHARGE",
        "charge",
        charge.id,
        encounter_id=encounter.id,
        before=before,
        after=data,
        reason=body.reason,
    )
    db.commit()
    return {"charge": data, "issue": None}


@router.post("/charges/{charge_id}/adjust")
def adjust_charge(charge_id: int, body: AdjustCharge, actor: Current, db: Db, request: Request):
    return change_charge(db, request, actor, charge_id, body)


@router.post("/charges/{charge_id}/cancel")
def cancel_charge(charge_id: int, body: Reason, actor: Current, db: Db, request: Request):
    return change_charge(db, request, actor, charge_id, body, cancel=True)


class NewIssue(Input):
    reason: str = Field(min_length=3, max_length=500)
    kind: IssueKind = "OTHER"
    charge_id: int | None = Field(default=None, gt=0)
    payment_id: int | None = Field(default=None, gt=0)
    service_item_id: int | None = Field(default=None, gt=0)


class ResolveIssue(Version):
    resolution_note: str = Field(min_length=3, max_length=500, validation_alias=AliasChoices("resolution_note", "reason"))


@router.get("/encounters/{encounter_id}/reconciliation-issues")
def reconciliation_issues(encounter_id: int, actor: Current, db: Db, paging: Paging):
    billing_encounter(db, actor, encounter_id)
    query = select(Reconciliation).where(Reconciliation.encounter_id == encounter_id)
    rows = db.scalars(paging.apply(query.order_by(Reconciliation.id.desc()))).all()
    return paging.pack(
        [issue_data(row) for row in rows], db.scalar(select(func.count()).select_from(query.subquery()))
    )


@router.get("/reconciliation-issues")
def search_issues(
    actor: Current, db: Db, paging: Paging, status: Literal["OPEN", "RESOLVED"] | None = None,
    kind: IssueKind | None = None, start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
):
    need(actor, "CASHIER", "MANAGER")
    query = select(Reconciliation, Encounter.code).join(Encounter, Encounter.id == Reconciliation.encounter_id)
    if status:
        query = query.where(Reconciliation.status == status)
    if kind:
        query = query.where(Reconciliation.kind == kind)
    if start:
        query = query.where(Reconciliation.created_at >= datetime.combine(start, time.min, LOCAL_TZ))
    if end:
        query = query.where(Reconciliation.created_at <= datetime.combine(end, time.max, LOCAL_TZ))
    rows = db.execute(paging.apply(query.order_by(Reconciliation.id.desc()))).all()
    return paging.pack(
        [{**issue_data(row), "encounter_code": encounter_code} for row, encounter_code in rows],
        db.scalar(select(func.count()).select_from(query.subquery())),
    )


@router.post("/encounters/{encounter_id}/reconciliation-issues", status_code=201)
def create_issue(encounter_id: int, body: NewIssue, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    encounter = billing_encounter(db, actor, encounter_id, lock=True)

    def command():
        charge = db.get(Charge, body.charge_id) if body.charge_id else None
        if body.charge_id:
            require(charge and charge.encounter_id == encounter.id, "Khoản phí không thuộc lượt khám.", "ISSUE_LINK")
        if body.payment_id:
            payment = db.get(Payment, body.payment_id)
            require(payment and payment.encounter_id == encounter.id, "Khoản thu không thuộc lượt khám.", "ISSUE_LINK")
        if body.service_item_id:
            owner = db.scalar(select(ServiceOrder.encounter_id).join(ServiceItem).where(ServiceItem.id == body.service_item_id))
            require(owner == encounter.id, "Mục CLS không thuộc lượt khám.", "ISSUE_LINK")
            require(not charge or charge.service_item_id == body.service_item_id, "Mục CLS không khớp khoản phí.", "ISSUE_LINK")
        row = open_issue(
            db, request, actor, encounter, body.reason, kind=body.kind, charge_id=body.charge_id,
            payment_id=body.payment_id, service_item_id=body.service_item_id,
        )
        bump(encounter)
        return issue_data(row)

    return once(db, actor.user.id, f"reconciliation:create:{encounter.id}", key, body, command)


@router.post("/reconciliation-issues/{issue_id}/resolve")
def resolve_issue(issue_id: int, body: ResolveIssue, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    need(actor, "MANAGER")
    encounter_id = db.scalar(select(Reconciliation.encounter_id).where(Reconciliation.id == issue_id))
    if not encounter_id:
        missing("Vấn đề đối chiếu")
    encounter = lock_encounter(db, encounter_id)
    row = db.get(Reconciliation, issue_id, with_for_update=True, populate_existing=True)

    def command():
        checked_version(row, body.expected_version)
        require(row.status == "OPEN", "Vấn đề này đã được xử lý.")
        require(financial_summary(db, encounter)["balance"] == 0, "Cần quyết toán hết số dư.", "BALANCE_NOT_SETTLED")
        row.status, row.resolution_note, row.resolved_by, row.resolved_at = (
            "RESOLVED", body.resolution_note, actor.user.id, now(),
        )
        bump(row)
        bump(encounter)
        audit(
            db, request, actor.user.id, "RESOLVE_RECONCILIATION", "reconciliation", row.id,
            encounter_id=encounter.id, before={"status": "OPEN"}, after={"status": row.status},
            reason=body.resolution_note,
        )
        return issue_data(row)

    return once(db, actor.user.id, f"reconciliation:resolve:{issue_id}", key, body, command)
