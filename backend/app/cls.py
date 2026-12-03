from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import case, delete, func, select

from app.billing import (
    add_charge,
    bump_finance,
    charge_data,
    check_money_limits,
    financial_summary,
    has_payments,
    open_issue,
)
from app.core import (
    API_PREFIX,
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
from app.encounters import evaluate_encounter, lock_encounter, owned_encounter
from app.identity import CLS_ROLES, Current, need, roles_of
from app.models import (
    Attachment,
    Charge,
    Department,
    Encounter,
    Patient,
    Reconciliation,
    Result,
    Service,
    ServiceItem,
    ServiceOrder,
    User,
    UserRole,
)

router = APIRouter(tags=["Cận lâm sàng"])
ItemStatus = Literal[
    "PENDING", "NEEDS_INFO", "IN_PROGRESS", "RESULT_DRAFT", "AWAITING_APPROVAL", "CONFIRMED", "AMENDING", "COMPLETED", "CANCELLED",
]
ORDER_EDITABLE = ("IN_EXAM", "WAITING_CLS")
RESULT_EDITABLE = ("IN_EXAM", "WAITING_CLS", "CLINICAL_DONE")
TERMINAL = ("CONFIRMED", "CANCELLED")
AWAITING_REVIEW = "AWAITING_REVIEW"


def item_status(status):
    return "AWAITING_APPROVAL" if status == AWAITING_REVIEW else status


def lab_phase(status, has_draft):
    if status == "CONFIRMED":
        return "AMENDING" if has_draft else "COMPLETED"
    return "IN_PROGRESS" if status == "RESULT_DRAFT" else item_status(status)


def lab_phase_column():
    amendment = select(Result.id).where(Result.item_id == ServiceItem.id, Result.status == "DRAFT").exists()
    return case(
        ((ServiceItem.status == "CONFIRMED") & amendment, "AMENDING"),
        (ServiceItem.status == "CONFIRMED", "COMPLETED"),
        (ServiceItem.status == "RESULT_DRAFT", "IN_PROGRESS"),
        (ServiceItem.status == AWAITING_REVIEW, "AWAITING_APPROVAL"),
        else_=ServiceItem.status,
    )


class ServiceLine(Input):
    service_id: int = Field(gt=0)
    note: str = Field(default="", max_length=1000)
    repeat_reason: str | None = Field(default=None, min_length=3, max_length=500)


class OrderInput(Input):
    notes: str = Field(default="", max_length=1000)
    items: list[ServiceLine] = Field(default_factory=list, max_length=30)

    @field_validator("items")
    @classmethod
    def unique_services(cls, items):
        if len({item.service_id for item in items}) != len(items):
            raise ValueError("Mỗi dịch vụ chỉ xuất hiện một lần trong phiếu.")
        return items


class OrderEdit(OrderInput, Version):
    pass


class SubmitOrder(Version):
    expected_encounter_version: int | None = Field(default=None, ge=1)


class Supplement(Version):
    note: str = Field(min_length=3, max_length=1000)


class ReassignLabItem(Reason):
    assigned_to: int = Field(gt=0)


class CancelLabItem(Reason):
    mode: Literal["NORMAL", "UNPERFORMABLE"] = "NORMAL"


@dataclass
class ItemContext:
    item: ServiceItem
    order: ServiceOrder
    service: Service
    encounter: Encounter
    patient: Patient

    @property
    def department_id(self):
        return self.item.department_snapshot_id or self.service.department_id

    @property
    def result_kind(self):
        return self.item.result_kind_snapshot or self.service.result_kind


def item_department():
    return func.coalesce(ServiceItem.department_snapshot_id, Service.department_id)


def item_service_name():
    return func.coalesce(ServiceItem.service_name_snapshot, Service.name)


def item_query():
    return (
        select(ServiceItem, ServiceOrder, Service, Encounter, Patient)
        .join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
        .join(Service, Service.id == ServiceItem.service_id)
        .join(Encounter, Encounter.id == ServiceOrder.encounter_id)
        .join(Patient, Patient.id == Encounter.patient_id)
    )


def item_context(db, item_id, refresh=False):
    row = db.execute(item_query().where(ServiceItem.id == item_id).execution_options(populate_existing=refresh)).one_or_none()
    if row is None:
        missing("Mục cận lâm sàng")
    return ItemContext(*row)


def in_cls_scope(actor, context):
    return (
        bool(actor.roles.intersection(CLS_ROLES)) and context.order.sent_at is not None
        and context.department_id == actor.user.department_id
    )


def cls_context(db, actor, item_id, lock=False, confirmation=False, allow_completed=False):
    need(actor, "CLS_CONFIRM" if confirmation else "CLS")
    context = item_context(db, item_id)
    if not in_cls_scope(actor, context):
        missing("Mục cận lâm sàng")
    if lock:
        lock_encounter(db, context.encounter.id)
        context = item_context(db, item_id, refresh=True)
        if not in_cls_scope(actor, context):
            missing("Mục cận lâm sàng")
        states = (*RESULT_EDITABLE, "COMPLETED") if allow_completed else RESULT_EDITABLE
        require(context.encounter.status in states, "Lượt khám đã kết thúc.")
    return context


def doctor_context(db, actor, item_id):
    need(actor, "DOCTOR")
    context = item_context(db, item_id)
    owned_encounter(db, actor, context.encounter.id, lock=True)
    context = item_context(db, item_id, refresh=True)
    require(context.encounter.status in RESULT_EDITABLE, "Lượt khám đã kết thúc.")
    return context


def read_context(db, actor, item_id):
    context = item_context(db, item_id)
    if in_cls_scope(actor, context):
        return context, "CLS"
    if "DOCTOR" in actor.roles:
        owned_encounter(db, actor, context.encounter.id)
        return context, "DOCTOR"
    if actor.roles.intersection(CLS_ROLES):
        missing("Mục cận lâm sàng")
    raise Problem(403, "ACCESS_DENIED", "Tài khoản không có quyền đọc chỉ định.")


def service_view(row):
    return {
        "id": row.id, "code": row.code, "name": row.name, "department_id": row.department_id, "kind": row.kind,
        "result_kind": row.result_kind, "default_unit": row.default_unit, "current_price": row.current_price, "active": row.active,
    }


def attachment_view(row):
    return {
        "id": row.id, "file_name": row.file_name, "mime_type": row.mime_type, "size_bytes": row.size_bytes,
        "download_url": f"{API_PREFIX}/attachments/{row.id}",
    }


def attachments_for(db, result_ids):
    by_result = {result_id: [] for result_id in result_ids}
    if by_result:
        rows = db.scalars(select(Attachment).where(
            Attachment.result_id.in_(by_result), Attachment.deleted_at.is_(None),
        ).order_by(Attachment.id))
        for row in rows:
            by_result[row.result_id].append(attachment_view(row))
    return by_result


def result_view(row, attachments):
    return {
        "id": row.id, "item_id": row.item_id, "version": row.version, "version_no": row.version_no,
        "status": "REVOKED" if row.status == "WITHDRAWN" else row.status, "text_value": row.text_value,
        "interpretation": row.interpretation,
        "numeric_value": format(row.numeric_value, "f") if row.numeric_value is not None else None, "unit": row.unit,
        "author_id": row.author_id, "confirmed_by": row.confirmed_by, "confirmed_at": row.confirmed_at,
        "revision_reason": row.revision_reason, "withdrawal_reason": row.withdrawal_reason, "return_reason": row.return_reason,
        "discard_reason": row.discard_reason,
        "supersedes_id": row.supersedes_id, "created_at": row.created_at, "updated_at": row.updated_at,
        "attachments": attachments,
    }


def available_assignees(db, contexts):
    ids = {context.item.assigned_to for context in contexts if context.item.assigned_to is not None}
    if not ids:
        return {}
    query = (
        select(User.id, User.department_id)
        .join(UserRole, UserRole.user_id == User.id)
        .where(User.id.in_(ids), User.active, UserRole.role_code == "CLS")
    )
    return dict(db.execute(query).all())


def item_views(db, contexts, mode, *, canonical=False):
    item_ids = [context.item.id for context in contexts]
    if not item_ids:
        return []
    versions = db.scalars(select(Result).where(Result.item_id.in_(item_ids), Result.status.in_(("CONFIRMED", "DRAFT")))).all()
    effective = {row.item_id: row for row in versions if row.status == "CONFIRMED"}
    drafting = {row.item_id for row in versions if row.status == "DRAFT"}
    attachments = attachments_for(db, [row.id for row in effective.values()])
    assignees = available_assignees(db, contexts) if mode == "CLS" else {}
    output = []
    for context in contexts:
        item, order, service, encounter, patient = (
            context.item, context.order, context.service, context.encounter, context.patient,
        )
        person = {"code": patient.code, "full_name": patient.full_name}
        if mode == "DOCTOR":
            person["id"] = patient.id
        result = effective.get(item.id)
        service_data = {**service_view(service), "name": item.service_name_snapshot or service.name,
                        "result_kind": context.result_kind, "department_id": context.department_id, "default_unit": item.unit_snapshot}
        output.append({
            "id": item.id, "version": item.version, "order_id": order.id, "order_code": order.code,
            "order_notes": order.notes, "sent_at": order.sent_at, "encounter_id": encounter.id,
            "encounter_code": encounter.code, "patient": person, "service": service_data,
            "status": lab_phase(item.status, item.id in drafting) if canonical else item_status(item.status),
            "note": item.note, "supplement_reason": item.supplement_reason,
            "repeat_reason": item.repeat_reason,
            "assigned_to": item.assigned_to, "accepted_at": item.accepted_at,
            "first_confirmed_at": item.first_confirmed_at, "has_result_draft": item.id in drafting,
            "effective_result": result_view(result, attachments[result.id]) if result else None,
            "result_withdrawn": result is None and item.first_confirmed_at is not None,
        })
        if mode == "CLS":
            output[-1]["assignee_available"] = (
                assignees.get(item.assigned_to) == context.department_id if item.accepted_at is not None else None
            )
    return output


def item_view(db, context, mode, *, canonical=False):
    return item_views(db, [context], mode, canonical=canonical)[0]


def order_status(order, items):
    if order.cancelled_at is not None:
        return "CANCELLED"
    if order.sent_at is None:
        return "DRAFT"
    states = {item["status"] for item in items}
    if states == {"CANCELLED"}:
        return "CANCELLED"
    if states and states.issubset(TERMINAL):
        return "COMPLETED"
    return "ACTIVE"


def order_views(db, orders, mode, department_id=None):
    by_order = {order.id: [] for order in orders}
    if not by_order:
        return []
    query = item_query().where(ServiceOrder.id.in_(by_order)).order_by(ServiceItem.id)
    if department_id is not None:
        query = query.where(item_department() == department_id)
    contexts = [ItemContext(*row) for row in db.execute(query)]
    for item in item_views(db, contexts, mode):
        by_order[item["order_id"]].append(item)
    return [{
        "id": row.id, "code": row.code, "status": order_status(row, by_order[row.id]),
        "encounter_id": row.encounter_id, "ordered_by": row.ordered_by, "version": row.version,
        "notes": row.notes, "sent_at": row.sent_at, "cancelled_at": row.cancelled_at,
        "created_at": row.created_at, "updated_at": row.updated_at, "items": by_order[row.id],
    } for row in orders]


def order_view(db, order, mode="DOCTOR", department_id=None):
    return order_views(db, [order], mode, department_id)[0]


def cls_blockers(db, encounter_id, include_drafts=False):
    blockers = []
    effective_result = select(Result.id).where(
        Result.item_id == ServiceItem.id, Result.status == "CONFIRMED",
    ).exists()
    pending = db.scalar(
        select(func.count(ServiceItem.id)).join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
        .where(
            ServiceOrder.encounter_id == encounter_id, ServiceOrder.sent_at.is_not(None),
            ~ServiceItem.status.in_(TERMINAL) | ((ServiceItem.status == "CONFIRMED") & (~effective_result | pending_amendment())),
        )
    )
    if pending:
        blockers.append(f"Còn {pending} mục cận lâm sàng đang chờ xử lý hoặc thiếu kết quả hiệu lực.")
    if include_drafts:
        order_draft = db.scalar(select(ServiceOrder.id).where(
            ServiceOrder.encounter_id == encounter_id, ServiceOrder.sent_at.is_(None),
            ServiceOrder.cancelled_at.is_(None),
        ).limit(1))
        draft_result = db.scalar(select(Result.id).join(ServiceItem, ServiceItem.id == Result.item_id)
            .join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id)
            .where(ServiceOrder.encounter_id == encounter_id, Result.status == "DRAFT").limit(1))
        if order_draft:
            blockers.append("Còn phiếu chỉ định nháp.")
        if draft_result:
            blockers.append("Còn kết quả cận lâm sàng nháp.")
    return blockers


def pending_amendment():
    return select(Result.id).where(
        Result.item_id == ServiceItem.id, Result.status == "DRAFT", Result.supersedes_id.is_not(None),
    ).exists()


def validate_services(db, ids):
    services = db.scalars(
        select(Service).join(Department, Service.department_id == Department.id)
        .where(Service.id.in_(ids), Service.active.is_(True), Department.active.is_(True))
        .order_by(Service.id)
        .with_for_update(read=True, of=Service)
        .execution_options(populate_existing=True)
    ).all()
    if len(set(ids)) != len(services):
        raise Problem(422, "SERVICE_INACTIVE", "Có dịch vụ không tồn tại hoặc đã ngừng sử dụng.", {
            "items": "Chọn dịch vụ thuộc khoa đang hoạt động.",
        })
    return {service.id: service for service in services}


def add_items(db, order_id, items):
    if items:
        services = validate_services(db, [item.service_id for item in items])
        for line in items:
            item = ServiceItem(order_id=order_id, status="DRAFT", **line.model_dump())
            set_service_snapshot(item, services[line.service_id])
            db.add(item)


def set_service_snapshot(item, service):
    item.department_snapshot_id = service.department_id
    item.service_name_snapshot = service.name
    item.result_kind_snapshot = service.result_kind
    item.unit_snapshot = service.default_unit or None


def verify_repeated_services(db, order, items, services):
    if len(items) != len(services):
        raise Problem(422, "DUPLICATE_SERVICE", "Mỗi dịch vụ chỉ xuất hiện một lần trong phiếu.")
    repeated = set(db.scalars(select(ServiceItem.service_id).join(ServiceOrder).where(
        ServiceOrder.encounter_id == order.encounter_id, ServiceOrder.id != order.id, ServiceOrder.sent_at.is_not(None),
        ServiceItem.service_id.in_(services), ~ServiceItem.status.in_(TERMINAL) | pending_amendment(),
    )))
    missing_reasons = [services[item.service_id].name for item in items if item.service_id in repeated and not item.repeat_reason]
    if missing_reasons:
        raise Problem(409, "REPEAT_REASON_REQUIRED", "Ghi lý do chỉ định lặp cho các dịch vụ đang xử lý.", details=missing_reasons)


def order_access(db, actor, order_id, lock=False):
    encounter_id = db.scalar(select(ServiceOrder.encounter_id).where(ServiceOrder.id == order_id))
    if encounter_id is None:
        missing("Phiếu chỉ định")
    encounter = owned_encounter(db, actor, encounter_id, lock=lock)
    order = db.get(ServiceOrder, order_id, populate_existing=lock)
    return order, encounter


def require_draft(order):
    require(order.sent_at is None and order.cancelled_at is None, "Chỉ được sửa phiếu chỉ định nháp.")


def item_audit(db, request, actor, context, action, *, before=None, reason=None, extra=None):
    after = {"status": item_status(context.item.status), "version": context.item.version, "assigned_to": context.item.assigned_to}
    if extra:
        after.update(extra)
    audit(
        db, request, actor.user.id, action, "service_item", context.item.id, encounter_id=context.encounter.id,
        before=before, after=after, reason=reason,
    )


@router.get("/services")
def list_services(db: Db, actor: Current, paging: Paging, q: Annotated[str, Query(max_length=120)] = ""):
    need(actor, "DOCTOR")
    query = select(Service).join(Department, Service.department_id == Department.id).where(
        Service.active.is_(True), Department.active.is_(True),
    )
    if (q := q.strip()):
        query = query.where(Service.name.icontains(q, autoescape=True) | Service.code.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(paging.apply(query.order_by(Service.name, Service.id)))
    return paging.pack([service_view(row) for row in rows], total)


@router.get("/encounters/{encounter_id}/service-orders")
def list_service_orders(encounter_id: int, db: Db, actor: Current, paging: Paging):
    owned_encounter(db, actor, encounter_id)
    condition = ServiceOrder.encounter_id == encounter_id
    total = db.scalar(select(func.count(ServiceOrder.id)).where(condition))
    orders = db.scalars(paging.apply(select(ServiceOrder).where(condition).order_by(ServiceOrder.id.desc()))).all()
    return paging.pack(order_views(db, orders, "DOCTOR"), total)


@router.post("/encounters/{encounter_id}/service-orders", status_code=201)
def create_service_order(
    encounter_id: int, body: OrderInput, key: IdempotencyKey, request: Request, db: Db, actor: Current,
):
    encounter = owned_encounter(db, actor, encounter_id, lock=True)

    def command():
        require(encounter.status in ORDER_EDITABLE, "Chỉ lập phiếu mới khi lượt đang khám.")
        order = ServiceOrder(
            encounter_id=encounter.id, ordered_by=actor.user.id, code=code("CLS"), notes=body.notes,
        )
        db.add(order)
        db.flush()
        add_items(db, order.id, body.items)
        audit(
            db, request, actor.user.id, "SERVICE_ORDER_CREATED", "service_order", order.id,
            encounter_id=encounter.id, after={"status": "DRAFT", "item_count": len(body.items)},
        )
        return order_view(db, order)

    payload = body if any(line.repeat_reason for line in body.items) else body.model_dump(
        exclude={"items": {"__all__": {"repeat_reason"}}},
    )
    return once(db, request, actor.user.id, f"service-order:create:{encounter.id}", key, payload, command)


@router.get("/service-orders/{order_id}")
def read_service_order(order_id: int, db: Db, actor: Current):
    if actor.roles.intersection(CLS_ROLES) and actor.user.department_id is not None:
        order = db.scalar(
            select(ServiceOrder).join(ServiceItem, ServiceItem.order_id == ServiceOrder.id)
            .join(Service, Service.id == ServiceItem.service_id)
            .where(
                ServiceOrder.id == order_id, ServiceOrder.sent_at.is_not(None),
                item_department() == actor.user.department_id,
            ).limit(1)
        )
        if order is not None:
            output = order_view(db, order, "CLS", actor.user.department_id)
            output["status"] = order_status(order, [{"status": state} for state in db.scalars(
                select(ServiceItem.status).where(ServiceItem.order_id == order_id),
            )])
            return output
        if "DOCTOR" not in actor.roles:
            missing("Phiếu chỉ định")
    order, _ = order_access(db, actor, order_id)
    return order_view(db, order)


@router.patch("/service-orders/{order_id}")
def edit_service_order(order_id: int, body: OrderEdit, request: Request, db: Db, actor: Current):
    order, encounter = order_access(db, actor, order_id, lock=True)
    require(encounter.status in ORDER_EDITABLE, "Lượt khám không còn nhận chỉnh sửa chỉ định.")
    checked_version(order, body.expected_version)
    require_draft(order)
    old_ids = db.scalars(select(ServiceItem.service_id).where(ServiceItem.order_id == order.id)).all()
    db.execute(delete(ServiceItem).where(ServiceItem.order_id == order.id))
    add_items(db, order.id, body.items)
    order.notes = body.notes
    bump(order)
    audit(
        db, request, actor.user.id, "SERVICE_ORDER_EDITED", "service_order", order.id, encounter_id=encounter.id,
        before={"service_ids": list(old_ids)}, after={"service_ids": [item.service_id for item in body.items]},
    )
    db.commit()
    return order_view(db, order)


@router.post("/service-orders/{order_id}/submit")
def submit_service_order(order_id: int, body: SubmitOrder, key: IdempotencyKey, request: Request, db: Db, actor: Current):
    order, encounter = order_access(db, actor, order_id, lock=True)

    def command():
        require(encounter.status in ORDER_EDITABLE, "Lượt khám không còn nhận chỉ định.")
        if body.expected_encounter_version is not None:
            checked_version(encounter, body.expected_encounter_version)
        checked_version(order, body.expected_version)
        require_draft(order)
        items = db.scalars(select(ServiceItem).where(ServiceItem.order_id == order.id).order_by(ServiceItem.id)).all()
        if not items:
            raise Problem(422, "SERVICE_ORDER_EMPTY", "Thêm ít nhất một dịch vụ trước khi gửi.", {
                "items": "Phiếu cần ít nhất một mục dịch vụ.",
            })
        services = validate_services(db, [item.service_id for item in items])
        verify_repeated_services(db, order, items, services)
        order.sent_at = now()
        order.report_date = local_day(order.sent_at)
        for item in items:
            item.status = "PENDING"
            bump(item)
            service = services[item.service_id]
            set_service_snapshot(item, service)
            add_charge(db, request, actor, encounter, "CLS", service.name, service.current_price, service_item_id=item.id)
        check_money_limits(financial_summary(db, encounter))
        bump(order)
        if encounter.status == "WAITING_CLS":
            bump(encounter)
        evaluate_encounter(db, request, actor, encounter)
        mark_day(db, order.report_date)
        audit(
            db, request, actor.user.id, "SERVICE_ORDER_SUBMITTED", "service_order", order.id,
            encounter_id=encounter.id, before={"status": "DRAFT"}, after={"status": "ACTIVE", "item_count": len(items)},
        )
        return order_view(db, order)

    payload = body.model_dump(exclude_none=True)
    return once(db, request, actor.user.id, f"service-order:submit:{order.id}", key, payload, command)


@router.post("/service-orders/{order_id}/cancel")
def cancel_service_order(order_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    order, encounter = order_access(db, actor, order_id, lock=True)

    def command():
        require(encounter.status in ORDER_EDITABLE, "Lượt khám không còn nhận chỉnh sửa chỉ định.")
        checked_version(order, body.expected_version)
        require(order.cancelled_at is None, "Phiếu chỉ định đã hủy.")
        rows = [ItemContext(*row) for row in db.execute(item_query().where(ServiceOrder.id == order.id))]
        active = [context for context in rows if context.item.status != "CANCELLED"]
        require(all(context.item.status in ("DRAFT", "PENDING", "NEEDS_INFO") and context.item.accepted_at is None
                    for context in active), "Có mục đã nhận hoặc có kết quả. Chỉ hủy từng mục còn phù hợp.", "ORDER_ITEMS_IN_PROGRESS")
        before = "ACTIVE" if order.sent_at is not None else "DRAFT"
        for context in active:
            finalize_service_cancellation(db, request, actor, context, body.reason)
        order.cancelled_at = now()
        bump(order)
        audit(db, request, actor.user.id, "SERVICE_ORDER_CANCELLED", "service_order", order.id, encounter_id=encounter.id,
              before={"status": before}, after={"status": "CANCELLED"}, reason=body.reason)
        evaluate_encounter(db, request, actor, encounter)
        return order_view(db, order)

    return once(db, request, actor.user.id, f"service-order:cancel:{order.id}", key, body, command)


@router.get("/service-order-items")
@router.get("/lab/items")
def service_worklist(
    request: Request, db: Db, actor: Current, paging: Paging, status: ItemStatus | None = None,
    q: Annotated[str, Query(max_length=120)] = "", on_date: date | None = None,
    assigned_to: Annotated[int | None, Query(gt=0)] = None,
    department_id: Annotated[int | None, Query(gt=0)] = None,
):
    need(actor, *CLS_ROLES)
    query = item_query().where(ServiceOrder.sent_at.is_not(None), item_department() == actor.user.department_id)
    if department_id is not None:
        query = query.where(item_department() == department_id)
    if assigned_to is not None:
        query = query.where(ServiceItem.assigned_to == assigned_to)
    if on_date:
        query = query.where(ServiceOrder.report_date == on_date)
    if (q := q.strip()):
        query = query.where(
            Encounter.code.icontains(q, autoescape=True) | Patient.full_name.icontains(q, autoescape=True)
            | Patient.code.icontains(q, autoescape=True) | item_service_name().icontains(q, autoescape=True)
            | ServiceOrder.code.icontains(q, autoescape=True)
        )
    canonical = request.url.path == f"{API_PREFIX}/lab/items"
    state = lab_phase_column() if canonical else ServiceItem.status
    grouped = query.with_only_columns(state, func.count()).group_by(state)
    counts = {item_status(state): count for state, count in db.execute(grouped).tuples()}
    if status:
        filter_state = AWAITING_REVIEW if not canonical and status == "AWAITING_APPROVAL" else status
        query = query.where(state == filter_state)
    total = counts.get(status, 0) if status else sum(counts.values())
    contexts = [ItemContext(*row) for row in db.execute(paging.apply(
        query.order_by(ServiceOrder.sent_at.desc(), ServiceItem.id),
    ))]
    return {**paging.pack(item_views(db, contexts, "CLS", canonical=canonical), total), "counts": counts}


@router.get("/service-order-items/{item_id}")
@router.get("/lab/items/{item_id}")
def read_service_item(item_id: int, request: Request, db: Db, actor: Current):
    context, mode = read_context(db, actor, item_id)
    return item_view(db, context, mode, canonical=request.url.path.startswith(f"{API_PREFIX}/lab/"))


@router.post("/service-order-items/{item_id}/accept")
@router.post("/lab/items/{item_id}/accept")
def accept_service_item(item_id: int, body: Version, key: IdempotencyKey, request: Request, db: Db, actor: Current):
    context = cls_context(db, actor, item_id, lock=True)

    def command():
        item = context.item
        checked_version(item, body.expected_version)
        require(item.status == "PENDING", "Chỉ tiếp nhận mục đang chờ xử lý.")
        service = db.scalar(
            select(Service).where(Service.id == context.service.id).with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if context.department_id != actor.user.department_id:
            missing("Mục cận lâm sàng")
        item.status = "IN_PROGRESS"
        item.assigned_to = actor.user.id
        item.accepted_at = now()
        bump(item)
        charge_id = db.scalar(select(Charge.id).where(Charge.service_item_id == item.id))
        if charge_id is None:
            # Older orders charged at acceptance and have no submission-time price snapshot.
            charge_id = add_charge(
                db, request, actor, context.encounter, "CLS", service.name, service.current_price, service_item_id=item.id,
            ).id
            check_money_limits(financial_summary(db, context.encounter))
            bump(context.encounter)
        mark_day(db, context.order.report_date)
        item_audit(
            db, request, actor, context, "SERVICE_ITEM_ACCEPTED", before={"status": "PENDING"},
            extra={"charge_id": charge_id},
        )
        return {**item_view(db, context, "CLS"), "charge_id": charge_id}

    return once(db, request, actor.user.id, f"service-item:accept:{item_id}", key, body, command)


def has_assigned_work(db, item):
    return item.accepted_at is not None and (item.status in ("IN_PROGRESS", "RESULT_DRAFT", AWAITING_REVIEW)
        or (item.status == "CONFIRMED" and db.scalar(select(pending_amendment()).where(ServiceItem.id == item.id))))


@router.get("/lab/items/{item_id}/assignees")
def available_technicians(item_id: int, db: Db, actor: Current):
    context = cls_context(db, actor, item_id, confirmation=True)
    rows = db.execute(select(User.id, User.display_name).join(UserRole, UserRole.user_id == User.id).where(
        User.active, User.department_id == context.department_id, UserRole.role_code == "CLS",
    ).order_by(User.display_name, User.id))
    return {"items": [{"id": user_id, "display_name": name} for user_id, name in rows]}


@router.post("/lab/items/{item_id}/reassign")
def reassign_service_item(item_id: int, body: ReassignLabItem, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context = cls_context(db, actor, item_id, lock=True, confirmation=True, allow_completed=True)
    item = context.item

    def command():
        checked_version(item, body.expected_version)
        require(has_assigned_work(db, item), "Chỉ phân lại mục đã nhận và còn công việc chuyên môn.")
        require(item.assigned_to != body.assigned_to, "Chọn kỹ thuật viên khác để nhận mục.")
        assignee = db.get(User, body.assigned_to, with_for_update={"read": True}, populate_existing=True)
        if not assignee or not assignee.active or assignee.department_id != context.department_id or "CLS" not in roles_of(db, assignee.id):
            raise Problem(422, "ASSIGNEE_UNAVAILABLE", "Chọn kỹ thuật viên đang hoạt động trong cùng khoa.")
        prior = item.assigned_to
        item.assigned_to = assignee.id
        bump(item)
        bump(context.encounter)
        item_audit(db, request, actor, context, "SERVICE_ITEM_REASSIGNED",
                   before={"status": item_status(item.status), "assigned_to": prior}, reason=body.reason)
        return item_view(db, context, "CLS", canonical=True)

    return once(db, request, actor.user.id, f"service-item:reassign:{item_id}", key, body, command)


@router.post("/service-order-items/{item_id}/takeover")
def take_over_service_item(item_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    need(actor, "CLS")
    context = cls_context(db, actor, item_id, lock=True, confirmation=True)
    item = context.item

    def command():
        checked_version(item, body.expected_version)
        has_revision = item.status == "CONFIRMED" and db.scalar(
            select(Result.id).where(Result.item_id == item.id, Result.status == "DRAFT").limit(1)
        ) is not None
        require(
            item.accepted_at is not None and (item.status in ("IN_PROGRESS", "RESULT_DRAFT") or has_revision),
            "Chỉ tiếp quản mục đã nhận và còn công việc chuyên môn.",
        )
        previous = item.assigned_to
        if previous is not None:
            # Serialize with account edits and changes to role assignments.
            assignee = db.get(User, previous, with_for_update={"read": True}, populate_existing=True)
            still_eligible = (
                assignee.active and assignee.department_id == context.department_id
                and "CLS" in roles_of(db, previous)
            )
            require(not still_eligible, "Người phụ trách hiện vẫn có quyền xử lý mục này.", "ASSIGNEE_AVAILABLE")
        item.assigned_to = actor.user.id
        bump(item)
        item_audit(
            db, request, actor, context, "SERVICE_ITEM_TAKEN_OVER",
            before={"status": item.status, "assigned_to": previous}, reason=body.reason,
        )
        return item_view(db, context, "CLS")

    return once(db, request, actor.user.id, f"service-item:takeover:{item_id}", key, body, command)


@router.post("/service-order-items/{item_id}/request-info")
@router.post("/lab/items/{item_id}/request-info")
def request_supplement(item_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context = cls_context(db, actor, item_id, lock=True)
    item = context.item

    def command():
        checked_version(item, body.expected_version)
        require(item.status == "PENDING", "Chỉ yêu cầu bổ sung trước khi tiếp nhận mục.")
        item.status = "NEEDS_INFO"
        item.supplement_reason = body.reason
        bump(item)
        item_audit(db, request, actor, context, "SERVICE_ITEM_INFO_REQUIRED", before={"status": "PENDING"}, reason=body.reason)
        return item_view(db, context, "CLS")

    return once(db, request, actor.user.id, f"service-item:request-info:{item_id}", key, body, command)


@router.post("/service-order-items/{item_id}/supplement")
@router.post("/lab/items/{item_id}/supply-info")
def supplement_service_item(item_id: int, body: Supplement, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context = doctor_context(db, actor, item_id)
    item = context.item

    def command():
        checked_version(item, body.expected_version)
        require(item.status == "NEEDS_INFO", "Mục chỉ định không có yêu cầu bổ sung.")
        reason = item.supplement_reason
        item.note = body.note
        item.status = "PENDING"
        item.supplement_reason = None
        bump(item)
        item_audit(
            db, request, actor, context, "SERVICE_ITEM_SUPPLEMENTED",
            before={"status": "NEEDS_INFO", "supplement_reason": reason},
        )
        evaluate_encounter(db, request, actor, context.encounter)
        return item_view(db, context, "DOCTOR")

    return once(db, request, actor.user.id, f"service-item:supply-info:{item_id}", key, body, command)


@router.post("/service-order-items/{item_id}/cancel")
def cancel_service_item(item_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    need(actor, "DOCTOR")

    def command():
        context = doctor_context(db, actor, item_id)
        item = context.item
        checked_version(item, body.expected_version)
        previous = item.status
        require(previous != "CANCELLED", "Mục chỉ định đã hủy.")
        if item.accepted_at is not None:
            existing = db.scalar(select(Reconciliation.id).where(
                Reconciliation.service_item_id == item.id, Reconciliation.status == "OPEN",
            ).limit(1))
            require(existing is None, "Mục đã có vấn đề đối chiếu đang mở.", "RECONCILIATION_EXISTS")
            charge_id = db.scalar(select(Charge.id).where(Charge.service_item_id == item.id))
            issue = open_issue(
                db, request, actor, context.encounter, body.reason, kind="SERVICE_CANCEL", charge_id=charge_id,
                service_item_id=item.id,
            )
            bump(item)
            bump(context.encounter)
            item_audit(db, request, actor, context, "SERVICE_ITEM_CANCEL_REVIEW", before={"status": previous}, reason=body.reason)
            return {
                **item_view(db, context, "DOCTOR"),
                "reconciliation_required": True,
                "reconciliation_issue_id": issue.id,
            }

        require(previous in ("DRAFT", "PENDING", "NEEDS_INFO"), "Trạng thái hiện tại không cho phép hủy mục.")
        issue_id = finalize_service_cancellation(db, request, actor, context, body.reason)
        output = item_view(db, context, "DOCTOR")
        if issue_id is not None:
            output.update(reconciliation_required=True, reconciliation_issue_id=issue_id)
        if previous == "DRAFT":
            bump(context.order)
            db.delete(item)
        evaluate_encounter(db, request, actor, context.encounter)
        return output

    def authorize_replay(result):
        owned_encounter(db, actor, result["encounter_id"], lock=True)

    return once(db, request, actor.user.id, f"service-item:cancel-legacy:{item_id}", key, body, command,
                authorize_replay=authorize_replay)


def finalize_service_cancellation(db, request, actor, context, reason):
    item = context.item
    previous = item.status
    item.status = "CANCELLED"
    bump(item)
    item_audit(db, request, actor, context, "SERVICE_ITEM_CANCELLED", before={"status": previous}, reason=reason)
    if previous == "DRAFT":
        return None
    bump(context.encounter)
    mark_day(db, context.order.report_date)
    charge = db.scalar(select(Charge).where(Charge.service_item_id == item.id))
    if charge is None or charge.status != "ACTIVE":
        return None
    if has_payments(db, context.encounter.id):
        issue_id = db.scalar(select(Reconciliation.id).where(
            Reconciliation.service_item_id == item.id, Reconciliation.status == "OPEN", Reconciliation.kind == "SERVICE_CANCEL",
        ).order_by(Reconciliation.id).limit(1))
        if issue_id is not None:
            return issue_id
        return open_issue(db, request, actor, context.encounter, reason, kind="SERVICE_CANCEL",
                          charge_id=charge.id, service_item_id=item.id).id
    before = charge_data(charge)
    charge.status, charge.reason = "CANCELLED", reason
    bump(charge)
    bump_finance(context.encounter)
    audit(db, request, actor.user.id, "CANCEL_CHARGE", "charge", charge.id, encounter_id=context.encounter.id,
          before=before, after=charge_data(charge), reason=reason)
    return None


@router.post("/lab/items/{item_id}/cancel")
def cancel_lab_item(item_id: int, body: CancelLabItem, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    special = body.mode == "UNPERFORMABLE"
    context = cls_context(db, actor, item_id, lock=True, confirmation=True) if special else doctor_context(db, actor, item_id)
    item = context.item

    def command():
        checked_version(item, body.expected_version)
        if special:
            require(has_assigned_work(db, item), "Chỉ kết thúc mục đã nhận và đang xử lý.")
            results = db.scalars(select(Result).where(Result.item_id == item.id, Result.status.in_(("DRAFT", "CONFIRMED")))).all()
            require(not any(row.status == "CONFIRMED" for row in results), "Cần thu hồi kết quả hiệu lực trước khi kết thúc mục.")
            for draft in results:
                draft.status, draft.discard_reason = "DISCARDED", body.reason
                bump(draft)
                audit(db, request, actor.user.id, "RESULT_DRAFT_DISCARDED", "result", draft.id, encounter_id=context.encounter.id,
                      before={"status": "DRAFT"}, after={"status": "DISCARDED"}, reason=body.reason)
        else:
            require(item.accepted_at is None and item.status in ("PENDING", "NEEDS_INFO"), "Chỉ hủy thường trước khi CLS nhận mục.")
        issue_id = finalize_service_cancellation(db, request, actor, context, body.reason)
        evaluate_encounter(db, request, actor, context.encounter)
        return {**item_view(db, context, "CLS" if special else "DOCTOR"),
                "reconciliation_required": issue_id is not None, "reconciliation_issue_id": issue_id}

    return once(db, request, actor.user.id, f"service-item:cancel:{item_id}", key, body, command)


@router.get("/encounters/{encounter_id}/results")
def encounter_results(encounter_id: int, db: Db, actor: Current, paging: Paging):
    owned_encounter(db, actor, encounter_id)
    filters = (ServiceOrder.encounter_id == encounter_id, ServiceOrder.sent_at.is_not(None))
    total = db.scalar(select(func.count(ServiceItem.id)).join(ServiceOrder, ServiceOrder.id == ServiceItem.order_id).where(*filters))
    contexts = [ItemContext(*row) for row in db.execute(paging.apply(
        item_query().where(*filters).order_by(ServiceOrder.sent_at, ServiceItem.id),
    ))]
    return paging.pack(item_views(db, contexts, "DOCTOR"), total)
