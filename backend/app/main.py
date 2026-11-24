import logging
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app import (
    billing,
    catalog,
    clinical,
    cls,
    cls_results,
    encounters,
    identity,
    patients,
    prescriptions,
    reporting,
)
from app.core import API_PREFIX, Db, Problem

app = FastAPI(
    title="Quản lý khám ngoại trú",
    version="0.1.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)
logger = logging.getLogger(__name__)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.correlation_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.correlation_id
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def error_response(request, status, code, message, fields=None, details=None):
    body = {
        "code": code,
        "message": message,
        "field_errors": fields or {},
        "correlation_id": request.state.correlation_id,
    }
    if details is not None:
        body["details"] = details
    from fastapi.encoders import jsonable_encoder

    return JSONResponse(status_code=status, content=jsonable_encoder(body))


@app.exception_handler(Problem)
def domain_error(request: Request, error: Problem):
    return error_response(request, error.status, error.code, error.message, error.field_errors, error.details)


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, error: RequestValidationError):
    messages = {
        "missing": "Trường này bắt buộc nhập.",
        "string_too_short": "Nội dung quá ngắn.",
        "string_too_long": "Nội dung quá dài.",
        "extra_forbidden": "Trường này không được hỗ trợ.",
        "value_error": "Giá trị không đáp ứng yêu cầu.",
        "json_invalid": "Nội dung gửi lên không đúng định dạng JSON.",
    }
    fields = {}
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"][1:]) or str(item["loc"][0])
        custom = item.get("ctx", {}).get("error")
        fields[location] = (
            str(custom)
            if isinstance(custom, ValueError)
            else messages.get(item["type"], "Giá trị không hợp lệ.")
        )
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
        retryable = getattr(error.orig, "sqlstate", None) in {"40001", "40P01", "55P03"}
        if retryable:
            return error_response(
                request, 409, "TRANSACTION_CONFLICT", "Đang có thao tác đồng thời. Hãy tải lại và thử lại."
            )
        return error_response(request, 503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu tạm thời chưa sẵn sàng.")
    logger.error("Database error for request %s (%s)", request.state.correlation_id, type(error).__name__)
    return error_response(request, 500, "DATABASE_ERROR", "Không thể lưu hoặc đọc dữ liệu.")


@app.get(f"{API_PREFIX}/health", tags=["Vận hành"])
def health(db: Db):
    db.execute(text("SELECT 1"))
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
    reporting,
):
    app.include_router(module.router, prefix=API_PREFIX)
