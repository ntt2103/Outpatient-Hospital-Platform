from typing import Literal

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import func, select

from app.billing import (
    FinancialCommand,
    bump_finance,
    check_financial_version,
    check_money_limits,
    correction_data,
    financial_summary,
    lock_issue,
    payment_contributions,
)
from app.core import MAX_VND, Db, IdempotencyKey, audit, bump, code, missing, now, once, require
from app.encounters import evaluate_encounter
from app.identity import Current, need
from app.models import Patient, Payment, PaymentCorrection, Refund

router = APIRouter(tags=["Sửa ghi nhận tài chính"])


class NewCorrection(FinancialCommand):
    target_type: Literal["PAYMENT", "REFUND", "CORRECTION"]
    target_id: int = Field(gt=0)
    amount: int = Field(gt=0, le=MAX_VND, strict=True)
    reason: str = Field(min_length=1, max_length=1000)
    evidence_note: str = Field(min_length=1, max_length=1000)


def correction_target(db, encounter, body):
    model = {"PAYMENT": Payment, "REFUND": Refund, "CORRECTION": PaymentCorrection}[body.target_type]
    target = db.get(model, body.target_id)
    require(target and target.encounter_id == encounter.id, "Chứng từ cần sửa không thuộc lượt khám.", "ISSUE_LINK")
    if body.target_type == "PAYMENT":
        return target, target.id, target.amount
    if body.target_type == "REFUND":
        return target, target.payment_id, -target.amount
    return target, target.root_payment_id, target.delta_amount


@router.post("/reconciliation-issues/{issue_id}/payment-corrections", status_code=201)
def record_correction(issue_id: int, body: NewCorrection, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    need(actor, "MANAGER")
    issue, encounter = lock_issue(db, issue_id)

    def command():
        check_financial_version(encounter, body.expected_financial_version)
        require(issue.status == "OPEN", "Vấn đề này đã được xử lý.")
        target, root_id, effect = correction_target(db, encounter, body)
        payment = db.get(Payment, root_id)
        require(payment and payment.encounter_id == encounter.id, "Khoản thu gốc không thuộc lượt khám.", "ISSUE_LINK")
        corrected = db.scalar(select(func.coalesce(func.sum(PaymentCorrection.amount), 0)).where(
            PaymentCorrection.target_type == body.target_type, PaymentCorrection.target_id == body.target_id,
        ))
        require(corrected + body.amount <= abs(effect), "Số tiền vượt phần còn được sửa của chứng từ.", "CORRECTION_EXCEEDS_TARGET")
        delta = -body.amount if effect > 0 else body.amount
        contribution = payment_contributions(db, [payment])[payment.id]
        require(
            0 <= contribution + delta <= payment.amount,
            "Số tiền ghi nhận còn lại sẽ vượt giới hạn của khoản thu gốc.", "CORRECTION_EXCEEDS_PAYMENT",
        )
        before = financial_summary(db, encounter)
        entry = PaymentCorrection(
            encounter_id=encounter.id, issue_id=issue.id, root_payment_id=payment.id,
            code=code("SC"), target_type=body.target_type, target_id=target.id, amount=body.amount,
            delta_amount=delta, reason=body.reason, evidence_note=body.evidence_note,
            approved_by=actor.user.id, approved_at=now(), request_key=key,
        )
        patient = db.get(Patient, encounter.patient_id)
        entry.document_snapshot = jsonable_encoder({
            "clinic_name": "Phòng khám ngoại trú",
            "code": entry.code,
            "encounter_code": encounter.code,
            "patient_code": patient.code,
            "patient_name": patient.full_name,
            "patient_dob": patient.dob,
            "approved_by": actor.user.display_name,
            "approved_at": entry.approved_at,
            "root_payment_code": payment.code,
            "target_type": body.target_type,
            "target_code": target.code,
            "amount": entry.amount,
            "delta_amount": entry.delta_amount,
            "reason": entry.reason,
            "evidence_note": entry.evidence_note,
            "balance_before": before["balance"],
            "balance_after": before["balance"] - entry.delta_amount,
        })
        db.add(entry)
        bump(encounter)
        bump_finance(encounter)
        db.flush()
        financial = financial_summary(db, encounter)
        check_money_limits(financial)
        data = correction_data(entry)
        audit(
            db, request, actor.user.id, "RECORD_PAYMENT_CORRECTION", "payment_correction", entry.id,
            encounter_id=encounter.id, reason=body.reason,
            before={"balance": before["balance"], "payment_contribution": contribution},
            after={**data, "balance": financial["balance"], "payment_contribution": contribution + delta},
        )
        evaluate_encounter(db, request, actor, encounter)
        return {"correction": data, "financial": financial}

    return once(db, request, actor.user.id, f"reconciliation:correct:{issue.id}", key, body, command)


@router.get("/payment-corrections/{correction_id}/print")
def print_correction(correction_id: int, actor: Current, db: Db):
    need(actor, "CASHIER", "MANAGER")
    entry = db.get(PaymentCorrection, correction_id)
    if entry is None:
        missing("Chứng từ sửa ghi nhận")
    return entry.document_snapshot
