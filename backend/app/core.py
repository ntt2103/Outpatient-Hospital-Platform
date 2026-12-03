import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import URL, create_engine, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_VND = 1_000_000_000_000
API_PREFIX = "/api/v1"


@dataclass(frozen=True)
class Settings:
    files_dir: Path = Path(os.getenv("CLINIC_FILES_DIR", ".local/files"))
    secure_cookie: bool = os.getenv("CLINIC_SECURE_COOKIE", "false").lower() == "true"
    public_origin: str = os.getenv("CLINIC_PUBLIC_ORIGIN", "").rstrip("/")
    dw_read_dsn: str = os.getenv("CLINIC_DW_READ_DSN", "")

    @property
    def database_url(self):
        url = os.getenv("CLINIC_DATABASE_URL")
        if url:
            return url
        return URL.create(
            "postgresql+psycopg",
            username=os.getenv("CLINIC_DB_USER", "clinic"),
            password=os.getenv("CLINIC_DB_PASSWORD"),
            host=os.getenv("CLINIC_DB_HOST", "127.0.0.1"),
            port=int(os.getenv("CLINIC_DB_PORT", "55442")),
            database=os.getenv("CLINIC_DB_NAME", "clinic"),
        )


settings = Settings()


@lru_cache
def engine():
    return create_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)


def get_db(request: Request):
    with Session(engine(), expire_on_commit=False) as session:
        if request.method == "POST" and request.headers.get("Idempotency-Key"):
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
        yield session


Db = Annotated[Session, Depends(get_db)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)]


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str, field_errors=None, details=None, headers=None):
        self.status = status
        self.code = code
        self.message = message
        self.field_errors = field_errors or {}
        self.details = details
        self.headers = headers


def require(condition, message, code="INVALID_STATE"):
    if not condition:
        raise Problem(409, code, message)


def missing(resource="Dữ liệu"):
    raise Problem(404, "NOT_FOUND", f"{resource} không tồn tại hoặc nằm ngoài phạm vi truy cập.")


def checked_version(entity, expected: int):
    require(
        expected == entity.version,
        "Dữ liệu vừa được cập nhật. Hãy tải lại trước khi tiếp tục.",
        "VERSION_CONFLICT",
    )


def bump(entity):
    entity.version += 1
    entity.updated_at = now()


def now():
    return datetime.now(timezone.utc)


def local_day(value=None):
    return (value or now()).astimezone(LOCAL_TZ).date()


def code(prefix):
    return f"{prefix}-{uuid4().hex[:10].upper()}"


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", allow_inf_nan=False)


class Version(Input):
    expected_version: int = Field(ge=1)


class Reason(Version):
    reason: str = Field(min_length=3, max_length=500)


class Page:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1, le=100_000)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    ):
        self.page = page
        self.page_size = page_size

    def apply(self, statement):
        return statement.limit(self.page_size).offset((self.page - 1) * self.page_size)

    def pack(self, items, total):
        return {"items": items, "total": total, "page": self.page, "page_size": self.page_size}


Paging = Annotated[Page, Depends(Page)]


def audit(
    db: Session,
    request: Request,
    actor_id: int,
    action: str,
    target: str,
    target_id: int,
    *,
    encounter_id: int | None = None,
    before=None,
    after=None,
    reason=None,
):
    from app.models import AuditLog

    db.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            target_type=target,
            target_id=target_id,
            encounter_id=encounter_id,
            before=jsonable_encoder(before),
            after=jsonable_encoder(after),
            reason=reason,
            correlation_id=request.state.correlation_id,
        )
    )


def once(db: Session, request: Request, actor_id: int, operation: str, key: str, payload, command, *,
         credential=False, authorize_replay=None):
    from app.models import Idempotency
    from app.operations import export_name

    encoded = json.dumps(jsonable_encoder(payload), sort_keys=True, separators=(",", ":"))
    signature = f"{request.method} {request.url.path}\n{encoded}".encode()
    if credential:
        # Keep password-bearing requests from becoming fast offline password verifiers.
        salt = hashlib.sha256(f"{actor_id}:{operation}:{key}".encode()).digest()
        request_hash = hashlib.pbkdf2_hmac("sha256", signature, salt, 600_000).hex()
    else:
        request_hash = hashlib.sha256(signature).hexdigest()
    claim = (
        insert(Idempotency)
        .values(
            actor_id=actor_id,
            operation=operation,
            key=key,
            request_hash=request_hash,
        )
        .on_conflict_do_nothing()
        .returning(Idempotency.key)
    )
    inserted = db.scalar(claim)
    record = db.get(Idempotency, (actor_id, operation, key))
    request.state.idempotency_operation = export_name(operation)
    if not inserted:
        expected_hash = request_hash if record.response_status is not None else hashlib.sha256(encoded.encode()).hexdigest()
        require(
            record.request_hash == expected_hash,
            "Khóa gửi lại đã được dùng với dữ liệu khác.",
            "IDEMPOTENCY_KEY_REUSED",
        )
        if authorize_replay is not None:
            authorize_replay(record.response)
        request.state.idempotency_replayed = True
        request.state.idempotency_status = record.response_status
        return record.response

    response = jsonable_encoder(command())
    record.response = response
    record.response_status = request.scope["route"].status_code or 200
    record.completed_at = now()
    db.commit()
    return response


def mark_day(db: Session, day):
    from app.models import AnalyticsDay

    statement = insert(AnalyticsDay).values(report_date=day, revision=1)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[AnalyticsDay.report_date],
            set_={"revision": AnalyticsDay.revision + 1},
        )
    )
