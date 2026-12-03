from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


def allowed(column: str, *values: str):
    return CheckConstraint(f"{column} IN {values!r}", name=column)


class Key:
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)


class Created:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Mutable(Created):
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.clock_timestamp(),
    )
    version: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")


class Department(Key, Mutable, Base):
    __tablename__ = "departments"
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Room(Key, Mutable, Base):
    __tablename__ = "rooms"
    __table_args__ = (CheckConstraint("consultation_price >= 0", name="price"),)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    consultation_price: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class User(Key, Mutable, Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Role(Base):
    __tablename__ = "roles"
    code: Mapped[str] = mapped_column(String(24), primary_key=True)
    label: Mapped[str] = mapped_column(String(80))


class UserRole(Created, Base):
    __tablename__ = "user_roles"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role_code: Mapped[str] = mapped_column(ForeignKey("roles.code"), primary_key=True)


class Doctor(Key, Mutable, Base):
    __tablename__ = "doctors"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)


class DoctorRoom(Base):
    __tablename__ = "doctor_rooms"
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"), primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"), primary_key=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class LoginSession(Created, Base):
    __tablename__ = "sessions"
    __table_args__ = (CheckConstraint("revoked_at IS NOT NULL OR csrf_hash IS NOT NULL", name="live_csrf"),)
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    csrf_hash: Mapped[str | None] = mapped_column(String(64))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginBucket(Base):
    __tablename__ = "login_buckets"
    scope_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer)
    window_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Patient(Key, Mutable, Base):
    __tablename__ = "patients"
    __table_args__ = (
        allowed("gender", "FEMALE", "MALE", "OTHER", "UNKNOWN"),
        Index("ix_patients_name_dob", "name_key", "dob"),
    )
    code: Mapped[str] = mapped_column(String(32), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(160))
    dob: Mapped[date] = mapped_column(Date)
    gender: Mapped[str] = mapped_column(String(12))
    phone: Mapped[str | None] = mapped_column(String(16), index=True)
    external_id: Mapped[str | None] = mapped_column(String(48), unique=True)
    address: Mapped[str | None] = mapped_column(String(240))
    contact_name: Mapped[str | None] = mapped_column(String(120))
    contact_phone: Mapped[str | None] = mapped_column(String(16))
    contact_relationship: Mapped[str | None] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class QueueCounter(Base):
    __tablename__ = "queue_counters"
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"), primary_key=True)
    queue_date: Mapped[date] = mapped_column(Date, primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer)


class Encounter(Key, Mutable, Base):
    __tablename__ = "encounters"
    __table_args__ = (
        UniqueConstraint("room_id", "queue_date", "queue_no"),
        Index("ix_encounters_doctor_status", "doctor_id", "status"),
        Index(
            "uq_encounters_first_active_room", "patient_id", "room_id", unique=True,
            postgresql_where=text("intake_guard AND first_completed_at IS NULL "
                                  "AND status IN ('RECEIVED','WAITING','IN_EXAM','WAITING_CLS','CLINICAL_DONE')"),
        ),
        allowed(
            "status",
            "RECEIVED",
            "WAITING",
            "IN_EXAM",
            "WAITING_CLS",
            "CLINICAL_DONE",
            "COMPLETED",
            "CANCELLED",
        ),
        CheckConstraint("queue_no > 0", name="queue_no"),
        CheckConstraint(
            "(started_at IS NOT NULL) = (status IN ('IN_EXAM','WAITING_CLS','CLINICAL_DONE','COMPLETED'))",
            name="started_status",
        ),
        CheckConstraint(
            "(clinical_completed_at IS NOT NULL) = (status IN ('CLINICAL_DONE','COMPLETED'))",
            name="clinical_status",
        ),
        CheckConstraint("(completed_at IS NOT NULL) = (status = 'COMPLETED')", name="completed_status"),
    )
    code: Mapped[str] = mapped_column(String(32), unique=True)
    financial_version: Mapped[int] = mapped_column(BigInteger, server_default="1")
    needs_clinical_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    intake_guard: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"))
    queue_date: Mapped[date] = mapped_column(Date, index=True)
    queue_no: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), server_default="RECEIVED")
    reason: Mapped[str] = mapped_column(String(500))
    checked_in_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    clinical_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StatusEvent(Key, Created, Base):
    __tablename__ = "status_history"
    __table_args__ = (allowed("actor_type", "USER", "SYSTEM", "LEGACY"),)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    actor_type: Mapped[str] = mapped_column(String(12), server_default="USER")
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str | None] = mapped_column(String(500))


class MedicalRecord(Key, Mutable, Base):
    __tablename__ = "medical_records"
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), unique=True)


class MedicalVersion(Key, Mutable, Base):
    __tablename__ = "medical_record_versions"
    __table_args__ = (
        UniqueConstraint("record_id", "version_no"),
        allowed("status", "DRAFT", "CONFIRMED", "SUPERSEDED", "DISCARDED"),
        allowed("allergy_status", "UNKNOWN", "NONE_KNOWN", "HAS_ALLERGIES"),
        allowed("disposition", "COMPLETED", "LEFT_EARLY", "REFERRED"),
        Index("uq_record_draft", "record_id", unique=True, postgresql_where=text("status = 'DRAFT'")),
        Index("uq_record_confirmed", "record_id", unique=True, postgresql_where=text("status = 'CONFIRMED'")),
    )
    record_id: Mapped[int] = mapped_column(ForeignKey("medical_records.id"))
    version_no: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    symptoms: Mapped[str] = mapped_column(Text)
    exam_notes: Mapped[str] = mapped_column(Text)
    diagnoses: Mapped[list] = mapped_column(JSONB)
    vitals: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    allergy_status: Mapped[str] = mapped_column(String(20), server_default="UNKNOWN")
    allergy_notes: Mapped[str | None] = mapped_column(String(1000))
    conclusion: Mapped[str] = mapped_column(Text, server_default="")
    disposition: Mapped[str | None] = mapped_column(String(20))
    follow_up: Mapped[str | None] = mapped_column(String(1000))
    no_diagnosis_reason: Mapped[str | None] = mapped_column(String(500))
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("medical_record_versions.id"))
    review_note: Mapped[str | None] = mapped_column(String(1000))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision_reason: Mapped[str | None] = mapped_column(String(500))
    discard_reason: Mapped[str | None] = mapped_column(String(500))


class Medication(Key, Mutable, Base):
    __tablename__ = "medications"
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    strength: Mapped[str] = mapped_column(String(80))
    form: Mapped[str] = mapped_column(String(80))
    dispensing_unit: Mapped[str | None] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Prescription(Key, Mutable, Base):
    __tablename__ = "prescriptions"
    __table_args__ = (
        allowed("status", "DRAFT", "CONFIRMED", "HANDED_OVER", "SUPERSEDED", "CANCELLED", "DISCARDED"),
        UniqueConstraint("encounter_id", "revision_no"),
        Index("uq_prescriptions_draft", "encounter_id", unique=True,
              postgresql_where=text("unique_lifecycle_guard AND status = 'DRAFT'")),
        Index("uq_prescriptions_effective", "encounter_id", unique=True,
              postgresql_where=text("unique_lifecycle_guard AND status IN ('CONFIRMED','HANDED_OVER')")),
    )
    code: Mapped[str] = mapped_column(String(32), unique=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    status: Mapped[str] = mapped_column(String(16))
    unique_lifecycle_guard: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    revision_no: Mapped[int] = mapped_column(Integer)
    replaces_id: Mapped[int | None] = mapped_column(ForeignKey("prescriptions.id"), index=True)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handed_over_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    handed_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    document_snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    reason: Mapped[str | None] = mapped_column(String(500))
    terminal_reason: Mapped[str | None] = mapped_column(String(500))


class PrescriptionLine(Key, Created, Base):
    __tablename__ = "prescription_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("duration_days BETWEEN 1 AND 365", name="duration_days"),
    )
    prescription_id: Mapped[int] = mapped_column(ForeignKey("prescriptions.id"), index=True)
    medication_id: Mapped[int] = mapped_column(ForeignKey("medications.id"))
    medication_name: Mapped[str] = mapped_column(String(120))
    strength: Mapped[str] = mapped_column(String(80))
    form: Mapped[str | None] = mapped_column(String(80))
    dispensing_unit: Mapped[str | None] = mapped_column(String(40))
    dose: Mapped[str] = mapped_column(String(100))
    route: Mapped[str] = mapped_column(String(100))
    frequency: Mapped[str] = mapped_column(String(100))
    duration: Mapped[str] = mapped_column(String(100))
    duration_days: Mapped[int | None] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    instructions: Mapped[str] = mapped_column(String(500))
    line_note: Mapped[str | None] = mapped_column(String(500))


class Service(Key, Mutable, Base):
    __tablename__ = "services"
    __table_args__ = (
        allowed("kind", "LAB", "IMAGING", "OTHER"),
        allowed("result_kind", "ANY", "TEXT", "NUMERIC", "FILE"),
        CheckConstraint("current_price >= 0", name="price"),
    )
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"), index=True)
    kind: Mapped[str] = mapped_column(String(12))
    result_kind: Mapped[str] = mapped_column(String(12), server_default="ANY")
    default_unit: Mapped[str | None] = mapped_column(String(40))
    current_price: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class ServiceOrder(Key, Mutable, Base):
    __tablename__ = "service_orders"
    code: Mapped[str] = mapped_column(String(32), unique=True)
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    ordered_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    notes: Mapped[str] = mapped_column(String(1000))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_date: Mapped[date | None] = mapped_column(Date, index=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ServiceItem(Key, Mutable, Base):
    __tablename__ = "service_order_items"
    __table_args__ = (
        Index("uq_service_order_item_service", "order_id", "service_id", unique=True,
              postgresql_where=text("unique_service_guard")),
        allowed(
            "status",
            "DRAFT",
            "PENDING",
            "NEEDS_INFO",
            "IN_PROGRESS",
            "RESULT_DRAFT",
            "AWAITING_REVIEW",
            "CONFIRMED",
            "CANCELLED",
        ),
    )
    order_id: Mapped[int] = mapped_column(ForeignKey("service_orders.id"), index=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"), index=True)
    unique_service_guard: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    repeat_reason: Mapped[str | None] = mapped_column(String(500))
    service_name_snapshot: Mapped[str | None] = mapped_column(String(120))
    result_kind_snapshot: Mapped[str | None] = mapped_column(String(12))
    unit_snapshot: Mapped[str | None] = mapped_column(String(40))
    department_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str] = mapped_column(String(1000))
    supplement_reason: Mapped[str | None] = mapped_column(String(500))


class Result(Key, Mutable, Base):
    __tablename__ = "service_results"
    __table_args__ = (
        UniqueConstraint("item_id", "version_no"),
        allowed("status", "DRAFT", "CONFIRMED", "SUPERSEDED", "WITHDRAWN", "DISCARDED"),
        Index("uq_result_draft", "item_id", unique=True, postgresql_where=text("status = 'DRAFT'")),
        Index("uq_result_confirmed", "item_id", unique=True, postgresql_where=text("status = 'CONFIRMED'")),
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("service_order_items.id"))
    version_no: Mapped[int] = mapped_column(Integer)
    text_value: Mapped[str] = mapped_column(Text, server_default="")
    interpretation: Mapped[str] = mapped_column(Text, server_default="")
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    unit: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision_reason: Mapped[str | None] = mapped_column(String(500))
    withdrawal_reason: Mapped[str | None] = mapped_column(String(500))
    return_reason: Mapped[str | None] = mapped_column(String(500))
    discard_reason: Mapped[str | None] = mapped_column(String(500))
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("service_results.id"))


class Attachment(Key, Created, Base):
    __tablename__ = "result_attachments"
    result_id: Mapped[int] = mapped_column(ForeignKey("service_results.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(32), unique=True)
    file_name: Mapped[str] = mapped_column(String(180))
    mime_type: Mapped[str] = mapped_column(String(40))
    size_bytes: Mapped[int] = mapped_column(Integer)
    checksum: Mapped[str] = mapped_column(String(64))
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MedicalResultRef(Base):
    __tablename__ = "medical_record_result_refs"
    record_version_id: Mapped[int] = mapped_column(ForeignKey("medical_record_versions.id"), primary_key=True)
    result_version_id: Mapped[int] = mapped_column(ForeignKey("service_results.id"), primary_key=True, index=True)


class ClinicalReviewTask(Key, Created, Base):
    __tablename__ = "clinical_review_tasks"
    __table_args__ = (
        allowed("status", "OPEN", "RESOLVED", "SUPERSEDED"),
        Index("uq_clinical_review_item", "encounter_id", "item_id", unique=True,
              postgresql_where=text("item_id IS NOT NULL AND status = 'OPEN'")),
        Index("uq_clinical_review_cause", "encounter_id", "cause_type", unique=True,
              postgresql_where=text("item_id IS NULL AND status = 'OPEN'")),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("service_order_items.id"))
    cause_type: Mapped[str] = mapped_column(String(32))
    target_result_id: Mapped[int | None] = mapped_column(ForeignKey("service_results.id"))
    status: Mapped[str] = mapped_column(String(16), server_default="OPEN")
    opened_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(String(500))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(String(1000))


class Charge(Key, Mutable, Base):
    __tablename__ = "charges"
    __table_args__ = (
        allowed("status", "ACTIVE", "CANCELLED"),
        allowed("source_kind", "CONSULTATION", "CLS"),
        CheckConstraint("unit_price >= 0 AND quantity > 0", name="amount"),
        CheckConstraint("(source_kind = 'CLS') = (service_item_id IS NOT NULL)", name="source"),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    source_event_id: Mapped[str] = mapped_column(String(80), unique=True)
    source_kind: Mapped[str] = mapped_column(String(16))
    service_item_id: Mapped[int | None] = mapped_column(ForeignKey("service_order_items.id"), unique=True)
    description: Mapped[str] = mapped_column(String(140))
    original_unit_price: Mapped[int] = mapped_column(BigInteger)
    unit_price: Mapped[int] = mapped_column(BigInteger)
    quantity: Mapped[int] = mapped_column(Integer, server_default="1")
    status: Mapped[str] = mapped_column(String(12), server_default="ACTIVE")
    reason: Mapped[str | None] = mapped_column(String(500))


class Payment(Key, Created, Base):
    __tablename__ = "payments"
    __table_args__ = (
        allowed("method", "CASH", "TRANSFER"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint("(request_key IS NULL) = (document_snapshot IS NULL)", name="snapshot_pair"),
        Index("ix_payments_transfer_reference", "reference_key", postgresql_where=text("method = 'TRANSFER'")),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str] = mapped_column(String(12))
    cashier_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    reference: Mapped[str | None] = mapped_column(String(120))
    reference_key: Mapped[str | None] = mapped_column(String(240))
    override_reason: Mapped[str | None] = mapped_column(String(1000))
    request_key: Mapped[str | None] = mapped_column(String(128))
    document_snapshot: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class Reconciliation(Key, Mutable, Base):
    __tablename__ = "reconciliation_issues"
    __table_args__ = (
        allowed("status", "OPEN", "RESOLVED"),
        allowed("kind", "FEE_ERROR", "SERVICE_CANCEL", "RECEIPT_ERROR", "REFUND_ERROR", "CORRECTION_ERROR",
                "ENCOUNTER_CANCEL", "OTHER"),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24), server_default="OTHER")
    charge_id: Mapped[int | None] = mapped_column(ForeignKey("charges.id"))
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    service_item_id: Mapped[int | None] = mapped_column(ForeignKey("service_order_items.id"))
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(12), server_default="OPEN")
    opened_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(String(500))


class ChargeAdjustment(Key, Created, Base):
    __tablename__ = "charge_adjustments"
    __table_args__ = (
        CheckConstraint("delta_amount <> 0 AND delta_amount BETWEEN -1000000000000 AND 1000000000000", name="delta"),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("reconciliation_issues.id"), index=True)
    charge_id: Mapped[int] = mapped_column(ForeignKey("charges.id"), index=True)
    delta_amount: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(500))
    approved_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reverses_adjustment_id: Mapped[int | None] = mapped_column(ForeignKey("charge_adjustments.id"), index=True)


class Refund(Key, Created, Base):
    __tablename__ = "refunds"
    __table_args__ = (
        allowed("method", "CASH", "TRANSFER"),
        CheckConstraint("amount BETWEEN 1 AND 1000000000000", name="amount"),
        CheckConstraint("method <> 'TRANSFER' OR reference_key IS NOT NULL", name="transfer_reference"),
        Index("ix_refunds_transfer_reference", "reference_key", postgresql_where=text("method = 'TRANSFER'")),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("reconciliation_issues.id"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str] = mapped_column(String(12))
    reference: Mapped[str | None] = mapped_column(String(120))
    reference_key: Mapped[str | None] = mapped_column(String(240))
    override_reason: Mapped[str | None] = mapped_column(String(1000))
    reason: Mapped[str] = mapped_column(String(1000))
    recorded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    document_snapshot: Mapped[dict] = mapped_column(JSONB)


class PaymentCorrection(Key, Created, Base):
    __tablename__ = "payment_corrections"
    __table_args__ = (
        allowed("target_type", "PAYMENT", "REFUND", "CORRECTION"),
        CheckConstraint("amount BETWEEN 1 AND 1000000000000", name="amount"),
        CheckConstraint("delta_amount IN (amount, -amount)", name="delta"),
        Index("ix_payment_corrections_target", "target_type", "target_id"),
    )
    encounter_id: Mapped[int] = mapped_column(ForeignKey("encounters.id"), index=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("reconciliation_issues.id"), index=True)
    root_payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    target_type: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[int] = mapped_column(BigInteger)
    amount: Mapped[int] = mapped_column(BigInteger)
    delta_amount: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(1000))
    evidence_note: Mapped[str] = mapped_column(String(1000))
    approved_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    document_snapshot: Mapped[dict] = mapped_column(JSONB)


class AuditLog(Key, Created, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_target", "target_type", "target_id"),)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    encounter_id: Mapped[int | None] = mapped_column(ForeignKey("encounters.id"), index=True)
    target_type: Mapped[str] = mapped_column(String(24))
    target_id: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(40))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str] = mapped_column(String(36))


class Idempotency(Created, Base):
    __tablename__ = "idempotency_requests"
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    operation: Mapped[str] = mapped_column(String(80), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict | None] = mapped_column(JSONB)
    response_status: Mapped[int | None] = mapped_column(SmallInteger)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalyticsDay(Base):
    __tablename__ = "analytics_dirty_days"
    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)


class Dataset(Base):
    __tablename__ = "analytics_dataset"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    source_id: Mapped[str] = mapped_column(String(36), unique=True)
