import hashlib
import re
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field, field_validator
from sqlalchemy import select

from app.cls import (
    AWAITING_REVIEW,
    attachments_for,
    cls_context,
    item_audit,
    item_view,
    read_context,
    result_view,
)
from app.core import (
    Db,
    IdempotencyKey,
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
from app.identity import Current
from app.models import Attachment, Result

router = APIRouter(tags=["Kết quả cận lâm sàng"])
MAX_ATTACHMENT_SIZE = 5 * 1024 * 1024
MAX_ATTACHMENTS = 5


class ResultInput(Version):
    text_value: str = Field(default="", max_length=20000)
    numeric_value: Decimal | None = Field(default=None, max_digits=18, decimal_places=6)
    unit: str | None = Field(default=None, max_length=40)

    @field_validator("numeric_value", mode="before")
    @classmethod
    def decimal_string(cls, value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value)):
            raise ValueError("Nhập số đo dưới dạng chuỗi thập phân.")
        return value


class ApprovalCommand(Version):
    expected_item_version: int = Field(ge=1)


class ReturnResult(ApprovalCommand):
    reason: str = Field(min_length=3, max_length=500)


def versions_for(db, item_id):
    return db.scalars(
        select(Result).where(Result.item_id == item_id).order_by(Result.version_no.desc()),
    ).all()


def single_result(db, result):
    return result_view(result, attachments_for(db, [result.id])[result.id])


def assign_required(actor, item):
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
    if mode == "DOCTOR" and result.status != "CONFIRMED":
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


def fill_result(result, body, service):
    if service.result_kind in ("TEXT", "FILE") and body.numeric_value is not None:
        raise Problem(422, "RESULT_FORMAT", "Dịch vụ này nhận kết quả văn bản hoặc tệp.", {
            "numeric_value": "Bỏ số đo cho dịch vụ này.",
        })
    result.text_value = body.text_value
    result.numeric_value = body.numeric_value
    result.unit = body.unit or None


def ready_for_review(db, result, service):
    has_attachment = db.scalar(select(Attachment.id).where(Attachment.result_id == result.id).limit(1)) is not None
    if service.result_kind == "NUMERIC" and result.numeric_value is None:
        raise Problem(422, "RESULT_INCOMPLETE", "Dịch vụ này cần kết quả định lượng.", {
            "numeric_value": "Nhập số đo trước khi gửi duyệt.",
        })
    if service.result_kind == "TEXT" and not result.text_value:
        raise Problem(422, "RESULT_INCOMPLETE", "Dịch vụ này cần kết quả văn bản.", {
            "text_value": "Nhập kết quả trước khi gửi duyệt.",
        })
    if service.result_kind == "FILE" and not has_attachment:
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
def read_item_results(item_id: int, db: Db, actor: Current):
    context, mode = read_context(db, actor, item_id)
    rows = versions_for(db, item_id)
    if mode == "DOCTOR":
        rows = [row for row in rows if row.status == "CONFIRMED"]
    elif context.item.assigned_to != actor.user.id and "CLS_CONFIRM" not in actor.roles:
        rows = [row for row in rows if row.status != "DRAFT"]
    attachments = attachments_for(db, [row.id for row in rows])
    output = [result_view(row, attachments[row.id]) for row in rows]
    return {
        "item": item_view(db, context, mode), "items": output,
        "effective_result": next((row for row in output if row["status"] == "CONFIRMED"), None),
    }


@router.post("/service-order-items/{item_id}/results", status_code=201)
def create_result(item_id: int, body: ResultInput, request: Request, db: Db, actor: Current):
    context = cls_context(db, actor, item_id, lock=True)
    item = context.item
    assign_required(actor, item)
    checked_version(item, body.expected_version)
    require(item.status == "IN_PROGRESS", "Chỉ ghi kết quả cho mục đã nhận và chưa có bản nháp.")
    require(item.first_confirmed_at is None, "Hãy điều chỉnh phiên bản đã thu hồi để ghi lý do sửa.")
    versions = versions_for(db, item_id)
    result = Result(
        item_id=item_id, version_no=versions[0].version_no + 1 if versions else 1,
        status="DRAFT", author_id=actor.user.id,
    )
    fill_result(result, body, context.service)
    db.add(result)
    item.status = "RESULT_DRAFT"
    bump(item)
    db.flush()
    item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_DRAFTED", before={"status": "IN_PROGRESS"})
    result_audit(db, request, actor, context, result, "RESULT_CREATED")
    db.commit()
    return single_result(db, result)


@router.patch("/results/{result_id}")
def update_result(result_id: int, body: ResultInput, request: Request, db: Db, actor: Current):
    context, result = change_result(db, actor, result_id, body.expected_version)
    draft_editable(context.item, result)
    before = {
        "version": result.version, "status": result.status,
        "has_numeric": result.numeric_value is not None, "has_text": bool(result.text_value),
    }
    fill_result(result, body, context.service)
    bump(result)
    result_audit(db, request, actor, context, result, "RESULT_EDITED", before)
    db.commit()
    return single_result(db, result)


@router.post("/results/{result_id}/submit")
def submit_result(result_id: int, body: ApprovalCommand, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    context, result = change_result(db, actor, result_id)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        checked_version(item, body.expected_item_version)
        draft_editable(item, result)
        ready_for_review(db, result, context.service)
        previous = item.status
        item.status = AWAITING_REVIEW
        result.return_reason = None
        bump(item)
        bump(result)
        bump(context.encounter)
        item_audit(db, request, actor, context, "SERVICE_ITEM_SUBMITTED_FOR_REVIEW", before={"status": previous})
        return single_result(db, result)

    return once(db, actor.user.id, f"result:submit:{result_id}", key, body, command)


@router.post("/results/{result_id}/return")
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

    return once(db, actor.user.id, f"result:return:{result_id}", key, body, command)


@router.post("/results/{result_id}/confirm")
def confirm_result(result_id: int, body: ApprovalCommand, request: Request, db: Db, actor: Current, key: IdempotencyKey):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, confirmation=True)
    item = context.item

    def command():
        checked_version(result, body.expected_version)
        checked_version(item, body.expected_item_version)
        require(result.status == "DRAFT" and item.status == AWAITING_REVIEW, "Chỉ xác nhận kết quả đã gửi duyệt.")
        ready_for_review(db, result, context.service)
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

    return once(db, actor.user.id, f"result:confirm:{result_id}", key, body, command)


@router.post("/results/{result_id}/revise", status_code=201)
def revise_result(result_id: int, body: Reason, request: Request, db: Db, actor: Current):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, body.expected_version, confirmation=True, allow_completed=True)
    item = context.item
    versions = versions_for(db, item.id)
    require(not any(row.status == "DRAFT" for row in versions), "Mục đang có một bản nháp kết quả.")
    effective = next((row for row in versions if row.status == "CONFIRMED"), None)
    last_confirmed = next((row for row in versions if row.confirmed_at is not None), None)
    source = effective or last_confirmed
    require(source is not None and source.id == result.id, "Hãy điều chỉnh từ bản hiệu lực hoặc bản mới nhất đã thu hồi.")
    draft = Result(
        item_id=item.id, version_no=versions[0].version_no + 1, status="DRAFT",
        text_value=result.text_value, numeric_value=result.numeric_value, unit=result.unit,
        revision_reason=body.reason, author_id=actor.user.id, supersedes_id=result.id,
    )
    db.add(draft)
    previous = {"status": item.status, "assigned_to": item.assigned_to}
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
    db.commit()
    return single_result(db, draft)


@router.post("/results/{result_id}/withdraw")
def withdraw_result(result_id: int, body: Reason, request: Request, db: Db, actor: Current):
    from app.clinical import open_clinical_review

    context, result = change_result(db, actor, result_id, body.expected_version, confirmation=True, allow_completed=True)
    item = context.item
    previous = result.status
    require(previous in ("DRAFT", "CONFIRMED"), "Chỉ thu hồi được bản nháp hoặc kết quả đang hiệu lực.")
    require(item.status != AWAITING_REVIEW, "Hãy trả lại bản chờ duyệt trước khi thu hồi kết quả.")
    result.status = "WITHDRAWN"
    result.withdrawal_reason = body.reason
    bump(result)
    remaining = {row.status for row in versions_for(db, item.id) if row.id != result.id}
    old_item = item.status
    if "CONFIRMED" in remaining:
        item.status = "CONFIRMED"
    elif "DRAFT" in remaining:
        item.status = "RESULT_DRAFT"
    else:
        item.status = "IN_PROGRESS"
    bump(item)
    if previous == "CONFIRMED":
        mark_day(db, context.order.report_date)
        open_clinical_review(
            db, request, actor, context.encounter, body.reason, "RESULT_WITHDRAWN", item_id=item.id, result_id=result.id, waiting=True,
        )
    item_audit(db, request, actor, context, "SERVICE_ITEM_RESULT_WITHDRAWN", before={"status": old_item}, reason=body.reason)
    result_audit(db, request, actor, context, result, "RESULT_WITHDRAWN", {"status": previous}, body.reason)
    evaluate_encounter(db, request, actor, context.encounter)
    db.commit()
    return single_result(db, result)


def validated_file(upload):
    content = upload.file.read(MAX_ATTACHMENT_SIZE + 1)
    if len(content) > MAX_ATTACHMENT_SIZE:
        raise Problem(413, "FILE_TOO_LARGE", "Tệp đính kèm không được lớn hơn 5 MB.")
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


@router.get("/results/{result_id}/attachments")
def list_result_attachments(result_id: int, db: Db, actor: Current):
    result = read_result(db, actor, result_id)
    return {"items": attachments_for(db, [result.id])[result.id]}


@router.post("/results/{result_id}/attachments", status_code=201)
def add_result_attachment(
    result_id: int, file: Annotated[UploadFile, File()], expected_version: Annotated[int, Form(ge=1)],
    request: Request, db: Db, actor: Current,
):
    context, result = change_result(db, actor, result_id, expected_version)
    draft_editable(context.item, result)
    require(len(attachments_for(db, [result.id])[result.id]) < MAX_ATTACHMENTS, "Kết quả đã có tối đa 5 tệp.")
    content, mime_type, name = validated_file(file)
    storage_key = uuid4().hex
    attachment = Attachment(
        result_id=result.id, storage_key=storage_key, file_name=name, mime_type=mime_type,
        size_bytes=len(content), checksum=hashlib.sha256(content).hexdigest(),
    )
    db.add(attachment)
    bump(result)
    db.flush()
    result_audit(db, request, actor, context, result, "RESULT_ATTACHMENT_ADDED")
    db.flush()
    try:
        settings.files_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        path = settings.files_dir / storage_key
        with path.open("xb") as output:
            output.write(content)
    except OSError:
        raise Problem(503, "FILE_STORAGE_UNAVAILABLE", "Chưa thể ghi tệp. Vui lòng thử lại sau.") from None
    db.commit()
    return single_result(db, result)


@router.get("/attachments/{attachment_id}")
def download_attachment(attachment_id: int, db: Db, actor: Current):
    attachment = db.get(Attachment, attachment_id)
    if attachment is None:
        missing("Tệp đính kèm")
    read_result(db, actor, attachment.result_id)
    path = settings.files_dir / attachment.storage_key
    if not path.is_file():
        missing("Tệp đính kèm")
    return FileResponse(
        path, media_type=attachment.mime_type, filename=attachment.file_name,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )
