from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from pydantic import Field

from app.billing import (
    FinancialCommand,
    TransferInput,
    bump_finance,
    check_financial_version,
    check_money_limits,
    financial_summary,
    lock_issue,
    payment_contributions,
    refund_data,
    transfer_reference,
)
from app.core import MAX_VND, Db, IdempotencyKey, audit, bump, code, missing, now, once, require
from app.encounters import evaluate_encounter
from app.identity import Current, need
from app.models import Patient, Payment, Refund

router = APIRouter(tags=["Hoàn tiền"])


class NewRefund(FinancialCommand, TransferInput):
    payment_id: int = Field(gt=0)
    amount: int = Field(gt=0, le=MAX_VND, strict=True)
    reason: str = Field(min_length=3, max_length=1000)


def refund_snapshot(db, actor, encounter, refund, payment, summary):
    patient = db.get(Patient, encounter.patient_id)
    return jsonable_encoder({
        "clinic_name": "Phòng khám ngoại trú",
        "code": refund.code,
        "encounter_code": encounter.code,
        "patient_code": patient.code,
        "patient_name": patient.full_name,
        "patient_dob": patient.dob,
        "recorded_by": actor.user.display_name,
        "recorded_at": refund.recorded_at,
        "payment_code": payment.code,
        "method": refund.method,
        "reference": refund.reference,
        "amount": refund.amount,
        "reason": refund.reason,
        "balance_before": summary["balance"],
        "balance_after": summary["balance"] + refund.amount,
    })


@router.post("/reconciliation-issues/{issue_id}/refunds", status_code=201)
def record_refund(issue_id: int, body: NewRefund, actor: Current, db: Db, request: Request, key: IdempotencyKey):
    need(actor, "CASHIER")
    issue, encounter = lock_issue(db, issue_id)

    def command():
        check_financial_version(encounter, body.expected_financial_version)
        require(issue.status == "OPEN", "Vấn đề này đã được xử lý.")
        payment = db.get(Payment, body.payment_id)
        require(payment and payment.encounter_id == encounter.id, "Khoản thu không thuộc lượt khám.", "ISSUE_LINK")
        summary = financial_summary(db, encounter)
        require(
            body.amount <= summary["refund_due"], "Số tiền vượt mức cần hoàn của lượt khám.", "REFUND_EXCEEDS_DUE",
        )
        available = payment_contributions(db, [payment])[payment.id]
        require(body.amount <= available, "Số tiền vượt phần còn lại của khoản thu gốc.", "REFUND_EXCEEDS_PAYMENT")
        reference_key, duplicate_codes = transfer_reference(db, body)
        refund = Refund(
            encounter_id=encounter.id, issue_id=issue.id, payment_id=payment.id,
            code=code("HT"), amount=body.amount, method=body.method, reference=body.reference or None,
            reference_key=reference_key, override_reason=body.override_reason if duplicate_codes else None,
            reason=body.reason, recorded_by=actor.user.id, recorded_at=now(), request_key=key,
        )
        refund.document_snapshot = refund_snapshot(db, actor, encounter, refund, payment, summary)
        db.add(refund)
        bump(encounter)
        bump_finance(encounter)
        db.flush()
        financial = financial_summary(db, encounter)
        check_money_limits(financial)
        data = refund_data(refund)
        audit(
            db, request, actor.user.id, "RECORD_REFUND", "refund", refund.id,
            encounter_id=encounter.id, reason=body.reason, before={"balance": summary["balance"]},
            after={
                **data, "balance": financial["balance"], "duplicate_reference_documents": duplicate_codes,
                "override_reason": refund.override_reason,
            },
        )
        evaluate_encounter(db, request, actor, encounter)
        return {"refund": data, "financial": financial}

    return once(db, request, actor.user.id, f"reconciliation:refund:{issue_id}", key, body, command)


@router.get("/refunds/{refund_id}/print")
def print_refund(refund_id: int, actor: Current, db: Db):
    need(actor, "CASHIER", "MANAGER")
    refund = db.get(Refund, refund_id)
    if refund is None:
        missing("Phiếu hoàn tiền")
    return refund.document_snapshot
