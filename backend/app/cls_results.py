import hashlib
import os
import re
from contextlib import contextmanager
from decimal import Decimal
from tempfile import NamedTemporaryFile
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import AliasChoices, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.cls import (
    AWAITING_REVIEW,
    attachment_view,
    attachments_for,
    cls_context,
    item_audit,
    item_view,
    read_context,
    result_view,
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
    mark_day,
    missing,
    now,
    once,
    require,
    settings,
)
from app.encounters import evaluate_encounter
from app.identity import Current, need
from app.models import Attachment, Result

router = APIRouter(tags=["Kết quả cận lâm sàng"])
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
MAX_ATTACHMENTS = 5


class DraftInput(Input):
    expected_version: int | None = Field(default=None, ge=1)
    text_value: str = Field(default="", max_length=20000)
    interpretation: str = Field(default="", max_length=20000)
    numeric_value: Decimal | None = Field(default=None, max_digits=18, decimal_places=6)
    unit: str | None = Field(default=None, max_length=40)

    @field_validator("numeric_value", mode="before")
    @classmethod
    def decimal_string(cls, value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,6})?", value)):
            raise ValueError("Nhập số đo dưới dạng chuỗi thập phân.")
        return value


class ResultInput(DraftInput):
    expected_version: int = Field(ge=1)


class ApprovalCommand(Version):
    expected_item_version: int = Field(ge=1)


class ItemSubmission(ApprovalCommand):
    result_id: int = Field(gt=0)


class ReturnResult(ApprovalCommand):
    reason: str = Field(min_length=3, max_length=500)


class RemoveAttachment(Reason):
    expected_version: int = Field(ge=1, validation_alias=AliasChoices("expected_result_version", "expected_version"))


def versions_for(db, item_id):
    return db.scalars(
        select(Result).where(Result.item_id == item_id).order_by(Result.version_no.desc()),
    ).all()


def single_result(db, result):
    return result_view(result, attachments_for(db, [result.id])[result.id])


def assign_required(actor, item):
    need(actor, "CLS")
    if item.assigned_to != actor.user.id:
        raise Problem(403, "NOT_ASSIGNED", "Chỉ kỹ thuật viên được giao mới được ghi kết quả.")


def item_for_result(db, result_id):
    item_id = db.scalar(select(Result.item_id).where(Result.id == result_id))
    if item_id is None:
        missing("Kết quả cận lâm sàng")
    return item_id


def read_result(db, actor, result_id):
    context, mode = read_context(db, actor, item_for_result(db, result_id))
    result = db.get(Result, result_id, populate_existing=True)
    if mode == "DOCTOR" and result.confirmed_at is None:
        missing("Kết quả cận lâm sàng")
    if mode == "CLS" and result.status == "DRAFT":
        if context.item.assigned_to != actor.user.id and "CLS_CONFIRM" not in actor.roles:
            missing("Kết quả cận lâm sàng")
    return result


def change_result(db, actor, result_id, expected_version=None, confirmation=False, allow_completed=False):
    context = cls_context(
        db, actor, item_for_result(db, result_id), lock=True, confirmation=confirmation, allow_completed=allow_completed,
    )
    result = db.get(Result, result_id, populate_existing=True)
    if not confirmation:
        assign_required(actor, context.item)
    if expected_version is not None:
        checked_version(result, expected_version)
    return context, result


def draft_editable(item, result):
    require(result.status == "DRAFT", "Chỉ được sửa bản nháp kết quả.")
    require(item.status != AWAITING_REVIEW, "Kết quả đang chờ duyệt. Người duyệt cần trả lại trước khi sửa.")


def fill_result(result, body, context):
    if context.result_kind in ("TEXT", "FILE") and body.numeric_value is not None:
        raise Problem(422, "RESULT_FORMAT", "Dịch vụ này nhận kết quả văn bản hoặc tệp.", {
            "numeric_value": "Bỏ số đo cho dịch vụ này.",
        })
    expected_unit = context.item.unit_snapshot
    if expected_unit and body.unit and body.unit != expected_unit:
        raise Problem(422, "RESULT_UNIT_MISMATCH", "Đơn vị đo khác cấu hình ghi tại lúc chỉ định.", {
            "unit": f"Đơn vị đã lưu là {expected_unit}.",
        })
    result.text_value = body.text_value
    if "interpretation" in body.model_fields_set:
        result.interpretation = body.interpretation
    result.numeric_value = body.numeric_value
    result.unit = (expected_unit or body.unit) if body.numeric_value is not None else body.unit or None


def ready_for_review(db, result, result_kind):
    has_attachment = db.scalar(select(Attachment.id).where(
        Attachment.result_id == result.id, Attachment.deleted_at.is_(None),
    ).limit(1)) is not None
    if result_kind == "NUMERIC" and result.numeric_value is None:
        raise Problem(422, "RESULT_INCOMPLETE", "Dịch vụ này cần kết quả định lượng.", {
            "numeric_value": "Nhập số đo trước khi gửi duyệt.",
        })
    if result_kind == "TEXT" and not result.text_value:
        raise Problem(422, "RESULT_INCOMPLETE", "Dịch vụ này cần kết quả văn bản.", {
            "text_value": "Nhập kết quả trước khi gửi duyệt.",
        })
    if result_kind == "FILE" and not has_attachment:
        raise Problem(422, "RESULT_INCOMPLETE", "Dịch vụ này cần ít nhất một tệp kết quả.")
    if (result.numeric_value is None) != (result.unit is None):
        raise Problem(422, "RESULT_UNIT", "Số đo và đơn vị phải được ghi cùng nhau.", {
            "unit": "Nhập đơn vị cùng số đo.",
        })
    if not result.text_value and result.numeric_value is None and not has_attachment:
        raise Problem(422, "RESULT_EMPTY", "Nhập kết quả hoặc thêm tệp trước khi xác nhận.", {
            "text_value": "Bản nháp chưa có dữ liệu kết quả.",
        })


def result_audit(db, request, actor, context, result, action, before=None, reason=None):
    audit(
        db, request, actor.user.id, action, "result", result.id, encounter_id=context.encounter.id,
        before=before,
        after={
            "item_id": context.item.id, "status": result.status, "version": result.version,
            "version_no": result.version_no, "has_numeric": result.numeric_value is not None,
            "has_text": bool(result.text_value), "supersedes_id": result.supersedes_id,
        },
        reason=reason,
    )


@router.get("/service-order-items/{item_id}/results")
@router.get("/lab/items/{item_id}/results")
def read_item_results(item_id: int, request: Request, db: Db, actor: Current, paging: Paging):
    context, mode = read_context(db, actor, item_id)
    visible = select(Result).where(Result.item_id == item_id)
    if mode == "DOCTOR":
        visible = visible.where(Result.confirmed_at.is_not(None))
    elif context.item.assigned_to != actor.user.id and "CLS_CONFIRM" not in actor.roles:
        visible = visible.where(Result.status != "DRAFT")
    ordered = visible.order_by(Result.version_no.desc())
    canonical = request.url.path.startswith(f"{API_PREFIX}/lab/")
    if canonical or "page" in request.query_params or "page_size" in request.query_params:
        rows = db.scalars(paging.apply(ordered)).all()
        page_info = {
            "total": db.scalar(visible.with_only_columns(func.count(Result.id))),
            "page": paging.page, "page_size": paging.page_size,
        }
    else:
        rows = db.scalars(ordered).all()
        page_info = {}
    draft = db.scalar(visible.where(Result.status == "DRAFT"))
    latest_confirmed_id = db.scalar(ordered.where(Result.confirmed_at.is_not(None)).with_only_columns(Result.id).limit(1))
    attachments = attachments_for(db, {row.id for row in rows} | ({draft.id} if draft else set()))
    item = item_view(db, context, mode, canonical=canonical)
    return {
        **page_info,
        "items": [result_view(row, attachments[row.id]) for row in rows],
        "item": item,
        "effective_result": item["effective_result"],
        "draft": result_view(draft, attachments[draft.id]) if draft else None,
        "latest_confirmed_result_id": latest_confirmed_id,
    }


def new_result_draft(db, request, actor, context, body, versions):
    item = context.item
    require(item.status == "IN_PROGRESS", "Chỉ ghi kết quả cho mục đã nhận và chưa có bản nháp.")
    require(item.first_confirmed_at is None, "Hãy điều chỉnh phiên bản đã thu hồi để ghi lý do sửa.")
    result = Result(
        item_id=item.id, version_no=versions[0].version_no + 1 if versions else 1,
        status="DRAFT", author_id=actor.user.id,
    )
    fill_result(result, body, context)
    db.add(result)
    item.status = "RESULT_DRAFT"
    bump(item)
    db.flush()
    item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_DRAFTED", before={"status": "IN_PROGRESS"})
    result_audit(db, request, actor, context, result, "RESULT_CREATED")
    return result


@router.post("/service-order-items/{item_id}/results", status_code=201)
def create_result(item_id: int, body: ResultInput, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context = cls_context(db, actor, item_id, lock=True)
    assign_required(actor, context.item)

    def command():
        checked_version(context.item, body.expected_version)
        result = new_result_draft(db, request, actor, context, body, versions_for(db, item_id))
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:create-draft:{item_id}", key, body, command)


def edit_result_draft(db, request, actor, context, result, body):
    draft_editable(context.item, result)
    before = {
        "version": result.version, "status": result.status,
        "has_numeric": result.numeric_value is not None, "has_text": bool(result.text_value),
    }
    fill_result(result, body, context)
    bump(result)
    result_audit(db, request, actor, context, result, "RESULT_EDITED", before)


@router.patch("/results/{result_id}")
def update_result(result_id: int, body: ResultInput, request: Request, db: Db, actor: Current):
    context, result = change_result(db, actor, result_id, body.expected_version)
    edit_result_draft(db, request, actor, context, result, body)
    db.commit()
    return single_result(db, result)


@router.put("/lab/items/{item_id}/result-draft")
def save_result_draft(item_id: int, body: DraftInput, request: Request, db: Db, actor: Current):
    context = cls_context(db, actor, item_id, lock=True)
    assign_required(actor, context.item)
    versions = versions_for(db, item_id)
    result = next((row for row in versions if row.status == "DRAFT"), None)
    if result is None:
        require(body.expected_version is None, "Bản nháp kết quả đã thay đổi. Hãy tải lại.", "VERSION_CONFLICT")
        result = new_result_draft(db, request, actor, context, body, versions)
    else:
        checked_version(result, body.expected_version)
        edit_result_draft(db, request, actor, context, result, body)
    db.commit()
    return single_result(db, result)


def submit_draft(db, request, actor, context, result, body, key):
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        checked_version(item, body.expected_item_version)
        draft_editable(item, result)
        ready_for_review(db, result, context.result_kind)
        previous = item.status
        item.status = AWAITING_REVIEW
        result.return_reason = None
        bump(item)
        bump(result)
        bump(context.encounter)
        item_audit(db, request, actor, context, "SERVICE_ITEM_SUBMITTED_FOR_REVIEW", before={"status": previous})
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:submit:{result.id}", key, body, command)


@router.post("/results/{result_id}/submit")
def submit_result(result_id: int, body: ApprovalCommand, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context, result = change_result(db, actor, result_id)
    return submit_draft(db, request, actor, context, result, body, key)


@router.post("/lab/items/{item_id}/result-submit")
def submit_item_result(item_id: int, body: ItemSubmission, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context = cls_context(db, actor, item_id, lock=True)
    result = db.scalar(select(Result).where(Result.id == body.result_id, Result.item_id == item_id))
    if result is None:
        missing("Kết quả cận lâm sàng")
    assign_required(actor, context.item)
    return submit_draft(db, request, actor, context, result, body, key)


@router.post("/results/{result_id}/return")
@router.post("/lab/results/{result_id}/return")
def return_result(result_id: int, body: ReturnResult, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context, result = change_result(db, actor, result_id, confirmation=True)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        checked_version(item, body.expected_item_version)
        require(result.status == "DRAFT" and item.status == AWAITING_REVIEW, "Chỉ trả lại kết quả đang chờ duyệt.")
        effective = db.scalar(select(Result.id).where(Result.item_id == item.id, Result.status == "CONFIRMED"))
        item.status = "CONFIRMED" if effective is not None else "RESULT_DRAFT"
        result.return_reason = body.reason
        bump(result)
        bump(item)
        bump(context.encounter)
        item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_RETURNED", before={"status": "AWAITING_APPROVAL"}, reason=body.reason)
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:return:{result_id}", key, body, command)


@router.post("/results/{result_id}/confirm")
@router.post("/lab/results/{result_id}/confirm")
def confirm_result(result_id: int, body: ApprovalCommand, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, confirmation=True)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        checked_version(item, body.expected_item_version)
        require(result.status == "DRAFT" and item.status == AWAITING_REVIEW, "Chỉ xác nhận kết quả đã gửi duyệt.")
        ready_for_review(db, result, context.result_kind)
        prior = db.scalar(select(Result).where(Result.item_id == item.id, Result.status == "CONFIRMED"))
        if prior:
            prior.status = "SUPERSEDED"
            bump(prior)
            result_audit(db, request, actor, context, prior, "RESULT_SUPERSEDED", {"status": "CONFIRMED"})
            db.flush()
        result.status = "CONFIRMED"
        result.confirmed_by = actor.user.id
        result.confirmed_at = now()
        item.status = "CONFIRMED"
        if item.first_confirmed_at is None:
            item.first_confirmed_at = result.confirmed_at
        bump(result)
        bump(item)
        bump(context.encounter)
        if result.supersedes_id is not None:
            open_clinical_review(
                db, request, actor, context.encounter, result.revision_reason or "Xác nhận kết quả thay thế",
                "RESULT_AMENDED", item_id=item.id, result_id=result.id,
            )
        mark_day(db, context.order.report_date)
        item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_CONFIRMED", before={"status": "AWAITING_APPROVAL"})
        result_audit(db, request, actor, context, result, "RESULT_CONFIRMED", {"status": "DRAFT"}, result.revision_reason)
        evaluate_encounter(db, request, actor, context.encounter)
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:confirm:{result_id}", key, body, command)


@router.post("/results/{result_id}/revise", status_code=201)
@router.post("/lab/results/{result_id}/amendments", status_code=201)
def revise_result(result_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, confirmation=True, allow_completed=True)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        versions = versions_for(db, item.id)
        require(not any(row.status == "DRAFT" for row in versions), "Mục đang có một bản nháp kết quả.")
        effective = next((row for row in versions if row.status == "CONFIRMED"), None)
        last_confirmed = next((row for row in versions if row.confirmed_at is not None), None)
        source = effective or last_confirmed
        require(source is not None and source.id == result.id, "Hãy điều chỉnh từ bản hiệu lực hoặc bản mới nhất đã thu hồi.")
        draft = Result(
            item_id=item.id, version_no=versions[0].version_no + 1, status="DRAFT",
            text_value=result.text_value, numeric_value=result.numeric_value, unit=result.unit, interpretation=result.interpretation,
            revision_reason=body.reason, author_id=actor.user.id, supersedes_id=result.id,
        )
        db.add(draft)
        previous = {"status": item.status, "assigned_to": item.assigned_to}
        if "CLS" in actor.roles:
            item.assigned_to = actor.user.id
        if effective is None:
            item.status = "RESULT_DRAFT"
        bump(item)
        bump(result)
        db.flush()
        open_clinical_review(
            db, request, actor, context.encounter, body.reason, "RESULT_AMENDMENT", item_id=item.id, result_id=draft.id, waiting=True,
        )
        item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_REVISED", before=previous, reason=body.reason)
        result_audit(db, request, actor, context, draft, "RESULT_REVISED", {"id": result.id, "status": result.status}, body.reason)
        clone_result_attachments(db, result.id, draft.id, actor.user.id, installed)
        return single_result(db, draft)

    with cleanup_rolled_back_attachments(db) as installed:
        return once(db, request, actor.user.id, f"result:amend:{result_id}", key, body, command)


@router.post("/results/{result_id}/withdraw")
@router.post("/lab/results/{result_id}/revoke")
def withdraw_result(result_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, confirmation=True, allow_completed=True)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        previous = result.status
        require(previous == "CONFIRMED", "Chỉ thu hồi được kết quả đang hiệu lực.")
        versions = versions_for(db, item.id)
        draft = next((row for row in versions if row.status == "DRAFT"), None)
        result.status = "WITHDRAWN"
        result.withdrawal_reason = body.reason
        bump(result)
        old_item = item.status
        if draft is None:
            draft = Result(item_id=item.id, version_no=versions[0].version_no + 1, status="DRAFT",
                           author_id=actor.user.id, supersedes_id=result.id, revision_reason=body.reason)
            db.add(draft)
            db.flush()
            result_audit(db, request, actor, context, draft, "RESULT_REPLACEMENT_CREATED", reason=body.reason)
        else:
            before = {"version": draft.version, "supersedes_id": draft.supersedes_id}
            draft.supersedes_id = result.id
            draft.return_reason = body.reason
            bump(draft)
            result_audit(db, request, actor, context, draft, "RESULT_REPLACEMENT_REOPENED", before, body.reason)
        item.status = "RESULT_DRAFT"
        bump(item)
        mark_day(db, context.order.report_date)
        open_clinical_review(
            db, request, actor, context.encounter, body.reason, "RESULT_WITHDRAWN", item_id=item.id, result_id=result.id, waiting=True,
        )
        item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_WITHDRAWN", before={"status": old_item}, reason=body.reason)
        result_audit(db, request, actor, context, result, "RESULT_WITHDRAWN", {"status": previous}, body.reason)
        evaluate_encounter(db, request, actor, context.encounter)
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:revoke:{result_id}", key, body, command)


@router.post("/lab/results/{result_id}/discard")
def discard_result(result_id: int, body: Reason, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    context = cls_context(db, actor, item_for_result(db, result_id), lock=True,
                          confirmation="CLS" not in actor.roles, allow_completed=True)
    item = context.item
    result = db.get(Result, result_id, populate_existing=True)
    amendment = result.supersedes_id is not None
    if amendment:
        need(actor, "CLS_CONFIRM")
    else:
        assign_required(actor, item)

    def command():
        checked_version(result, body.expected_version)
        require(result.status == "DRAFT", "Chỉ được bỏ bản kết quả nháp.")
        if not amendment:
            require(item.status == "RESULT_DRAFT", "Trả lại bản đang chờ duyệt trước khi bỏ nháp.")
        effective = db.scalar(select(Result.id).where(Result.item_id == item.id, Result.status == "CONFIRMED"))
        previous = item.status
        result.status, result.discard_reason = "DISCARDED", body.reason
        item.status = "CONFIRMED" if effective is not None else "IN_PROGRESS"
        bump(result)
        bump(item)
        bump(context.encounter)
        if amendment:
            open_clinical_review(db, request, actor, context.encounter, body.reason, "RESULT_AMENDMENT_DISCARDED",
                                 item_id=item.id, result_id=effective, waiting=True)
        item_audit(db, request, actor, context, "SERVICE_ITEM_DRAFT_DISCARDED", before={"status": previous}, reason=body.reason)
        result_audit(db, request, actor, context, result, "RESULT_DRAFT_DISCARDED", {"status": "DRAFT"}, body.reason)
        evaluate_encounter(db, request, actor, context.encounter)
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:discard:{result_id}", key, body, command)


def validated_file(upload):
    content = upload.file.read(MAX_ATTACHMENT_SIZE + 1)
    if len(content) > MAX_ATTACHMENT_SIZE:
        raise Problem(413, "FILE_TOO_LARGE", "Tệp đính kèm không được lớn hơn 10 MiB.")
    signatures = {
        "application/pdf": content.startswith(b"%PDF-") and b"%%EOF" in content[-1024:],
        "image/png": content.startswith(bytes.fromhex("89504e470d0a1a0a")) and content[-8:-4] == b"IEND",
        "image/jpeg": content.startswith(bytes.fromhex("ffd8ff")) and content.endswith(bytes.fromhex("ffd9")),
    }
    mime_type = next((mime for mime, matched in signatures.items() if matched), None)
    if mime_type is None or upload.content_type not in (None, "application/octet-stream", mime_type):
        raise Problem(422, "FILE_TYPE_INVALID", "Chọn tệp PDF, PNG hoặc JPEG hợp lệ.", {
            "file": "Nội dung tệp không khớp định dạng được hỗ trợ.",
        })
    name = (upload.filename or "tep").replace(chr(92), "/").rsplit("/", 1)[-1]
    name = "".join(character if character.isprintable() else "_" for character in name)[:180].strip() or "tep"
    return content, mime_type, name


def store_attachment(storage_key, content):
    spool = None
    try:
        settings.files_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=settings.files_dir, prefix=".pending-", delete=False) as output:
            spool = output.name
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(spool, settings.files_dir / storage_key)
        spool = None
    except OSError:
        raise Problem(503, "FILE_STORAGE_UNAVAILABLE", "Chưa thể ghi tệp. Vui lòng thử lại sau.") from None
    finally:
        if spool:
            try:
                os.unlink(spool)
            except OSError:
                pass


@contextmanager
def cleanup_rolled_back_attachments(db):
    installed = []
    try:
        yield installed
    except Exception as error:
        # A lost database connection can leave the commit outcome uncertain.
        # The orphan cleanup job can verify those files after the database returns.
        if installed and not (isinstance(error, DBAPIError) and error.connection_invalidated):
            discard_unreferenced_files(db, installed)
        raise


def discard_unreferenced_files(db, installed):
    try:
        db.rollback()
        referenced = set(db.scalars(select(Attachment.storage_key).where(
            Attachment.storage_key.in_([path.name for path in installed]),
        )))
    except SQLAlchemyError:
        return
    for path in installed:
        if path.name not in referenced:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def clone_result_attachments(db, source_id, draft_id, actor_id, installed):
    sources = db.scalars(select(Attachment).where(
        Attachment.result_id == source_id, Attachment.deleted_at.is_(None),
    ).order_by(Attachment.id)).all()
    try:
        for source in sources:
            with (settings.files_dir / source.storage_key).open("rb") as stream:
                content = stream.read(MAX_ATTACHMENT_SIZE + 1)
            if len(content) != source.size_bytes or hashlib.sha256(content).hexdigest() != source.checksum:
                raise OSError("Invalid attachment checksum")
            key = uuid4().hex
            store_attachment(key, content)
            installed.append(settings.files_dir / key)
            db.add(Attachment(
                result_id=draft_id, storage_key=key, uploaded_by=actor_id, file_name=source.file_name,
                mime_type=source.mime_type, size_bytes=source.size_bytes, checksum=source.checksum,
            ))
        db.flush()
    except OSError:
        raise Problem(503, "FILE_STORAGE_UNAVAILABLE", "Chưa thể sao chép tệp của bản gốc.") from None


def bump_attachment_versions(context, result):
    bump(result)
    bump(context.item)
    bump(context.encounter)


@router.get("/results/{result_id}/attachments")
def list_result_attachments(result_id: int, db: Db, actor: Current):
    result = read_result(db, actor, result_id)
    return {"items": attachments_for(db, [result.id])[result.id]}


@router.post("/results/{result_id}/attachments", status_code=201)
def add_result_attachment(
    result_id: int, file: Annotated[UploadFile, File()], expected_version: Annotated[int, Form(ge=1)],
    request: Request, db: Db, actor: Current, key: IdempotencyKey,
):
    return upload_result_file(result_id, file, expected_version, request, db, actor, key)


@router.post("/lab/results/{result_id}/attachments", status_code=201)
def attach_lab_result_file(
    result_id: int, file: Annotated[UploadFile, File()], expected_result_version: Annotated[int, Form(ge=1)],
    request: Request, db: Db, actor: Current, key: IdempotencyKey,
):
    return upload_result_file(result_id, file, expected_result_version, request, db, actor, key, metadata=True)


def upload_result_file(result_id, file, expected_version, request, db, actor, key, *, metadata=False):
    context, result = change_result(db, actor, result_id)
    content, mime_type, name = validated_file(file)
    checksum = hashlib.sha256(content).hexdigest()

    def command():
        checked_version(result, expected_version)
        draft_editable(context.item, result)
        require(len(attachments_for(db, [result.id])[result.id]) < MAX_ATTACHMENTS, "Kết quả đã có tối đa 5 tệp.")
        attachment = Attachment(
            result_id=result.id, storage_key=uuid4().hex, file_name=name, mime_type=mime_type,
            size_bytes=len(content), checksum=checksum, uploaded_by=actor.user.id,
        )
        db.add(attachment)
        bump_attachment_versions(context, result)
        result_audit(db, request, actor, context, result, "RESULT_ATTACHMENT_ADDED")
        db.flush()
        if metadata:
            view = {**attachment_view(attachment), "result_id": result.id, "result_version": result.version,
                    "item_version": context.item.version, "encounter_version": context.encounter.version}
        else:
            view = single_result(db, result)
        store_attachment(attachment.storage_key, content)
        installed.append(settings.files_dir / attachment.storage_key)
        return view

    payload = {"expected_version": expected_version, "file_name": name, "mime_type": mime_type, "checksum": checksum}
    with cleanup_rolled_back_attachments(db) as installed:
        return once(db, request, actor.user.id, f"result:attachment:{result_id}", key, payload, command)


@router.post("/lab/attachments/{attachment_id}/remove")
def remove_result_attachment(attachment_id: int, body: RemoveAttachment, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    result_id = db.scalar(select(Attachment.result_id).where(Attachment.id == attachment_id))
    if result_id is None:
        missing("Tệp đính kèm")
    context, result = change_result(db, actor, result_id)

    def command():
        checked_version(result, body.expected_version)
        draft_editable(context.item, result)
        attachment = db.get(Attachment, attachment_id, populate_existing=True)
        require(attachment.deleted_at is None, "Tệp đã được bỏ khỏi bản nháp.")
        attachment.deleted_at = now()
        bump_attachment_versions(context, result)
        audit(db, request, actor.user.id, "RESULT_ATTACHMENT_REMOVED", "result", result.id,
              encounter_id=context.encounter.id, before={"attachment_id": attachment.id}, reason=body.reason)
        return single_result(db, result)

    return once(db, request, actor.user.id, f"result:remove-attachment:{attachment_id}", key, body, command)


@router.get("/attachments/{attachment_id}")
@router.get("/lab/attachments/{attachment_id}/download")
def download_attachment(attachment_id: int, db: Db, actor: Current):
    attachment = db.get(Attachment, attachment_id)
    if attachment is None or attachment.deleted_at is not None:
        missing("Tệp đính kèm")
    read_result(db, actor, attachment.result_id)
    path = settings.files_dir / attachment.storage_key
    if not path.is_file():
        missing("Tệp đính kèm")
    return FileResponse(
        path, media_type=attachment.mime_type, filename=attachment.file_name,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )
