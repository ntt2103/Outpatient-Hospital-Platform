import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from math import ceil
from typing import Annotated, Literal
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, Request, Response
from pydantic import AliasChoices, Field, StringConstraints
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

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
    engine,
    missing,
    now,
    once,
    require,
    settings,
)
from app.models import (
    Department,
    Doctor,
    Encounter,
    LoginBucket,
    LoginSession,
    Result,
    ServiceItem,
    User,
    UserRole,
)

router = APIRouter(tags=["Tài khoản"])
COOKIE = "cnpm_session"
CSRF_COOKIE = "cnpm_csrf"
SESSION_AGE = timedelta(hours=8)
SESSION_IDLE = timedelta(minutes=30)
SESSION_TOUCH_INTERVAL = timedelta(minutes=1)
LOGIN_WINDOW = timedelta(minutes=15)
ROLE_LABELS = {
    "ADMIN": "Quản trị viên",
    "RECEPTION": "Lễ tân",
    "DOCTOR": "Bác sĩ",
    "CLS": "Nhân viên cận lâm sàng",
    "CLS_CONFIRM": "Xác nhận kết quả CLS",
    "CASHIER": "Thu ngân",
    "MANAGER": "Quản lý",
}
RoleCode = Literal["ADMIN", "RECEPTION", "DOCTOR", "CLS", "CLS_CONFIRM", "CASHIER", "MANAGER"]
CLS_ROLES = ("CLS", "CLS_CONFIRM")
Password = Annotated[str, StringConstraints(strip_whitespace=False, min_length=12, max_length=128)]
Username = Annotated[str, StringConstraints(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")]
passwords = PasswordHasher()
ADMIN_LOCK = 9_421_106
PASSWORD_CHANGE_PATHS = {
    f"{API_PREFIX}/auth/{action}" for action in ("me", "csrf", "change-password", "logout")
}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@lru_cache
def dummy_password_hash():
    return passwords.hash(secrets.token_urlsafe(32))


def roles_of(db, user_id):
    return set(db.scalars(select(UserRole.role_code).where(UserRole.user_id == user_id)).all())


@dataclass
class Actor:
    user: User
    roles: set[str]
    csrf_token: str


def need(actor, *roles):
    if actor.roles.isdisjoint(roles):
        raise Problem(403, "FORBIDDEN", "Tài khoản không có quyền thực hiện thao tác này.")


def csrf_value(token):
    return digest(f"csrf:{token}")


def cookie_name(name):
    return f"__Host-{name}" if settings.secure_cookie else name


def set_auth_cookie(response, name, value):
    response.set_cookie(
        cookie_name(name), value, max_age=int(SESSION_AGE.total_seconds()), path="/",
        secure=settings.secure_cookie, httponly=name == COOKIE, samesite="lax",
    )


def session_active(session, moment):
    return session and not session.revoked_at and moment < min(session.idle_expires_at, session.absolute_expires_at)


def extend_active_session(token_hash, moment):
    with Session(engine()) as db, db.begin():
        db.execute(update(LoginSession).where(
            LoginSession.token_hash == token_hash, LoginSession.revoked_at.is_(None),
            LoginSession.idle_expires_at > moment, LoginSession.absolute_expires_at > moment,
            LoginSession.last_seen_at <= moment - SESSION_TOUCH_INTERVAL,
        ).values(
            last_seen_at=moment,
            idle_expires_at=func.least(LoginSession.absolute_expires_at, moment + SESSION_IDLE),
        ))


def check_origin(request):
    origin = request.headers.get("origin")
    if not origin:
        return
    if settings.public_origin:
        valid = origin == settings.public_origin
    else:
        parsed = urlsplit(origin)
        valid = parsed.scheme in {"http", "https"} and parsed.netloc.lower() == request.url.netloc.lower()
    if not valid:
        raise Problem(403, "ORIGIN_DENIED", "Yêu cầu đến từ trang ngoài ứng dụng.")


def current(request: Request, db: Db):
    token = request.cookies.get(cookie_name(COOKIE), "")
    session = db.get(LoginSession, digest(token)) if token and len(token) <= 128 else None
    moment = now()
    if not session_active(session, moment):
        raise Problem(401, "SESSION_REQUIRED", "Vui lòng đăng nhập để tiếp tục.")
    user = db.get(User, session.user_id)
    if not user or not user.active:
        raise Problem(401, "SESSION_REQUIRED", "Phiên đăng nhập đã hết hiệu lực.")
    request.state.actor_id = user.id
    if user.must_change_password and request.url.path not in PASSWORD_CHANGE_PATHS:
        raise Problem(403, "PASSWORD_CHANGE_REQUIRED", "Hãy đổi mật khẩu tạm để tiếp tục.")
    csrf = csrf_value(token)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request)
        provided = request.headers.get("X-CSRF-Token", "")
        browser = request.cookies.get(cookie_name(CSRF_COOKIE), "")
        if not secrets.compare_digest(provided.encode(), browser.encode()) or not secrets.compare_digest(
            digest(provided), session.csrf_hash or "",
        ):
            raise Problem(403, "CSRF_DENIED", "Phiên thao tác không hợp lệ. Hãy tải lại trang.")
        if not request.url.path.startswith(f"{API_PREFIX}/auth/") and moment - session.last_seen_at >= SESSION_TOUCH_INTERVAL:
            request.state.session_activity = (session.token_hash, moment)
    return Actor(user, roles_of(db, user.id), csrf)


Current = Annotated[Actor, Depends(current)]


def user_data(user, roles):
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "active": user.active,
        "must_change_password": user.must_change_password,
        "department_id": user.department_id,
        "version": user.version,
        "roles": sorted(roles),
    }


class Login(Input):
    username: Username
    password: Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=128)]


def login_buckets(db, address, username):
    scopes = (digest(f"ip:{address}"), digest(f"user:{username}"))
    buckets = []
    for scope in scopes:
        db.execute(insert(LoginBucket).values(scope_hash=scope, window_at=now(), attempts=0).on_conflict_do_nothing())
        buckets.append(db.get(LoginBucket, scope, with_for_update=True, populate_existing=True))
    moment = now()
    blocked = [row.blocked_until for row in buckets if row.blocked_until and row.blocked_until > moment]
    if blocked:
        db.commit()
        retry_after = max(1, ceil((max(blocked) - moment).total_seconds()))
        raise Problem(
            429, "LOGIN_LIMIT", "Đã thử đăng nhập quá nhiều lần. Hãy thử lại sau ít phút.",
            headers={"Retry-After": str(retry_after)},
        )
    for row in buckets:
        if row.blocked_until or row.window_at + LOGIN_WINDOW <= moment:
            row.attempts, row.window_at, row.blocked_until = 0, moment, None
    return buckets


def record_login_failure(db, buckets):
    for row, limit in zip(buckets, (30, 5), strict=True):
        row.attempts += 1
        if row.attempts >= limit:
            row.blocked_until = now() + LOGIN_WINDOW
    db.commit()
    raise Problem(401, "LOGIN_FAILED", "Tên đăng nhập hoặc mật khẩu không đúng.")


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response, db: Db):
    check_origin(request)
    username = body.username.lower()
    address = request.client.host if request.client else "local"
    buckets = login_buckets(db, address, username)
    user = db.scalar(select(User).where(User.username == username).with_for_update())
    try:
        passwords.verify(user.password_hash if user else dummy_password_hash(), body.password)
    except VerificationError:
        record_login_failure(db, buckets)
    if not user or not user.active:
        record_login_failure(db, buckets)
    db.delete(buckets[1])
    old_token = request.cookies.get(cookie_name(COOKIE), "")
    if old_token and len(old_token) <= 128:
        db.execute(
            update(LoginSession).where(LoginSession.token_hash == digest(old_token)).values(revoked_at=now())
        )
    token = secrets.token_urlsafe(32)
    csrf = csrf_value(token)
    signed_in_at = now()
    db.add(LoginSession(
        token_hash=digest(token), user_id=user.id, last_seen_at=signed_in_at,
        idle_expires_at=signed_in_at + SESSION_IDLE, absolute_expires_at=signed_in_at + SESSION_AGE, csrf_hash=digest(csrf),
    ))
    audit(db, request, user.id, "LOGIN", "user", user.id)
    result = user_data(user, roles_of(db, user.id))
    db.commit()
    response.delete_cookie(COOKIE, path=API_PREFIX, secure=settings.secure_cookie, httponly=True, samesite="lax")
    set_auth_cookie(response, COOKIE, token)
    set_auth_cookie(response, CSRF_COOKIE, csrf)
    return {**result, "csrf_token": csrf}


@router.get("/auth/me")
def me(actor: Current):
    return {**user_data(actor.user, actor.roles), "csrf_token": actor.csrf_token}


@router.get("/auth/csrf", status_code=204)
def reissue_csrf(response: Response, actor: Current):
    set_auth_cookie(response, CSRF_COOKIE, actor.csrf_token)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, actor: Current, db: Db):
    session = db.get(LoginSession, digest(request.cookies[cookie_name(COOKIE)]))
    session.revoked_at = now()
    audit(db, request, actor.user.id, "LOGOUT", "user", actor.user.id)
    db.commit()
    clear_session_cookie(response)


def clear_session_cookie(response):
    for name in (COOKIE, CSRF_COOKIE):
        response.delete_cookie(cookie_name(name), path="/", secure=settings.secure_cookie, httponly=name == COOKIE, samesite="lax")


def revoke_user_sessions(db, user_id):
    db.execute(
        update(LoginSession)
        .where(LoginSession.user_id == user_id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=now())
    )


class ChangePassword(Input):
    current_password: Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=128)]
    new_password: Password


def password_change_state(user):
    return {"version": user.version, "must_change_password": user.must_change_password}


@router.post("/auth/change-password", status_code=204)
def change_password(body: ChangePassword, request: Request, response: Response, actor: Current, db: Db):
    user = db.get(User, actor.user.id, with_for_update=True, populate_existing=True)
    session = db.get(LoginSession, digest(request.cookies[cookie_name(COOKIE)]), populate_existing=True)
    if not user.active or not session_active(session, now()):
        raise Problem(401, "SESSION_REQUIRED", "Phiên đăng nhập đã hết hiệu lực.")
    try:
        passwords.verify(user.password_hash, body.current_password)
    except VerificationError:
        raise Problem(422, "PASSWORD_INVALID", "Mật khẩu hiện tại không đúng.") from None
    if body.new_password == body.current_password:
        raise Problem(422, "PASSWORD_UNCHANGED", "Mật khẩu mới cần khác mật khẩu hiện tại.")
    before = password_change_state(user)
    user.password_hash = passwords.hash(body.new_password)
    user.must_change_password = False
    bump(user)
    revoke_user_sessions(db, user.id)
    audit(db, request, user.id, "CHANGE_PASSWORD", "user", user.id, before=before, after=password_change_state(user))
    db.commit()
    clear_session_cookie(response)


class CreateUser(Input):
    username: Username
    display_name: str = Field(min_length=2, max_length=120)
    temporary_password: Password = Field(validation_alias=AliasChoices("temporary_password", "password"))
    department_id: int | None = Field(default=None, gt=0)
    roles: list[RoleCode] = Field(min_length=1, max_length=7)


class EditUser(Version):
    display_name: str | None = Field(default=None, min_length=2, max_length=120)
    active: bool | None = None
    department_id: int | None = Field(default=None, gt=0)
    roles: list[RoleCode] | None = Field(default=None, max_length=7)


class ResetPassword(Reason):
    temporary_password: Password


class EditRoles(Version):
    roles: list[RoleCode] = Field(max_length=7)


def validate_roles(db, roles, department_id):
    department = db.get(Department, department_id) if department_id else None
    if department_id and not department:
        raise Problem(
            422, "DEPARTMENT_INVALID", "Bộ phận không tồn tại.", {"department_id": "Chọn bộ phận hợp lệ."}
        )
    if roles.intersection(("DOCTOR", *CLS_ROLES)) and not department:
        raise Problem(422, "DEPARTMENT_REQUIRED", "Bác sĩ, kỹ thuật viên và người duyệt CLS cần được gán bộ phận.")


def set_roles(db, user, roles):
    db.execute(delete(UserRole).where(UserRole.user_id == user.id))
    db.add_all(UserRole(user_id=user.id, role_code=role) for role in sorted(roles))
    if "DOCTOR" in roles and not db.scalar(select(Doctor.id).where(Doctor.user_id == user.id)):
        db.add(Doctor(user_id=user.id, code=code("BS")))


def ensure_other_admin(db, user_id):
    require(
        db.scalar(
            select(
                exists(
                    select(User.id)
                    .join(UserRole, UserRole.user_id == User.id)
                    .where(User.id != user_id, User.active, UserRole.role_code == "ADMIN")
                )
            )
        ),
        "Cần duy trì ít nhất một quản trị viên đang hoạt động.",
        "LAST_ADMIN",
    )


@router.get("/roles")
def list_roles(actor: Current):
    need(actor, "ADMIN")
    return [{"code": role, "label": label} for role, label in ROLE_LABELS.items()]


@router.get("/users")
@router.get("/admin/users")
def list_users(actor: Current, db: Db, paging: Paging):
    need(actor, "ADMIN")
    users = db.scalars(paging.apply(select(User).order_by(User.username))).all()
    user_ids = [user.id for user in users]
    assignments = db.execute(select(UserRole.user_id, UserRole.role_code).where(UserRole.user_id.in_(user_ids))).all()
    grouped = {user.id: [] for user in users}
    for user_id, role in assignments:
        grouped[user_id].append(role)
    visits = dict(db.execute(select(Doctor.user_id, func.count(Encounter.id)).join(Encounter, Encounter.doctor_id == Doctor.id)
        .where(Doctor.user_id.in_(user_ids), Encounter.status.not_in(("COMPLETED", "CANCELLED"))).group_by(Doctor.user_id)).all())
    pending_result = select(Result.id).where(Result.item_id == ServiceItem.id, Result.status == "DRAFT").exists()
    items = dict(db.execute(select(ServiceItem.assigned_to, func.count(ServiceItem.id)).where(
        ServiceItem.assigned_to.in_(user_ids),
        ServiceItem.status.in_(("IN_PROGRESS", "RESULT_DRAFT", "AWAITING_REVIEW"))
        | ((ServiceItem.status == "CONFIRMED") & pending_result),
    ).group_by(ServiceItem.assigned_to)).all())
    return paging.pack([
        {**user_data(user, grouped[user.id]), "pending_visits": visits.get(user.id, 0), "pending_cls": items.get(user.id, 0)}
        for user in users
    ], db.scalar(select(func.count(User.id))))


@router.post("/users", status_code=201)
@router.post("/admin/users", status_code=201)
def create_user(body: CreateUser, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    need(actor, "ADMIN")

    def command():
        roles = set(body.roles)
        validate_roles(db, roles, body.department_id)
        username = body.username.lower()
        require(
            not db.scalar(select(User.id).where(User.username == username)),
            "Tên đăng nhập đã được sử dụng.",
            "USERNAME_EXISTS",
        )
        user = User(
            username=username,
            display_name=body.display_name,
            password_hash=passwords.hash(body.temporary_password),
            must_change_password=True,
            department_id=body.department_id,
        )
        db.add(user)
        db.flush()
        set_roles(db, user, roles)
        result = user_data(user, roles)
        audit(db, request, actor.user.id, "CREATE_USER", "user", user.id, after=result)
        return result

    return once(db, request, actor.user.id, "user:create", key, body, command, credential=True)


@router.patch("/users/{user_id}")
@router.patch("/admin/users/{user_id}")
def edit_user(user_id: int, body: EditUser, request: Request, actor: Current, db: Db):
    need(actor, "ADMIN")
    db.execute(select(func.pg_advisory_xact_lock(ADMIN_LOCK)))
    user = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not user:
        missing("Tài khoản")
    checked_version(user, body.expected_version)
    previous_roles = roles_of(db, user_id)
    roles = set(body.roles) if body.roles is not None else previous_roles
    before = user_data(user, previous_roles)
    if user.active and "ADMIN" in previous_roles and (body.active is False or "ADMIN" not in roles):
        ensure_other_admin(db, user.id)
    department_id = body.department_id if "department_id" in body.model_fields_set else user.department_id
    if body.roles is not None or "department_id" in body.model_fields_set:
        validate_roles(db, roles, department_id)
        user.department_id = department_id
    if body.display_name is not None:
        user.display_name = body.display_name
    if body.active is not None:
        user.active = body.active
    if roles != previous_roles:
        set_roles(db, user, roles)
    if user.active != before["active"] or roles != previous_roles:
        revoke_user_sessions(db, user.id)
    bump(user)
    after = user_data(user, roles)
    audit(
        db,
        request,
        actor.user.id,
        "UPDATE_USER",
        "user",
        user.id,
        before=before,
        after=after,
    )
    db.commit()
    return after


@router.post("/users/{user_id}/reset-password")
@router.post("/admin/users/{user_id}/reset-password")
def reset_password(user_id: int, body: ResetPassword, request: Request, actor: Current, db: Db, key: IdempotencyKey):
    need(actor, "ADMIN")
    user = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not user:
        missing("Tài khoản")

    def command():
        checked_version(user, body.expected_version)
        before = password_change_state(user)
        user.password_hash = passwords.hash(body.temporary_password)
        user.must_change_password = True
        bump(user)
        revoke_user_sessions(db, user.id)
        audit(db, request, actor.user.id, "RESET_PASSWORD", "user", user.id,
              before=before, after=password_change_state(user), reason=body.reason)
        return user_data(user, roles_of(db, user_id))

    return once(db, request, actor.user.id, f"user:reset-password:{user_id}", key, body, command, credential=True)


@router.put("/users/{user_id}/roles")
def edit_roles(user_id: int, body: EditRoles, request: Request, actor: Current, db: Db):
    need(actor, "ADMIN")
    db.execute(select(func.pg_advisory_xact_lock(ADMIN_LOCK)))
    user = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not user:
        missing("Tài khoản")
    checked_version(user, body.expected_version)
    previous = roles_of(db, user_id)
    roles = set(body.roles)
    validate_roles(db, roles, user.department_id)
    if "ADMIN" in previous and "ADMIN" not in roles and user.active:
        ensure_other_admin(db, user.id)
    set_roles(db, user, roles)
    if previous != roles:
        revoke_user_sessions(db, user.id)
    bump(user)
    audit(
        db,
        request,
        actor.user.id,
        "ASSIGN_ROLES",
        "user",
        user.id,
        before={"roles": sorted(previous)},
        after={"roles": sorted(roles)},
    )
    db.commit()
    return user_data(user, roles)
