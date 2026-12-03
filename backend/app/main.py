import json
import logging
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryFile
from time import perf_counter
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import (
    billing,
    catalog,
    clinical,
    cls,
    cls_results,
    encounters,
    identity,
    operations,
    patients,
    payment_corrections,
    prescriptions,
    refunds,
    reporting,
)
from app.core import API_PREFIX, Db, Problem, now, settings
from app.response_ids import FORMAT_HEADER, IdentifierJSONResponse, numeric_ids

app = FastAPI(
    title="Quản lý khám ngoại trú",
    version="0.1.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    default_response_class=IdentifierJSONResponse,
)
logger = logging.getLogger(__name__)
request_logger = logging.getLogger("clinic.requests")
request_logger.setLevel(logging.INFO)
request_logger.propagate = False
if not request_logger.handlers:
    request_logger.addHandler(logging.StreamHandler())


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.correlation_id = str(uuid4())
    started = perf_counter()
    response = None
    id_format = numeric_ids.set(request.headers.get(FORMAT_HEADER) == "number")
    try:
        response = await call_next(request)
    finally:
        numeric_ids.reset(id_format)
        request_logger.info(json.dumps({
            "timestamp": now().isoformat(), "level": "INFO", "request_id": request.state.correlation_id,
            "actor_id": getattr(request.state, "actor_id", None),
            "method": request.method, "route": getattr(request.scope.get("route"), "path", None),
            "status": response.status_code if response is not None else 500,
            "latency_ms": round((perf_counter() - started) * 1000, 2),
        }))
    activity = getattr(request.state, "session_activity", None)
    if activity and 200 <= response.status_code < 300:
        try:
            await run_in_threadpool(identity.extend_active_session, *activity)
        except SQLAlchemyError:
            logger.warning("Session renewal unavailable for request %s", request.state.correlation_id)
    response.headers["X-Request-ID"] = request.state.correlation_id
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if response.headers.get("content-type", "").startswith("application/json"):
        response.headers.add_vary_header(FORMAT_HEADER)
    if operation := getattr(request.state, "idempotency_operation", None):
        response.headers["Idempotency-Operation"] = operation
    if getattr(request.state, "idempotency_replayed", False):
        response.headers["Idempotency-Replayed"] = "true"
        if status := request.state.idempotency_status:
            response.status_code = status
    return response


def error_response(request, status, code, message, fields=None, details=None, headers=None):
    body = {
        "code": code,
        "message": message,
        "field_errors": fields or {},
        "correlation_id": request.state.correlation_id,
    }
    if details is not None:
        body["details"] = details
    from fastapi.encoders import jsonable_encoder

    return IdentifierJSONResponse(status_code=status, content=jsonable_encoder(body), headers=headers)


@app.exception_handler(Problem)
def domain_error(request: Request, error: Problem):
    return error_response(request, error.status, error.code, error.message, error.field_errors, error.details, error.headers)


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, error: RequestValidationError):
    messages = {
        "missing": "Trường này bắt buộc nhập.",
        "string_too_short": "Nội dung quá ngắn.",
        "string_too_long": "Nội dung quá dài.",
        "extra_forbidden": "Trường này không được hỗ trợ.",
        "value_error": "Giá trị không đáp ứng yêu cầu.",
        "json_invalid": "Nội dung gửi lên không đúng định dạng JSON.",
        "int_type": "Nhập một số nguyên.",
        "int_parsing": "Nhập một số nguyên.",
        "int_from_float": "Nhập một số nguyên, không dùng phần thập phân.",
        "date_parsing": "Nhập ngày theo định dạng YYYY-MM-DD.",
        "date_from_datetime_parsing": "Nhập ngày theo định dạng YYYY-MM-DD.",
        "literal_error": "Chọn một trong các giá trị được hỗ trợ.",
    }
    ranges = {
        "greater_than": "Nhập giá trị lớn hơn {gt}.",
        "greater_than_equal": "Nhập giá trị từ {ge} trở lên.",
        "less_than": "Nhập giá trị nhỏ hơn {lt}.",
        "less_than_equal": "Nhập giá trị tối đa {le}.",
    }
    fields = {}
    for item in error.errors():
        kind = item["type"]
        location = item["loc"]
        path = ".".join(str(part) for part in location[1:]) or (str(location[0]) if location else "body")
        context = item.get("ctx", {})
        if kind == "json_invalid":
            path = "body"
        if isinstance(custom := context.get("error"), ValueError):
            fields[path] = str(custom)
        elif kind in ranges:
            fields[path] = ranges[kind].format(**context)
        else:
            fields[path] = messages.get(kind, "Giá trị không hợp lệ.")
    return error_response(
        request, 422, "INVALID_INPUT", "Vui lòng kiểm tra các trường được đánh dấu.", fields
    )


@app.exception_handler(HTTPException)
def http_error(request: Request, error: HTTPException):
    return error_response(
        request, error.status_code, "HTTP_ERROR", "Đường dẫn hoặc phương thức không khả dụng."
    )


@app.exception_handler(SQLAlchemyError)
def database_error(request: Request, error: SQLAlchemyError):
    if isinstance(error, IntegrityError) and getattr(error.orig, "sqlstate", None) == "23505":
        return error_response(request, 409, "UNIQUE_CONFLICT", "Dữ liệu đã tồn tại. Hãy tải lại và kiểm tra.")
    if isinstance(error, OperationalError):
        state = getattr(error.orig, "sqlstate", None)
        if state == "55P03" and request.headers.get("Idempotency-Key"):
            return error_response(request, 409, "REQUEST_IN_PROGRESS", "Đang chờ thao tác khác. Hãy thử lại với cùng khóa.",
                                  details={"retryable": True}, headers={"Retry-After": "2"})
        retryable = state in {"40001", "40P01", "55P03"}
        if retryable:
            return error_response(
                request, 409, "TRANSACTION_CONFLICT", "Đang có thao tác đồng thời. Hãy tải lại và thử lại."
            )
        return error_response(request, 503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu tạm thời chưa sẵn sàng.")
    logger.error("Database error for request %s (%s)", request.state.correlation_id, type(error).__name__)
    return error_response(request, 500, "DATABASE_ERROR", "Không thể lưu hoặc đọc dữ liệu.")


@app.get(f"{API_PREFIX}/health/live", tags=["Vận hành"])
def live():
    return {"status": "ok"}


@lru_cache
def migration_heads():
    return set(ScriptDirectory(Path(__file__).resolve().parents[1] / "migrations").get_heads())


@app.get(f"{API_PREFIX}/health", include_in_schema=False)
@app.get(f"{API_PREFIX}/health/ready", tags=["Vận hành"], responses={503: {"description": "Chưa sẵn sàng"}})
def ready(db: Db):
    try:
        current = MigrationContext.configure(db.connection()).get_current_heads()
        if set(current) != migration_heads():
            raise Problem(503, "SCHEMA_NOT_READY", "Cơ sở dữ liệu chưa đúng phiên bản triển khai.")
        settings.files_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        with TemporaryFile(dir=settings.files_dir) as probe:
            probe.write(b"ready")
            probe.flush()
    except (CommandError, OSError, SQLAlchemyError):
        raise Problem(503, "SERVICE_NOT_READY", "Dịch vụ chưa sẵn sàng.") from None
    return {"status": "ok"}


for module in (
    identity,
    catalog,
    patients,
    encounters,
    clinical,
    prescriptions,
    cls,
    cls_results,
    billing,
    refunds,
    payment_corrections,
    reporting,
    operations,
):
    app.include_router(module.router, prefix=API_PREFIX)
