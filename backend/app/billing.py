from datetime import date, datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import AliasChoices, Field
from sqlalchemy import exists, func, select

from app.core import (
    LOCAL_TZ,
    MAX_VND,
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
from app.encounters import evaluate_encounter, lock_encounter, owned_encounter, transition
from app.identity import Current, need
from app.models import (
    Charge,
    ChargeAdjustment,
    Encounter,
    Patient,
    Payment,
    PaymentCorrection,
    Reconciliation,
    Refund,
    ServiceItem,
    ServiceOrder,
    User,
)

router = APIRouter(tags=["Thu phí và đối chiếu"])
OPEN_BILLING = {"WAITING", "IN_EXAM", "WAITING_CLS", "CLINICAL_DONE"}
IssueKind = Literal["FEE_ERROR", "SERVICE_CANCEL", "RECEIPT_ERROR", "REFUND_ERROR", "CORRECTION_ERROR",
                    "ENCOUNTER_CANCEL", "OTHER"]


def sum_by_encounter(model, amount, ids):
    query = select(model.encounter_id, func.sum(amount).label("total")).group_by(model.encounter_id)
    return (query if ids is None else query.where(model.encounter_id.in_(ids))).subquery()


def financial_rows(ids=None):
    charges = (
        select(Charge.encounter_id, func.sum(Charge.unit_price * Charge.quantity).filter(Charge.status == "ACTIVE").label("total"))
        .group_by(Charge.encounter_id)
    )
    due = (charges if ids is None else charges.where(Charge.encounter_id.in_(ids))).subquery()
    adjustments = sum_by_encounter(ChargeAdjustment, ChargeAdjustment.delta_amount, ids)
    paid = sum_by_encounter(Payment, Payment.amount, ids)
    refunds = sum_by_encounter(Refund, Refund.amount, ids)
    corrections = sum_by_encounter(PaymentCorrection, PaymentCorrection.delta_amount, ids)
    flagged = exists().where(Reconciliation.encounter_id == Encounter.id, Reconciliation.status == "OPEN")
    query = (
        select(
            Encounter.id,
            Encounter.financial_version,
            due.c.encounter_id.is_not(None),
            func.coalesce(due.c.total, 0).label("base_total"),
            func.coalesce(adjustments.c.total, 0).label("adjustment_total"),
            func.coalesce(paid.c.total, 0).label("gross_paid"),
            func.coalesce(refunds.c.total, 0).label("refunded_total"),
            func.coalesce(corrections.c.total, 0).label("correction_total"),
            flagged,
        )
        .outerjoin(due, due.c.encounter_id == Encounter.id)
        .outerjoin(adjustments, adjustments.c.encounter_id == Encounter.id)
        .outerjoin(paid, paid.c.encounter_id == Encounter.id)
        .outerjoin(refunds, refunds.c.encounter_id == Encounter.id)
        .outerjoin(corrections, corrections.c.encounter_id == Encounter.id)
    )
    return query if ids is None else query.where(Encounter.id.in_(ids))


def financial_map(db, encounters):
    if not encounters:
        return {}
    snapshots = db.execute(financial_rows([row.id for row in encounters]))
    summaries = {}
    for encounter_id, version, has_charges, base, adjustments_total, gross, refunded, corrected, issue_open in snapshots:
        summaries[encounter_id] = financial_totals(
            int(base), int(adjustments_total), int(gross), int(refunded), int(corrected), has_charges, issue_open, version,
        )
    return summaries


def financial_totals(base, adjustments, gross, refunded, corrected, has_charges, issue_open, version):
    billed = base + adjustments
    net = gross - refunded + corrected
    balance = billed - net
    if balance < 0:
        state = "REFUND_DUE"
    elif not (has_charges or adjustments or gross or refunded or corrected):
        state = "NO_CHARGES"
    elif billed == 0:
        state = "NO_PAYMENT_REQUIRED"
    elif net == billed:
        state = "PAID"
    elif net:
        state = "PARTIALLY_PAID"
    else:
        state = "UNPAID"
    return {
        "base_total": base, "adjustment_total": adjustments, "billed_total": billed,
        "gross_paid": gross, "refunded_total": refunded, "correction_total": corrected, "net_paid": net, "balance": balance,
        "amount_due": max(balance, 0), "refund_due": max(-balance, 0),
        "financial_state": state, "financial_version": version, "has_open_reconciliation": issue_open,
        "total": billed, "paid": net, "status": state, "reconciliation_required": issue_open,
    }


def financial_summary(db, encounter):
    return financial_map(db, [encounter])[encounter.id]


def bump_finance(encounter):
    encounter.financial_version += 1


def check_financial_version(encounter, expected):
    require(
        encounter.financial_version == expected, "Tài chính vừa thay đổi. Hãy tải lại và kiểm tra.", "VERSION_CONFLICT",
    )


def check_money_limits(summary):
    unsigned_totals = ("base_total", "billed_total", "gross_paid", "refunded_total", "net_paid")
    signed_totals = ("adjustment_total", "correction_total", "balance")
    if any(not 0 <= summary[key] <= MAX_VND for key in unsigned_totals) or any(
        abs(summary[key]) > MAX_VND for key in signed_totals
    ):
        raise Problem(422, "AMOUNT_OUT_OF_RANGE", "Tổng tiền phải nằm trong giới hạn cho phép của lượt khám.")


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


def payment_contributions(db, payments):
    if not payments:
        return {}
    ids = [row.id for row in payments]
    refunded = dict(db.execute(select(Refund.payment_id, func.sum(Refund.amount)).where(
        Refund.payment_id.in_(ids),
    ).group_by(Refund.payment_id)).all())
    corrected = dict(db.execute(select(PaymentCorrection.root_payment_id, func.sum(PaymentCorrection.delta_amount)).where(
        PaymentCorrection.root_payment_id.in_(ids),
    ).group_by(PaymentCorrection.root_payment_id)).all())
    return {row.id: row.amount - int(refunded.get(row.id, 0)) + int(corrected.get(row.id, 0)) for row in payments}


def payment_data(row, cashier, contribution=None):
    return {
        "id": row.id,
        "code": row.code,
        "encounter_id": row.encounter_id,
        "amount": row.amount,
        "contribution": row.amount if contribution is None else contribution,
        "method": row.method,
        "reference": row.reference,
        "paid_at": row.paid_at,
        "cashier": cashier,
    }


def refund_data(row):
    doc = row.document_snapshot
    return {
        "id": row.id, "issue_id": row.issue_id, "payment_id": row.payment_id,
        "code": row.code, "payment_code": doc["payment_code"], "amount": row.amount,
        "method": row.method, "reference": row.reference, "reason": row.reason,
        "recorded_at": row.recorded_at, "recorded_by": doc["recorded_by"],
    }


def correction_data(row):
    doc = row.document_snapshot
    return {
        "id": row.id, "code": row.code, "issue_id": row.issue_id, "root_payment_id": row.root_payment_id,
        "root_payment_code": doc["root_payment_code"], "target_type": row.target_type, "target_id": row.target_id,
        "target_code": doc["target_code"], "amount": row.amount, "delta_amount": row.delta_amount,
        "reason": row.reason, "evidence_note": row.evidence_note, "approved_at": row.approved_at,
        "approved_by": doc["approved_by"],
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


def adjustment_data(row):
    return {
        "id": row.id, "issue_id": row.issue_id, "charge_id": row.charge_id,
        "delta_amount": row.delta_amount, "reason": row.reason,
        "approved_by": row.approved_by, "approved_at": row.created_at,
        "reverses_adjustment_id": row.reverses_adjustment_id,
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
    bump_finance(encounter)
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
        transition(db, request, actor, encounter, "CLINICAL_DONE", reason, automatic=True)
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
    bump_finance(encounter)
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
    contributions = payment_contributions(db, [row for row, _ in payments])
    refunds = db.scalars(select(Refund).where(Refund.encounter_id == encounter.id).order_by(Refund.id.desc()))
    corrections = db.scalars(select(PaymentCorrection).where(
        PaymentCorrection.encounter_id == encounter.id,
    ).order_by(PaymentCorrection.id.desc()))
    issues = db.scalars(
        select(Reconciliation)
        .where(Reconciliation.encounter_id == encounter.id)
        .order_by(Reconciliation.id.desc())
    )
    adjustments = db.scalars(select(ChargeAdjustment).where(ChargeAdjustment.encounter_id == encounter.id).order_by(ChargeAdjustment.id))
    return {
        "financial": financial_summary(db, encounter),
        "charges": [charge_data(row) for row in charges],
        "payments": [payment_data(row, cashier, contributions[row.id]) for row, cashier in payments],
        "refunds": [refund_data(row) for row in refunds],
        "payment_corrections": [correction_data(row) for row in corrections],
        "adjustments": [adjustment_data(row) for row in adjustments],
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
    contributions = payment_contributions(db, [row for row, _ in rows])
    return paging.pack(
        [payment_data(row, cashier, contributions[row.id]) for row, cashier in rows],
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
        **payment_data(row, cashier, payment_contributions(db, [row])[row.id]),
        "encounter_code": encounter_code,
        "patient_name": patient,
        "patient_code": patient_code,
    }


def payment_document(row, encounter, patient, cashier):
    return {
        "clinic_name": "Phòng khám ngoại trú", "code": row.code, "encounter_code": encounter.code,
        "patient_name": patient.full_name, "patient_code": patient.code, "patient_dob": patient.dob,
        "cashier": cashier, "paid_at": row.paid_at, "amount": row.amount,
        "method": row.method, "reference": row.reference,
    }


@router.get("/payments/{payment_id}/print")
def print_payment(payment_id: int, actor: Current, db: Db):
    need(actor, "CASHIER", "MANAGER")
    row = db.get(Payment, payment_id)
    if row is None:
        missing("Phiếu thu")
    if row.document_snapshot is not None:
        return row.document_snapshot
    encounter = db.get(Encounter, row.encounter_id)
    patient = db.get(Patient, encounter.patient_id)
    cashier = db.get(User, row.cashier_id)
    return {**payment_document(row, encounter, patient, cashier.display_name), "snapshot_status": "LEGACY"}


class TransferInput(Input):
    method: Literal["CASH", "TRANSFER"]
    reference: str | None = Field(default=None, max_length=120)
    override_reason: str | None = Field(default=None, max_length=1000)


def transfer_reference(db, body):
    if body.method != "TRANSFER":
        return None, []
    if not body.reference:
        raise Problem(422, "TRANSFER_REFERENCE_REQUIRED", "Cần nhập mã tham chiếu chuyển khoản.", {
            "reference": "Nhập mã đã kiểm tra trên chứng từ.",
        })
    key = " ".join(body.reference.split()).upper()
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 284132))))
    matches = db.scalars(select(Payment.code).where(Payment.method == "TRANSFER", Payment.reference_key == key)
                         .order_by(Payment.id)).all()
    matches.extend(db.scalars(select(Refund.code).where(Refund.method == "TRANSFER", Refund.reference_key == key)
                              .order_by(Refund.id)).all())
    if matches and not body.override_reason:
        raise Problem(409, "TRANSFER_REFERENCE_DUPLICATE", "Mã tham chiếu đã xuất hiện trong các chứng từ sau.", {
            "override_reason": "Nhập lý do nếu đã kiểm tra và vẫn cần ghi nhận khoản này.",
        }, list(matches))
    return key, list(matches)


class NewPayment(TransferInput):
    amount: int = Field(gt=0, le=MAX_VND, strict=True)
    expected_version: int | None = Field(default=None, ge=1)
    expected_financial_version: int | None = Field(default=None, ge=1)


@router.post("/encounters/{encounter_id}/payments", status_code=201)
def record_payment(
    encounter_id: int, body: NewPayment, actor: Current, db: Db, request: Request, key: IdempotencyKey
):
    need(actor, "CASHIER")
    encounter = lock_encounter(db, encounter_id)

    def record():
        if body.expected_financial_version is None:
            if body.expected_version is None:
                raise Problem(422, "VERSION_REQUIRED", "Cần gửi phiên bản tài chính của lượt khám.")
            checked_version(encounter, body.expected_version)
        else:
            check_financial_version(encounter, body.expected_financial_version)
        require(encounter.status in OPEN_BILLING, "Lượt khám chưa mở thu phí hoặc đã kết thúc.")
        values = financial_summary(db, encounter)
        require(
            body.amount <= values["balance"],
            "Số tiền thu vượt số dư còn phải thu.",
            "PAYMENT_EXCEEDS_BALANCE",
        )
        reference_key, duplicate_codes = transfer_reference(db, body)
        paid_at = now()
        row = Payment(
            encounter_id=encounter.id,
            code=code("PT"),
            amount=body.amount,
            method=body.method,
            reference=body.reference or None,
            reference_key=reference_key,
            override_reason=body.override_reason if duplicate_codes else None,
            paid_at=paid_at,
            cashier_id=actor.user.id,
            request_key=key,
        )
        patient = db.get(Patient, encounter.patient_id)
        charges = db.scalars(select(Charge).where(Charge.encounter_id == encounter.id, Charge.status == "ACTIVE")
                             .order_by(Charge.id)).all()
        row.document_snapshot = jsonable_encoder({
            **payment_document(row, encounter, patient, actor.user.display_name), "snapshot_status": "RECORDED",
            "billed_total": values["billed_total"], "adjustment_total": values["adjustment_total"],
            "balance_before": values["balance"], "balance_after": values["balance"] - row.amount,
            "charges": [{"description": charge.description, "source_kind": charge.source_kind,
                         "amount": charge.unit_price * charge.quantity} for charge in charges],
        })
        db.add(row)
        bump(encounter)
        bump_finance(encounter)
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
            after={
                "code": row.code, "amount": row.amount, "balance": values["balance"] - row.amount,
                "duplicate_reference_documents": duplicate_codes, "override_reason": row.override_reason,
            },
        )
        mark_day(db, local_day(paid_at))
        financial = financial_summary(db, encounter)
        check_money_limits(financial)
        evaluate_encounter(db, request, actor, encounter)
        return {
            **payment,
            "payment": payment,
            "financial": financial,
            "encounter_version": encounter.version,
        }

    optional = {"expected_version", "expected_financial_version", "override_reason"}
    payload = body.model_dump(exclude={name for name in optional if getattr(body, name) is None})
    return once(db, request, actor.user.id, f"payment:{encounter.id}", key, payload, record)


class AdjustCharge(Reason):
    unit_price: int = Field(ge=0, le=MAX_VND, strict=True)
    quantity: int = Field(ge=1, le=99, strict=True)


def change_charge(db, request, actor, charge_id, body, key, *, cancel=False):
    need(actor, "CASHIER", "MANAGER")
    encounter_id = db.scalar(select(Charge.encounter_id).where(Charge.id == charge_id))
    if not encounter_id:
        missing("Khoản phí")
    encounter = lock_encounter(db, encounter_id)
    charge = db.get(Charge, charge_id, with_for_update=True, populate_existing=True)

    def command():
        checked_version(charge, body.expected_version)
        require(charge.status == "ACTIVE", "Khoản phí đã hủy.")
        before = charge_data(charge)
        if has_payments(db, encounter.id):
            issue = open_issue(db, request, actor, encounter, body.reason, kind="FEE_ERROR", charge_id=charge.id)
            bump(charge)
            bump(encounter)
            return {"charge": charge_data(charge), "issue": issue_data(issue)}
        require(encounter.status in OPEN_BILLING, "Lượt khám không mở để điều chỉnh phí.")
        if cancel:
            charge.status = "CANCELLED"
        else:
            charge.unit_price, charge.quantity = body.unit_price, body.quantity
        charge.reason = body.reason
        bump(charge)
        bump(encounter)
        bump_finance(encounter)
        data = charge_data(charge)
        check_money_limits(financial_summary(db, encounter))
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
        evaluate_encounter(db, request, actor, encounter)
        return {"charge": data, "issue": None}

    operation = "cancel" if cancel else "adjust"
    return once(db, request, actor.user.id, f"charge:{operation}:{charge_id}", key, body, command)


@router.post("/charges/{charge_id}/adjust")
def adjust_charge(charge_id: int, body: AdjustCharge, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    return change_charge(db, request, actor, charge_id, body, key)


@router.post("/charges/{charge_id}/cancel")
def cancel_charge(charge_id: int, body: Reason, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    return change_charge(db, request, actor, charge_id, body, key, cancel=True)


class NewIssue(Input):
    reason: str = Field(min_length=3, max_length=500)
    kind: IssueKind = "OTHER"
    charge_id: int | None = Field(default=None, gt=0)
    payment_id: int | None = Field(default=None, gt=0)
    service_item_id: int | None = Field(default=None, gt=0)


class ResolveIssue(Version):
    resolution_note: str = Field(min_length=3, max_length=500, validation_alias=AliasChoices("resolution_note", "reason"))
    expected_financial_version: int | None = Field(default=None, ge=1)


class FinancialCommand(Input):
    expected_financial_version: int = Field(ge=1)


class AdjustAfterPayment(FinancialCommand):
    charge_id: int = Field(gt=0)
    delta_amount: int = Field(ge=-MAX_VND, le=MAX_VND, strict=True)
    reason: str = Field(min_length=3, max_length=500)
    reverses_adjustment_id: int | None = Field(default=None, gt=0)


def lock_issue(db, issue_id):
    encounter_id = db.scalar(select(Reconciliation.encounter_id).where(Reconciliation.id == issue_id))
    if encounter_id is None:
        missing("Vấn đề đối chiếu")
    encounter = lock_encounter(db, encounter_id)
    return db.get(Reconciliation, issue_id, with_for_update=True, populate_existing=True), encounter


@router.post("/reconciliation-issues/{issue_id}/adjustments", status_code=201)
def adjust_after_payment(issue_id: int, body: AdjustAfterPayment, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    need(actor, "MANAGER")
    issue, encounter = lock_issue(db, issue_id)

    def command():
        check_financial_version(encounter, body.expected_financial_version)
        require(issue.status == "OPEN", "Vấn đề này đã được xử lý.")
        require(has_payments(db, encounter.id), "Điều chỉnh sau thu cần có khoản thu đã ghi nhận.")
        charge = db.get(Charge, body.charge_id)
        require(charge and charge.encounter_id == encounter.id, "Khoản phí không thuộc lượt khám.", "ISSUE_LINK")
        require(issue.charge_id in (None, charge.id), "Khoản phí không khớp vấn đề đã mở.", "ISSUE_LINK")
        require(charge.status == "ACTIVE", "Khoản phí đã hủy.")
        if body.delta_amount == 0:
            raise Problem(422, "ADJUSTMENT_ZERO", "Số tiền điều chỉnh phải khác 0.")

        if body.reverses_adjustment_id is not None:
            original = db.get(ChargeAdjustment, body.reverses_adjustment_id)
            require(original and original.charge_id == charge.id, "Bút toán gốc không khớp khoản phí.", "ISSUE_LINK")
            reversed_total = db.scalar(select(func.coalesce(func.sum(func.abs(ChargeAdjustment.delta_amount)), 0)).where(
                ChargeAdjustment.reverses_adjustment_id == original.id,
            ))
            require(
                body.delta_amount * original.delta_amount < 0 and reversed_total + abs(body.delta_amount) <= abs(original.delta_amount),
                "Bút toán bù trừ phải ngược dấu và nằm trong phần điều chỉnh gốc còn lại.", "ADJUSTMENT_EXCEEDS_ORIGINAL",
            )

        existing = db.scalar(select(func.coalesce(func.sum(ChargeAdjustment.delta_amount), 0)).where(
            ChargeAdjustment.charge_id == charge.id,
        ))
        charge_total = charge.unit_price * charge.quantity + existing
        adjusted_total = charge_total + body.delta_amount
        if not 0 <= adjusted_total <= MAX_VND:
            raise Problem(422, "CHARGE_TOTAL_OUT_OF_RANGE", "Giá trị khoản phí sau điều chỉnh nằm ngoài giới hạn.")
        entry = ChargeAdjustment(
            encounter_id=encounter.id, issue_id=issue.id, approved_by=actor.user.id, **body.model_dump(
                exclude={"expected_financial_version"},
            ),
        )
        db.add(entry)
        bump(encounter)
        bump_finance(encounter)
        db.flush()
        financial = financial_summary(db, encounter)
        check_money_limits(financial)
        data = adjustment_data(entry)
        audit(
            db, request, actor.user.id, "APPROVE_CHARGE_ADJUSTMENT", "charge_adjustment", entry.id,
            encounter_id=encounter.id, reason=body.reason,
            before={"charge_total": charge_total, "balance": financial["balance"] - body.delta_amount},
            after={**data, "charge_total": adjusted_total, "balance": financial["balance"]},
        )
        evaluate_encounter(db, request, actor, encounter)
        return {"adjustment": data, "financial": financial}

    return once(db, request, actor.user.id, f"reconciliation:adjust:{issue.id}", key, body, command)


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

    return once(db, request, actor.user.id, f"reconciliation:create:{encounter.id}", key, body, command)


@router.post("/reconciliation-issues/{issue_id}/resolve")
def resolve_issue(issue_id: int, body: ResolveIssue, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    need(actor, "MANAGER")
    row, encounter = lock_issue(db, issue_id)

    def command():
        checked_version(row, body.expected_version)
        if body.expected_financial_version is not None:
            check_financial_version(encounter, body.expected_financial_version)
        require(row.status == "OPEN", "Vấn đề này đã được xử lý.")
        require(financial_summary(db, encounter)["balance"] == 0, "Cần quyết toán hết số dư.", "BALANCE_NOT_SETTLED")
        row.status, row.resolution_note, row.resolved_by, row.resolved_at = (
            "RESOLVED", body.resolution_note, actor.user.id, now(),
        )
        bump(row)
        bump(encounter)
        bump_finance(encounter)
        audit(
            db, request, actor.user.id, "RESOLVE_RECONCILIATION", "reconciliation", row.id,
            encounter_id=encounter.id, before={"status": "OPEN"}, after={"status": row.status},
            reason=body.resolution_note,
        )
        evaluate_encounter(db, request, actor, encounter)
        return issue_data(row)

    payload = body if body.expected_financial_version is not None else body.model_dump(exclude={"expected_financial_version"})
    return once(db, request, actor.user.id, f"reconciliation:resolve:{issue_id}", key, payload, command)
