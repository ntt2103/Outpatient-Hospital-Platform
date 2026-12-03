from typing import Annotated

from fastapi import APIRouter, Path

from app.core import Db, missing
from app.identity import Current
from app.models import Idempotency

router = APIRouter(tags=["Khôi phục thao tác"])

NAMES = {
    "user:create": "users.create",
    "user:reset-password": "users.reset-password",
    "catalog:create": "catalog.create",
    "patient:create": "patients.create",
    "encounter:create": "encounters.create",
    "encounter:cancel": "encounters.cancel",
    "encounter:start": "encounters.start",
    "encounter:reassign": "encounters.reassign",
    "encounter:queue": "encounters.queue",
    "encounter:resume": "encounters.resume",
    "encounter:reassign-doctor": "encounters.reassign-doctor",
    "encounter:reopen": "encounters.reopen",
    "encounter:clinical-complete": "encounters.clinical-complete",
    "encounter:complete": "encounters.complete",
    "medical-record:confirm": "medical-records.confirm",
    "medical-record:revise": "medical-records.revise",
    "medical-record:discard": "medical-records.discard",
    "service-order:create": "service-orders.create",
    "service-order:submit": "service-orders.submit",
    "service-order:cancel": "service-orders.cancel",
    "service-item:accept": "service-items.accept",
    "service-item:reassign": "service-items.reassign",
    "service-item:takeover": "service-items.takeover",
    "service-item:request-info": "service-items.request-info",
    "service-item:supply-info": "service-items.supply-info",
    "service-item:cancel": "service-items.cancel",
    "service-item:cancel-legacy": "service-items.cancel-legacy",
    "result:submit": "results.submit",
    "result:create-draft": "results.create-draft",
    "result:return": "results.return",
    "result:confirm": "results.confirm",
    "result:attachment": "results.attachment",
    "result:remove-attachment": "results.remove-attachment",
    "result:amend": "results.amend",
    "result:revoke": "results.revoke",
    "result:discard": "results.discard",
    "prescription:create": "prescriptions.create",
    "prescription:confirm": "prescriptions.confirm",
    "prescription:handover": "prescriptions.handover",
    "prescription:amend": "prescriptions.amend",
    "prescription:cancel": "prescriptions.cancel",
    "payment": "payments.create",
    "charge:adjust": "charges.adjust",
    "charge:cancel": "charges.cancel",
    "reconciliation:create": "reconciliation.create",
    "reconciliation:adjust": "reconciliation.adjust",
    "reconciliation:refund": "reconciliation.refund",
    "reconciliation:correct": "reconciliation.correct",
    "reconciliation:resolve": "reconciliation.resolve",
}
STORAGE_NAMES = {name: stored for stored, name in NAMES.items()}
CREATED = {
    "users.create", "catalog.create", "patients.create", "encounters.create", "service-orders.create", "results.attachment",
    "results.amend", "results.create-draft", "prescriptions.create",
    "prescriptions.amend", "payments.create", "reconciliation.create", "reconciliation.adjust", "reconciliation.refund",
    "reconciliation.correct",
}
NESTED_RESULT_FIELDS = {
    "charges.adjust": "charge", "charges.cancel": "charge",
    "reconciliation.adjust": "adjustment", "reconciliation.refund": "refund", "reconciliation.correct": "correction",
}


def export_name(stored):
    root, separator, target = stored.rpartition(":")
    if separator and target.isdecimal():
        return f"{NAMES.get(root, root)}:{target}"
    return NAMES.get(stored, stored)


@router.get("/operations/{operation}/requests/{key}")
def read_operation(
    operation: Annotated[str, Path(max_length=100, pattern=r"^[a-z][a-z0-9.:_-]*$")],
    key: Annotated[str, Path(min_length=8, max_length=128)], actor: Current, db: Db,
):
    name, suffix, target = operation.partition(":")
    stored = STORAGE_NAMES.get(name, name) + suffix + target
    record = db.get(Idempotency, (actor.user.id, stored, key))
    if record is None or record.response is None:
        missing("Kết quả đã lưu của thao tác")
    resolved = export_name(record.operation)
    name = resolved.partition(":")[0]
    data = record.response if isinstance(record.response, dict) else {}
    if field := NESTED_RESULT_FIELDS.get(name):
        data = data.get(field, {})
    return {
        "operation": resolved, "status": "SUCCEEDED",
        "response_status": record.response_status or (201 if name in CREATED else 200),
        "completed_at": record.completed_at or record.created_at,
        "resource_id": data.get("id"),
    }
