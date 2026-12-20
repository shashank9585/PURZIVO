import os
from datetime import datetime, timezone
from sqlalchemy import (
    create_engine, Column, Integer, String, Float, DateTime, Text, ForeignKey, JSON, Boolean
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./purzivo.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
Base = declarative_base()


def utcnow():
    return datetime.now(timezone.utc)


class Supplier(Base):
    __tablename__ = "suppliers"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    phone = Column(String(32), nullable=False, index=True)
    area = Column(String(120), nullable=False)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    reliability = Column(Float, default=0.80, nullable=False)  # 0.0 to 1.0
    parts = relationship("Part", back_populates="supplier", cascade="all, delete-orphan")


class Part(Base):
    __tablename__ = "parts"
    id = Column(Integer, primary_key=True, index=True)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False, index=True)
    category = Column(String(80), default="Industrial Machinery", nullable=False, index=True)
    name = Column(String(240), nullable=False)
    part_no = Column(String(120), nullable=False, index=True)
    brand = Column(String(120), default="Generic", nullable=False)
    core = Column(String(120), nullable=False, index=True)  # base number, normalized
    spec_tag = Column(String(64), default="", nullable=False)  # e.g. 2RS, ZZ, C3, 24VDC, 230VAC
    weight_kg = Column(Float, default=0.5, nullable=False)
    qty = Column(Integer, default=1, nullable=False)
    price = Column(Float, nullable=True)
    last_verified_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    supplier = relationship("Supplier", back_populates="parts")


class PartRequest(Base):
    __tablename__ = "requests"
    id = Column(Integer, primary_key=True, index=True)
    buyer_name = Column(String(160), nullable=False)
    buyer_phone = Column(String(32), nullable=False, index=True)
    query = Column(Text, nullable=False)
    urgency = Column(String(40), default="Line is down", nullable=False)
    source = Column(String(32), default="manual", nullable=False)  # manual/auto_alert/wanted_reopen
    trigger_note = Column(Text, default="", nullable=False)
    machine = Column(String(120), default="", nullable=False)
    preferred_qty = Column(Integer, default=1, nullable=False)
    lat = Column(Float, default=21.1060, nullable=False)
    lon = Column(Float, default=78.9950, nullable=False)
    status = Column(String(32), default="open", nullable=False, index=True)  # open/escalated/locked/wanted/ordered/rejected
    cost_per_hr = Column(Float, default=15000.0, nullable=False)
    matches = Column(JSON, default=list, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    next_wave_at = Column(DateTime(timezone=True), nullable=True)
    escalate_at = Column(DateTime(timezone=True), nullable=True)
    wanted_notified_at = Column(DateTime(timezone=True), nullable=True)
    locked_at = Column(DateTime(timezone=True), nullable=True)
    locked_ping_id = Column(Integer, nullable=True)


class Ping(Base):
    __tablename__ = "pings"
    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(Integer, ForeignKey("requests.id"), nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False, index=True)
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=False)
    token = Column(String(64), unique=True, nullable=False, index=True)
    short_code = Column(String(12), default="A", nullable=False)
    wave = Column(Integer, nullable=False)
    sent_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    answered_at = Column(DateTime(timezone=True), nullable=True)
    answer = Column(String(16), nullable=True)  # "yes" or "no"
    quoted_price = Column(Float, nullable=True)


class Outbox(Base):
    __tablename__ = "outbox"
    id = Column(Integer, primary_key=True, index=True)
    to = Column(String(64), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class PriceObservation(Base):
    __tablename__ = "price_observations"
    id = Column(Integer, primary_key=True, index=True)
    core = Column(String(120), nullable=False, index=True)
    brand = Column(String(120), default="", nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    price = Column(Float, nullable=False)
    condition = Column(String(32), default="new", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class InternalInventory(Base):
    __tablename__ = "internal_inventory"
    id = Column(Integer, primary_key=True, index=True)
    buyer_name = Column(String(160), nullable=False)
    buyer_phone = Column(String(32), nullable=False, index=True)
    machine = Column(String(120), nullable=False)
    category = Column(String(80), default="Industrial Machinery", nullable=False)
    part_name = Column(String(240), nullable=False)
    part_no = Column(String(120), nullable=False, index=True)
    core = Column(String(120), nullable=False, index=True)
    brand = Column(String(120), default="SKF", nullable=False)
    qty_on_hand = Column(Integer, default=1, nullable=False)
    reorder_point = Column(Integer, default=3, nullable=False)
    reorder_qty = Column(Integer, default=2, nullable=False)
    cost_per_hr = Column(Float, default=15000.0, nullable=False)
    lat = Column(Float, default=21.1060, nullable=False)
    lon = Column(Float, default=78.9950, nullable=False)
    snooze_until = Column(DateTime(timezone=True), nullable=True)
    last_alerted_at = Column(DateTime(timezone=True), nullable=True)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True, index=True)
    po_number = Column(String(40), unique=True, nullable=False, index=True)
    request_id = Column(Integer, ForeignKey("requests.id"), nullable=False, index=True)
    ping_id = Column(Integer, ForeignKey("pings.id"), nullable=True)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=False)
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=False)
    qty = Column(Integer, default=1, nullable=False)
    unit_price = Column(Float, nullable=False)
    delivery_fee = Column(Float, default=0.0, nullable=False)
    delivery_mode = Column(String(40), default="2-wheeler courier", nullable=False)
    distance_km = Column(Float, default=0.0, nullable=False)
    eta_min = Column(Integer, default=25, nullable=False)
    eta_breakdown = Column(String(200), default="", nullable=False)
    total_amount = Column(Float, nullable=False)
    downtime_value_saved = Column(Float, default=0.0, nullable=False)
    status = Column(String(32), default="po_sent", nullable=False)  # po_sent/supplier_packed/picked_up/in_transit/delivered/cancelled
    approved_by = Column(String(120), default="buyer", nullable=False)
    auto_ordered = Column(Boolean, default=False, nullable=False)
    pickup_otp = Column(String(8), default="1234", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    delivered_at = Column(DateTime(timezone=True), nullable=True)


class DecisionFeedback(Base):
    __tablename__ = "decision_feedback"
    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(Integer, ForeignKey("requests.id"), nullable=False, index=True)
    buyer_phone = Column(String(32), nullable=False, index=True)
    core = Column(String(120), default="", nullable=False, index=True)
    brand = Column(String(120), default="", nullable=False)
    supplier_id = Column(Integer, ForeignKey("suppliers.id"), nullable=True)
    action = Column(String(16), nullable=False)  # yes / no
    reason_code = Column(String(40), default="", nullable=False)  # too_expensive/wrong_qty/brand_spec/have_stock/not_urgent/trust_supplier
    note = Column(Text, default="", nullable=False)
    offered_price = Column(Float, nullable=True)
    offered_qty = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class BuyerPreference(Base):
    __tablename__ = "buyer_preferences"
    id = Column(Integer, primary_key=True, index=True)
    buyer_phone = Column(String(32), nullable=False, index=True)
    core = Column(String(120), nullable=False, index=True)
    max_unit_price = Column(Float, nullable=True)
    allowed_brands = Column(JSON, default=list, nullable=False)
    blocked_brands = Column(JSON, default=list, nullable=False)
    blocked_suppliers = Column(JSON, default=list, nullable=False)
    preferred_qty = Column(Integer, nullable=True)
    urgency_default = Column(String(40), nullable=True)
    auto_approve_cap = Column(Float, default=0.0, nullable=False)  # 0 means always require 1-tap YES
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
