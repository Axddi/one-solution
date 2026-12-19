"""SQLAlchemy mappings for the marketplace database."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID, uuid4

from geoalchemy2 import Geography
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    Sequence,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[type[str], type[Text]]] = {str: Text}


class Created:
    __tablename__: str
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Mutable(Created):
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


job_number_sequence = Sequence("job_number_seq", metadata=Base.metadata)


class User(Mutable, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("phone", name="uq_users_phone"),
        CheckConstraint("phone~'^\\+[1-9][0-9]{7,14}$'", name="ck_users_phone_range"),
        CheckConstraint("language IN ('en', 'hi')", name="ck_users_language"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_users_status"),
    )
    phone: Mapped[str]
    name: Mapped[str] = mapped_column(server_default=text("''"))
    email: Mapped[str | None]
    language: Mapped[str] = mapped_column(server_default=text("'en'"))
    status: Mapped[str] = mapped_column(server_default=text("'active'"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Role(Mutable, Base):
    __tablename__ = "roles"
    __table_args__ = (
        UniqueConstraint("name", name="uq_roles_name"),
        CheckConstraint("name IN ('customer', 'technician', 'admin_super', 'admin_dispatcher', 'admin_support')", name="ck_roles_name"),
    )
    name: Mapped[str]


class UserRole(Mutable, Base):
    __tablename__ = "user_roles"
    __table_args__ = (
        Index("ix_user_roles_user_id", "user_id"),
        CheckConstraint("status IN ('active', 'pending', 'revoked')", name="ck_user_roles_status"),
        UniqueConstraint("user_id", "role_id", name="uq_user_roles_user_id_role_id"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_user_roles_user_id", ondelete="RESTRICT"))
    role_id: Mapped[UUID] = mapped_column(ForeignKey("roles.id", name="fk_user_roles_role_id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(server_default=text("'pending'"))
    granted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_user_roles_granted_by", ondelete="RESTRICT"))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class Device(Mutable, Base):
    __tablename__ = "devices"
    __table_args__ = (
        Index("ix_devices_user_id", "user_id"),
        CheckConstraint("platform IN ('android', 'ios', 'other')", name="ck_devices_platform"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_devices_user_id", ondelete="RESTRICT"))
    platform: Mapped[str]
    app_version: Mapped[str | None]
    fcm_token: Mapped[str | None]
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class OtpChallenge(Mutable, Base):
    __tablename__ = "otp_challenges"
    __table_args__ = (
        CheckConstraint("purpose IN ('login')", name="ck_otp_challenges_purpose"),
        Index("ix_otp_challenges_expires_at", "expires_at"),
        CheckConstraint("attempts>=0", name="ck_otp_challenges_attempts_range"),
        Index("ix_otp_challenges_phone_created_at", "phone", "created_at"),
        Index("ix_otp_challenges_ip_created_at", "ip", "created_at"),
    )
    phone: Mapped[str]
    code_hash: Mapped[str]
    is_demo: Mapped[bool] = mapped_column(server_default=text("false"))
    purpose: Mapped[str] = mapped_column(server_default=text("'login'"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str] = mapped_column(INET)
    device_id: Mapped[UUID]


class RefreshToken(Mutable, Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_user_id", "user_id"),
        Index("ix_refresh_tokens_device_id", "device_id"),
        UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
        Index("ix_refresh_tokens_expires_at", "expires_at"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_refresh_tokens_user_id", ondelete="RESTRICT"))
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id", name="fk_refresh_tokens_device_id", ondelete="RESTRICT"))
    token_hash: Mapped[str]
    is_demo: Mapped[bool] = mapped_column(server_default=text("false"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_id: Mapped[UUID | None] = mapped_column(ForeignKey("refresh_tokens.id", name="fk_refresh_tokens_replaced_by_id", ondelete="RESTRICT"))


class AuditLog(Created, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_entity_type_entity_id_created_at", "entity_type", "entity_id", "created_at"),
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_audit_logs_actor_user_id", ondelete="RESTRICT"))
    actor_role: Mapped[str | None]
    action: Mapped[str]
    entity_type: Mapped[str]
    entity_id: Mapped[UUID]
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(INET)


class ServiceCategory(Mutable, Base):
    __tablename__ = "service_categories"
    __table_args__ = (
        UniqueConstraint("name_en", name="uq_service_categories_name_en"),
        CheckConstraint("default_commission_bps BETWEEN 0 AND 10000", name="ck_service_categories_default_commission_bps"),
    )
    name_en: Mapped[str]
    name_hi: Mapped[str]
    icon: Mapped[str | None]
    sort_order: Mapped[int] = mapped_column(server_default=text("0"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    default_commission_bps: Mapped[int | None]


class Service(Mutable, Base):
    __tablename__ = "services"
    __table_args__ = (
        Index("ix_services_category_id", "category_id"),
        UniqueConstraint("category_id", "name_en", name="uq_services_category_id_name_en"),
        UniqueConstraint("id", "category_id", name="uq_services_id_category_id"),
    )
    category_id: Mapped[UUID] = mapped_column(ForeignKey("service_categories.id", name="fk_services_category_id", ondelete="RESTRICT"))
    name_en: Mapped[str]
    name_hi: Mapped[str]
    description: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class ServicePrice(Mutable, Base):
    __tablename__ = "service_prices"
    __table_args__ = (
        CheckConstraint("price_paise >= 0", name="ck_service_prices_price_paise"),
        CheckConstraint("visit_fee_paise >= 0", name="ck_service_prices_visit_fee_paise"),
        UniqueConstraint("service_id", "effective_from", name="uq_service_prices_service_id_effective_from"),
        Index("uq_service_prices_current", "service_id", unique=True,
              postgresql_where=text("effective_to IS NULL")),
        CheckConstraint("effective_to IS NULL OR effective_to > effective_from", name="ck_service_prices_price_period"),
    )
    service_id: Mapped[UUID] = mapped_column(ForeignKey("services.id", name="fk_service_prices_service_id", ondelete="RESTRICT"))
    price_paise: Mapped[int] = mapped_column(BigInteger)
    visit_fee_paise: Mapped[int] = mapped_column(BigInteger)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ServiceArea(Mutable, Base):
    __tablename__ = "service_areas"
    __table_args__ = (
        UniqueConstraint("name", name="uq_service_areas_name"),
        Index("ix_service_areas_boundary", "boundary", postgresql_using="gist"),
    )
    name: Mapped[str]
    boundary: Mapped[WKBElement] = mapped_column(Geography("POLYGON", srid=4326, spatial_index=False))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class Address(Mutable, Base):
    __tablename__ = "addresses"
    __table_args__ = (
        Index("ix_addresses_user_id", "user_id"),
        Index("ix_addresses_location", "location", postgresql_using="gist"),
        UniqueConstraint("id", "user_id", name="uq_addresses_id_user_id"),
        Index("addresses_default", "user_id", unique=True, postgresql_where=text("is_default AND deleted_at IS NULL")),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_addresses_user_id", ondelete="RESTRICT"))
    label: Mapped[str]
    line1: Mapped[str]
    line2: Mapped[str | None]
    landmark: Mapped[str | None]
    city: Mapped[str]
    pincode: Mapped[str]
    location: Mapped[WKBElement] = mapped_column(Geography("POINT", srid=4326, spatial_index=False))
    is_default: Mapped[bool] = mapped_column(server_default=text("false"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerProfile(Mutable, Base):
    __tablename__ = "customer_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_customer_profiles_user_id"),
        ForeignKeyConstraint(["default_address_id","user_id"], ["addresses.id","addresses.user_id"], name="fk_customer_profiles_default_address_id", ondelete="RESTRICT"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_customer_profiles_user_id", ondelete="RESTRICT"))
    default_address_id: Mapped[UUID | None]
    notes: Mapped[str | None]


class TechnicianProfile(Mutable, Base):
    __tablename__ = "technician_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_technician_profiles_user_id"),
        CheckConstraint("status IN ('onboarding', 'pending_approval', 'active', 'suspended', 'rejected')", name="ck_technician_profiles_status"),
        Index("ix_technician_profiles_current_location", "current_location", postgresql_using="gist"),
        CheckConstraint("rating_avg>=0 AND rating_avg<=5", name="ck_technician_profiles_rating_avg_range"),
        CheckConstraint("rating_count>=0", name="ck_technician_profiles_rating_count_range"),
        CheckConstraint("commission_bps_override BETWEEN 0 AND 10000", name="ck_technician_profiles_commission_bps_override"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_technician_profiles_user_id", ondelete="RESTRICT"))
    release_count: Mapped[int] = mapped_column(server_default=text("0"))
    display_name: Mapped[str]
    photo_url: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=text("'onboarding'"))
    is_online: Mapped[bool] = mapped_column(server_default=text("false"))
    current_location: Mapped[WKBElement | None] = mapped_column(Geography("POINT", srid=4326, spatial_index=False))
    last_location_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rating_avg: Mapped[Decimal] = mapped_column(Numeric(12, 3), server_default=text("0"))
    rating_count: Mapped[int] = mapped_column(server_default=text("0"))
    commission_bps_override: Mapped[int | None]
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_technician_profiles_approved_by", ondelete="RESTRICT"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None]


class TechnicianSkill(Mutable, Base):
    __tablename__ = "technician_skills"
    __table_args__ = (
        Index("ix_technician_skills_category_id", "category_id"),
        UniqueConstraint("technician_id", "category_id", name="uq_technician_skills_technician_id_category_id"),
    )
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_technician_skills_technician_id", ondelete="RESTRICT"))
    category_id: Mapped[UUID] = mapped_column(ForeignKey("service_categories.id", name="fk_technician_skills_category_id", ondelete="RESTRICT"))
    verified: Mapped[bool] = mapped_column(server_default=text("false"))


class TechnicianDocument(Mutable, Base):
    __tablename__ = "technician_documents"
    __table_args__ = (
        Index("ix_technician_documents_technician_id", "technician_id"),
        CheckConstraint("type IN ('aadhaar', 'pan', 'photo', 'certificate', 'other')", name="ck_technician_documents_type"),
        CheckConstraint("status IN ('pending', 'verified', 'rejected')", name="ck_technician_documents_status"),
        CheckConstraint("id_last_four IS NULL OR id_last_four ~ '^[0-9]{4}$'", name="ck_technician_documents_document_last_four"),
        CheckConstraint("storage_key <> '' AND storage_key !~ '[:/][/]' AND storage_key NOT LIKE '/%'", name="ck_technician_documents_document_private_key"),
    )
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_technician_documents_technician_id", ondelete="RESTRICT"))
    type: Mapped[str]
    storage_key: Mapped[str]
    id_last_four: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=text("'pending'"))
    reviewed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_technician_documents_reviewed_by", ondelete="RESTRICT"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Mutable, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
        UniqueConstraint("job_number", name="uq_jobs_job_number"),
        Index("ix_jobs_customer_id", "customer_id"),
        Index("ix_jobs_category_id", "category_id"),
        Index("ix_jobs_service_id", "service_id"),
        CheckConstraint("source IN ('app', 'phone', 'whatsapp', 'walk_in')", name="ck_jobs_source"),
        CheckConstraint("status IN ('requested', 'awaiting_assignment', 'offered', 'assigned', 'en_route', 'arrived', 'in_progress', 'awaiting_customer_approval', 'work_done', 'closed_visit_only', 'completed', 'cancelled')", name="ck_jobs_status"),
        CheckConstraint("visit_fee_paise >= 0", name="ck_jobs_visit_fee_paise"),
        CheckConstraint("quoted_amount_paise >= 0", name="ck_jobs_quoted_amount_paise"),
        CheckConstraint("extra_charges_total_paise >= 0", name="ck_jobs_extra_charges_total_paise"),
        CheckConstraint("discount_paise >= 0", name="ck_jobs_discount_paise"),
        CheckConstraint("final_amount_paise >= 0", name="ck_jobs_final_amount_paise"),
        CheckConstraint("commission_bps_applied BETWEEN 0 AND 10000", name="ck_jobs_commission_bps_applied"),
        CheckConstraint("commission_amount_paise >= 0", name="ck_jobs_commission_amount_paise"),
        CheckConstraint("booking_fee_paise >= 0", name="ck_jobs_booking_fee_paise"),
        CheckConstraint("commission_rule_applied IS NULL OR commission_rule_applied IN ('technician_override', 'new_technician', 'category', 'global')", name="ck_jobs_commission_rule_applied"),
        CheckConstraint("technician_earning_paise >= 0", name="ck_jobs_technician_earning_paise"),
        CheckConstraint("payment_method IN ('cash', 'online')", name="ck_jobs_payment_method"),
        CheckConstraint("payment_status IN ('unpaid', 'partial', 'paid', 'refunded')", name="ck_jobs_payment_status"),
        ForeignKeyConstraint(["address_id","customer_id"], ["addresses.id","addresses.user_id"], name="fk_jobs_address_id", ondelete="RESTRICT"),
        ForeignKeyConstraint(["service_id","category_id"], ["services.id","services.category_id"], name="fk_jobs_service_id", ondelete="RESTRICT"),
        Index("ix_jobs_assigned_technician_id_status", "assigned_technician_id", "status"),
        Index("ix_jobs_status_scheduled_for", "status", "scheduled_for"),
        Index("jobs_busy_technician", "assigned_technician_id", unique=True, postgresql_where=text("status IN ('assigned', 'en_route', 'arrived', 'in_progress', 'awaiting_customer_approval', 'work_done')")),
    )
    job_number: Mapped[str]
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_jobs_customer_id", ondelete="RESTRICT"))
    address_id: Mapped[UUID]
    address_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    category_id: Mapped[UUID] = mapped_column(ForeignKey("service_categories.id", name="fk_jobs_category_id", ondelete="RESTRICT"))
    service_id: Mapped[UUID]
    problem_notes: Mapped[str | None]
    source: Mapped[str]
    created_by_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_jobs_created_by_user_id", ondelete="RESTRICT"))
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(server_default=text("'requested'"))
    assigned_technician_id: Mapped[UUID | None] = mapped_column(ForeignKey("technician_profiles.id", name="fk_jobs_assigned_technician_id", ondelete="RESTRICT"))
    visit_fee_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    quoted_amount_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    extra_charges_total_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    discount_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    final_amount_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    booking_fee_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    commission_rule_applied: Mapped[str | None]
    commission_bps_applied: Mapped[int | None]
    commission_amount_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    technician_earning_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    payment_method: Mapped[str]
    payment_status: Mapped[str] = mapped_column(server_default=text("'unpaid'"))
    start_approved_via: Mapped[str | None]
    job_start_otp_hash: Mapped[str | None]
    warranty_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None]
    cancelled_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_jobs_cancelled_by", ondelete="RESTRICT"))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    en_route_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stuck_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    work_done_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manual_dispatch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    work_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_visit_only_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pending_outcome: Mapped[str | None]
    cancellation_fee_paise: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TechnicianLocationPing(Mutable, Base):
    __tablename__ = "technician_location_pings"
    __table_args__ = (
        Index("ix_pings_recorded_at", "recorded_at"),
        Index("ix_technician_location_pings_location", "location", postgresql_using="gist"),
        CheckConstraint("accuracy_m>=0", name="ck_technician_location_pings_accuracy_m_range"),
        Index("ix_technician_location_pings_technician_id_recorded_at", "technician_id", text("recorded_at DESC")),
    )
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_technician_location_pings_technician_id", ondelete="RESTRICT"))
    location: Mapped[WKBElement] = mapped_column(Geography("POINT", srid=4326, spatial_index=False))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), primary_key=True)
    accuracy_m: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    job_id: Mapped[UUID | None] = mapped_column(ForeignKey("jobs.id", name="fk_technician_location_pings_job_id", ondelete="RESTRICT"))


class JobStatusEvent(Created, Base):
    __tablename__ = "job_status_events"
    __table_args__ = (
        CheckConstraint("from_status IN ('requested', 'awaiting_assignment', 'offered', 'assigned', 'en_route', 'arrived', 'in_progress', 'awaiting_customer_approval', 'work_done', 'closed_visit_only', 'completed', 'cancelled')", name="ck_job_status_events_from_status"),
        CheckConstraint("to_status IN ('requested', 'awaiting_assignment', 'offered', 'assigned', 'en_route', 'arrived', 'in_progress', 'awaiting_customer_approval', 'work_done', 'closed_visit_only', 'completed', 'cancelled')", name="ck_job_status_events_to_status"),
        Index("ix_job_status_events_location", "location", postgresql_using="gist"),
        Index("ix_job_status_events_job_id_created_at", "job_id", "created_at"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_job_status_events_job_id", ondelete="RESTRICT"))
    from_status: Mapped[str | None]
    to_status: Mapped[str]
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_job_status_events_actor_user_id", ondelete="RESTRICT"))
    note: Mapped[str | None]
    location: Mapped[WKBElement | None] = mapped_column(Geography("POINT", srid=4326, spatial_index=False))


class JobDispatchOffer(Mutable, Base):
    __tablename__ = "job_dispatch_offers"
    __table_args__ = (
        Index("ix_offers_open_expires_at", "expires_at", postgresql_where=text("response IS NULL")),
        CheckConstraint("response IN ('accepted', 'rejected', 'expired', 'withdrawn')", name="ck_job_dispatch_offers_response"),
        CheckConstraint("distance_m>=0", name="ck_job_dispatch_offers_distance_m_range"),
        CheckConstraint("rank>0", name="ck_job_dispatch_offers_rank_range"),
        Index("ix_job_dispatch_offers_technician_id_expires_at", "technician_id", "expires_at"),
        Index("ix_job_dispatch_offers_job_id_offered_at", "job_id", "offered_at"),
        Index("jobs_open_offer", "job_id", unique=True, postgresql_where=text("response IS NULL")),
        CheckConstraint("expires_at > offered_at", name="ck_job_dispatch_offers_offer_window"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_job_dispatch_offers_job_id", ondelete="RESTRICT"))
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_job_dispatch_offers_technician_id", ondelete="RESTRICT"))
    offered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response: Mapped[str | None]
    distance_m: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    rank: Mapped[int]


class JobItem(Mutable, Base):
    __tablename__ = "job_items"
    __table_args__ = (
        Index("ix_job_items_job_id", "job_id"),
        CheckConstraint("type IN ('labour', 'part', 'extra_charge')", name="ck_job_items_type"),
        CheckConstraint("qty>0", name="ck_job_items_qty_range"),
        CheckConstraint("unit_price_paise >= 0", name="ck_job_items_unit_price_paise"),
        CheckConstraint("status IN ('proposed', 'approved', 'rejected')", name="ck_job_items_status"),
        CheckConstraint("status <> 'approved' OR approved_by_customer_at IS NOT NULL OR (approved_via IS NOT DISTINCT FROM 'admin_override' AND decided_by IS NOT NULL AND length(trim(decision_note)) >= 10 AND decision_note IS NOT NULL)", name="ck_job_items_item_customer_approval"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_job_items_job_id", ondelete="RESTRICT"))
    type: Mapped[str]
    description: Mapped[str]
    qty: Mapped[int]
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(server_default=text("'proposed'"))
    proposed_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_job_items_proposed_by", ondelete="RESTRICT"))
    approved_via: Mapped[str | None]
    decision_note: Mapped[str | None]
    decided_by: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'))
    approved_by_customer_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobPhoto(Mutable, Base):
    __tablename__ = "job_photos"
    __table_args__ = (
        Index("ix_job_photos_job_id", "job_id"),
        CheckConstraint("kind IN ('before', 'after', 'issue')", name="ck_job_photos_kind"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_job_photos_job_id", ondelete="RESTRICT"))
    kind: Mapped[str]
    storage_key: Mapped[str]
    taken_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_job_photos_taken_by", ondelete="RESTRICT"))


class Review(Mutable, Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_reviews_job_id"),
        Index("ix_reviews_technician_id", "technician_id"),
        CheckConstraint("rating>=1 AND rating<=5", name="ck_reviews_rating_range"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_reviews_job_id", ondelete="RESTRICT"))
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_reviews_customer_id", ondelete="RESTRICT"))
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_reviews_technician_id", ondelete="RESTRICT"))
    rating: Mapped[int]
    comment: Mapped[str | None]


class Complaint(Mutable, Base):
    __tablename__ = "complaints"
    __table_args__ = (
        Index("ix_complaints_job_id", "job_id"),
        CheckConstraint("status IN ('open', 'in_progress', 'resolved', 'rejected')", name="ck_complaints_status"),
        CheckConstraint("refund_paise >= 0", name="ck_complaints_refund_paise"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_complaints_job_id", ondelete="RESTRICT"))
    raised_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_complaints_raised_by", ondelete="RESTRICT"))
    type: Mapped[str]
    description: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'open'"))
    resolved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_complaints_resolved_by", ondelete="RESTRICT"))
    resolution_note: Mapped[str | None]
    refund_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class Payment(Mutable, Base):
    __tablename__ = "payments"
    __table_args__ = (
        Index("ix_payments_job_id", "job_id"),
        CheckConstraint("method IN ('cash', 'online')", name="ck_payments_method"),
        CheckConstraint("provider IN ('razorpay', 'cash')", name="ck_payments_provider"),
        CheckConstraint("amount_paise>0", name="ck_payments_amount_paise_range"),
        CheckConstraint("status IN ('created', 'pending', 'captured', 'failed', 'refunded')", name="ck_payments_status"),
        UniqueConstraint("provider_order_id", name="uq_payments_provider_order_id"),
        UniqueConstraint("provider_payment_id", name="uq_payments_provider_payment_id"),
        UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
        CheckConstraint("(method = 'cash' AND provider = 'cash') OR (method = 'online' AND provider = 'razorpay' AND collected_by_technician_id IS NULL)", name="ck_payments_payment_provider"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_payments_job_id", ondelete="RESTRICT"))
    method: Mapped[str]
    provider: Mapped[str]
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(server_default=text("'created'"))
    provider_order_id: Mapped[str | None]
    provider_payment_id: Mapped[str | None]
    idempotency_key: Mapped[str]
    collected_by_technician_id: Mapped[UUID | None] = mapped_column(ForeignKey("technician_profiles.id", name="fk_payments_collected_by_technician_id", ondelete="RESTRICT"))
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class PaymentRefund(Created, Base):
    __tablename__ = "payment_refunds"
    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="ck_payment_refunds_amount_paise"),
        CheckConstraint("booking_fee_paise >= 0 AND booking_fee_paise <= amount_paise", name="ck_payment_refunds_booking_fee_paise"),
        UniqueConstraint("payment_id", "reference", name="uq_payment_refunds_payment_reference"),
    )
    payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("payments.id", name="fk_payment_refunds_payment_id", ondelete="RESTRICT")
    )
    recorded_by: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", name="fk_payment_refunds_recorded_by", ondelete="RESTRICT")
    )
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    booking_fee_paise: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    reference: Mapped[str]


class PaymentWebhookEvent(Mutable, Base):
    __tablename__ = "payment_webhook_events"
    __table_args__ = (
        CheckConstraint("provider IN ('razorpay')", name="ck_payment_webhook_events_provider"),
        UniqueConstraint("event_id", name="uq_payment_webhook_events_event_id"),
    )
    provider: Mapped[str]
    event_id: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WalletAccount(Mutable, Base):
    __tablename__ = "wallet_accounts"
    __table_args__ = (
        CheckConstraint("owner_type IN ('platform', 'technician')", name="ck_wallet_accounts_owner_type"),
        UniqueConstraint("owner_id", name="uq_wallet_accounts_owner_id"),
        CheckConstraint("currency IN ('INR')", name="ck_wallet_accounts_currency"),
        CheckConstraint("(owner_type = 'platform' AND owner_id IS NULL) OR (owner_type = 'technician' AND owner_id IS NOT NULL)", name="ck_wallet_accounts_wallet_owner"),
        Index("wallet_platform", "owner_type", unique=True, postgresql_where=text("owner_type = 'platform'")),
    )
    owner_type: Mapped[str]
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("technician_profiles.id", name="fk_wallet_accounts_owner_id", ondelete="RESTRICT"))
    currency: Mapped[str] = mapped_column(server_default=text("'INR'"))


class Payout(Mutable, Base):
    __tablename__ = "payouts"
    __table_args__ = (
        Index("ix_payouts_technician_id", "technician_id"),
        CheckConstraint("amount_paise>0", name="ck_payouts_amount_paise_range"),
        CheckConstraint("method IN ('bank', 'upi', 'cash')", name="ck_payouts_method"),
        UniqueConstraint("reference", name="uq_payouts_reference"),
        CheckConstraint("status IN ('requested', 'approved', 'paid', 'failed')", name="ck_payouts_status"),
        CheckConstraint("period_start <= period_end", name="ck_payouts_payout_period"),
    )
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", name="fk_payouts_technician_id", ondelete="RESTRICT"))
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str]
    reference: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=text("'requested'"))
    period_start: Mapped[date]
    period_end: Mapped[date]
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_payouts_approved_by", ondelete="RESTRICT"))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LedgerTransaction(Created, Base):
    __tablename__ = "ledger_transactions"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_ledger_transactions_reference"),
    )
    reference: Mapped[str]


class LedgerEntry(Created, Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        Index("ix_ledger_entries_transaction_id", "transaction_id"),
        Index("ix_ledger_entries_account_id", "account_id"),
        Index("ix_ledger_entries_job_id", "job_id"),
        CheckConstraint("direction IN ('debit', 'credit')", name="ck_ledger_entries_direction"),
        CheckConstraint("amount_paise>0", name="ck_ledger_entries_amount_paise_range"),
        CheckConstraint("entry_type IN ('job_earning', 'commission', 'cash_collected', 'cash_settlement', 'payout', 'refund', 'adjustment', 'penalty', 'bonus')", name="ck_ledger_entries_entry_type"),
    )
    transaction_id: Mapped[UUID] = mapped_column(ForeignKey("ledger_transactions.id", name="fk_ledger_entries_transaction_id", ondelete="RESTRICT"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("wallet_accounts.id", name="fk_ledger_entries_account_id", ondelete="RESTRICT"))
    job_id: Mapped[UUID | None] = mapped_column(ForeignKey("jobs.id", name="fk_ledger_entries_job_id", ondelete="RESTRICT"))
    payment_id: Mapped[UUID | None] = mapped_column(ForeignKey("payments.id", name="fk_ledger_entries_payment_id", ondelete="RESTRICT"))
    payout_id: Mapped[UUID | None] = mapped_column(ForeignKey("payouts.id", name="fk_ledger_entries_payout_id", ondelete="RESTRICT"))
    direction: Mapped[str]
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    entry_type: Mapped[str]
    reference: Mapped[str]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", name="fk_ledger_entries_created_by", ondelete="RESTRICT"))


class Coupon(Mutable, Base):
    __tablename__ = "coupons"
    __table_args__ = (
        UniqueConstraint("code", name="uq_coupons_code"),
        CheckConstraint("discount_paise >= 0", name="ck_coupons_discount_paise"),
    )
    code: Mapped[str]
    discount_paise: Mapped[int] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(server_default=text("false"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CouponRedemption(Mutable, Base):
    __tablename__ = "coupon_redemptions"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_coupon_redemptions_job_id"),
        UniqueConstraint("coupon_id", "user_id", name="uq_coupon_redemptions_coupon_id_user_id"),
    )
    coupon_id: Mapped[UUID] = mapped_column(ForeignKey("coupons.id", name="fk_coupon_redemptions_coupon_id", ondelete="RESTRICT"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_coupon_redemptions_user_id", ondelete="RESTRICT"))
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", name="fk_coupon_redemptions_job_id", ondelete="RESTRICT"))


class Notification(Mutable, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_user_id_read_at", "user_id", "read_at"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", name="fk_notifications_user_id", ondelete="RESTRICT"))
    type: Mapped[str]
    title: Mapped[str]
    body: Mapped[str]
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutboxEvent(Mutable, Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("attempts>=0", name="ck_outbox_events_attempts_range"),
        Index("ix_outbox_events_processed_at_available_at", "processed_at", "available_at"),
    )
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    topic: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))


class Setting(Mutable, Base):
    __tablename__ = "settings"
    __table_args__ = (
        UniqueConstraint("key", name="uq_settings_key"),
    )
    key: Mapped[str]
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)


class AppConfig(Mutable, Base):
    __tablename__ = "app_config"
    __table_args__ = (
        UniqueConstraint("key", name="uq_app_config_key"),
        CheckConstraint("key IN ('public')", name="ck_app_config_key"),
    )
    key: Mapped[str] = mapped_column(server_default=text("'public'"))
    min_supported_app_version: Mapped[str]
    feature_flags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))


class ApprovalCode(Mutable, Base):
    __tablename__ = "approval_codes"
    __table_args__ = (
        CheckConstraint("(purpose = 'job_start' AND item_id IS NULL) OR (purpose = 'item_approval' AND item_id IS NOT NULL)", name="ck_approval_target"),
        CheckConstraint("attempts BETWEEN 0 AND 5", name="ck_approval_attempts"),
        Index("ix_approval_job_purpose", "job_id", "purpose", "created_at"),
    )
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    item_id: Mapped[UUID | None] = mapped_column(ForeignKey("job_items.id", ondelete="RESTRICT"))
    purpose: Mapped[str]
    code_hash: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_to_phone: Mapped[str]
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))


class CashSettlement(Created, Base):
    __tablename__ = "cash_settlements"
    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="ck_settlement_amount"),
        CheckConstraint("method IN ('cash','upi')", name="ck_settlement_method"),
    )
    technician_id: Mapped[UUID] = mapped_column(ForeignKey("technician_profiles.id", ondelete="RESTRICT"), index=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[str]
    reference: Mapped[str]
    note: Mapped[str]
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    recorded_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
