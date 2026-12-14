import os, time
from sqlalchemy import create_engine, Column, Integer, String, Boolean, Float, JSON, Numeric, select, UniqueConstraint
from sqlalchemy.orm import declarative_base, sessionmaker
import engine as E

ENV = os.getenv("ENV", "prod").strip().lower()
URL = (os.getenv("DATABASE_URL") or "").strip()
if not URL:
    if ENV != "dev":
        raise RuntimeError("DATABASE_URL is required outside development. Configure Render to attach its PostgreSQL database.")
    URL = "sqlite:///sakhi.db"
if URL.startswith("postgres://"): URL = URL.replace("postgres://", "postgresql://", 1)
if URL.startswith("postgresql://"): URL = URL.replace("postgresql://", "postgresql+psycopg2://", 1)
IS_SQLITE = URL.startswith("sqlite")
if ENV != "dev" and IS_SQLITE:
    raise RuntimeError("SQLite is not supported outside development because the deployment filesystem is ephemeral. Configure PostgreSQL.")
engine = create_engine(URL, connect_args={"check_same_thread": False} if IS_SQLITE else {},
                       **({} if IS_SQLITE else {"pool_pre_ping": True, "pool_recycle": 280, "pool_size": 5, "max_overflow": 5}))   # managed Postgres closes idle connections
S = sessionmaker(engine, expire_on_commit=False)
Base = declarative_base()

class Group(Base):
    __tablename__ = "groups"
    id = Column(Integer, primary_key=True); name = Column(String, nullable=False)
    village = Column(String); block = Column(String); district = Column(String)

class User(Base):                      # role: buyer | seller (SHG member) | leader | officer (mission/federation, aggregate only)
    __tablename__ = "users"
    id = Column(Integer, primary_key=True); phone = Column(String, unique=True, nullable=False)
    name = Column(String, nullable=False); role = Column(String, nullable=False); group_id = Column(Integer)
    skills = Column(JSON, default=list); capacity = Column(Integer, default=0)
    active = Column(Boolean, default=True); consent_at = Column(Float); lang = Column(String, default="en")
    preferred_language = Column(String, default="en")
    preferred_group_id = Column(Integer)
    voice_first = Column(Boolean, nullable=False, default=False)
    buyer_reminders_enabled = Column(Boolean, nullable=False, default=True)
    last_active_at = Column(Float)

class CatalogueItem(Base):
    __tablename__ = "catalogue_items"
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True, nullable=False)
    name = Column(String, nullable=False)
    description = Column(String, nullable=False, default="")
    unit = Column(String, nullable=False, default="piece")
    price = Column(Float, nullable=False, default=0)
    image_url = Column(String, nullable=False, default="")
    active = Column(Boolean, nullable=False, default=True)

class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True); group_id = Column(Integer, nullable=False); buyer_id = Column(Integer, nullable=False)
    status = Column(String, nullable=False); data = Column(JSON, nullable=False); created = Column(Float)

class LedgerEvent(Base):
    __tablename__ = "ledger"
    id = Column(Integer, primary_key=True); i = Column(Integer, unique=True, nullable=False)
    type = Column(String); actor = Column(String); order_id = Column(Integer); payload = Column(JSON)
    ts = Column(Float); prev = Column(String); hash = Column(String)

class Otp(Base):
    __tablename__ = "otps"
    phone = Column(String, primary_key=True); code_hash = Column(String); expires = Column(Float)
    attempts = Column(Integer, default=0); sent = Column(Integer, default=0); window_start = Column(Float)

class Convo(Base):                     # where each WhatsApp number is in the guided conversation (survives restarts)
    __tablename__ = "convos"
    phone = Column(String, primary_key=True); step = Column(String); data = Column(JSON, default=dict); ts = Column(Float)

class ChatState(Base):
    __tablename__ = "chat_state"
    phone = Column(String, primary_key=True); step = Column(String); data = Column(JSON, default=dict)
    pending_action = Column(JSON); history = Column(JSON, default=list); lang = Column(String, default="en")
    updated_at = Column(Float, nullable=False)

class GroupInvite(Base):
    __tablename__ = "group_invites"
    id = Column(Integer, primary_key=True); code = Column(String, unique=True, nullable=False)
    group_id = Column(Integer, nullable=False); active = Column(Boolean, default=True)

class JoinRequest(Base):
    __tablename__ = "join_requests"
    id = Column(Integer, primary_key=True); phone = Column(String, nullable=False); name = Column(String, nullable=False)
    group_id = Column(Integer, nullable=False); skill = Column(String); lang = Column(String, default="en")
    status = Column(String, nullable=False, default="pending"); created = Column(Float, nullable=False); consent_at = Column(Float)

class RateCard(Base):                  # per-group, versioned; status: proposed | active | superseded | rejected
    __tablename__ = "rate_cards"
    id = Column(Integer, primary_key=True); group_id = Column(Integer, nullable=False); product = Column(String, nullable=False)
    version = Column(Integer, nullable=False); status = Column(String, nullable=False, default="proposed")
    stages = Column(JSON, nullable=False); cost = Column(JSON, nullable=False); note = Column(String, default="")
    leader_ok = Column(Boolean, default=False); member_ok = Column(JSON, default=list)
    created = Column(Float); approved_at = Column(Float)

class Notice(Base):
    __tablename__ = "notices"
    id = Column(Integer, primary_key=True); group_id = Column(Integer, nullable=False)
    user_id = Column(Integer); sender_id = Column(Integer, nullable=False)
    message = Column(String, nullable=False); created = Column(Float, nullable=False)
    seen_at = Column(Float)

class LeaveRequest(Base):
    __tablename__ = "leave_requests"
    id = Column(Integer, primary_key=True); group_id = Column(Integer, nullable=False)
    user_id = Column(Integer, nullable=False); days = Column(JSON, nullable=False)
    reason = Column(String, default=""); status = Column(String, nullable=False, default="pending")
    resolution = Column(String, default=""); created = Column(Float, nullable=False)
    updated = Column(Float, nullable=False)

class BuyerPayment(Base):
    __tablename__ = "buyer_payments"
    id = Column(Integer, primary_key=True); order_id = Column(Integer, nullable=False)
    status = Column(String, nullable=False); amount = Column(Float, nullable=False)
    paid_at = Column(Float); note = Column(String, default=""); actor_id = Column(Integer, nullable=False)

class MemberPayAdjustment(Base):
    __tablename__ = "member_pay_adjustments"
    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, nullable=False, index=True)
    member_id = Column(Integer, nullable=False, index=True)
    order_id = Column(Integer)
    period = Column(String, nullable=False)
    kind = Column(String, nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    reason = Column(String, nullable=False)
    actor_id = Column(Integer, nullable=False)
    created = Column(Float, nullable=False)

class OrderNote(Base):
    __tablename__ = "order_notes"
    id = Column(Integer, primary_key=True); order_id = Column(Integer, nullable=False)
    leader_id = Column(Integer, nullable=False); note = Column(String, nullable=False)
    created = Column(Float, nullable=False)

class BuyerRating(Base):
    __tablename__ = "buyer_ratings"
    id = Column(Integer, primary_key=True); order_id = Column(Integer, unique=True, nullable=False)
    buyer_id = Column(Integer, nullable=False); group_id = Column(Integer, nullable=False)
    stars = Column(Integer, nullable=False); comment = Column(String, default="")
    created = Column(Float, nullable=False)

class BuyerRequest(Base):
    __tablename__ = "buyer_requests"
    id = Column(Integer, primary_key=True)
    buyer_id = Column(Integer, nullable=False, index=True)
    group_id = Column(Integer, nullable=False, index=True)
    order_id = Column(Integer, index=True)
    kind = Column(String, nullable=False)
    details = Column(JSON, nullable=False)
    status = Column(String, nullable=False, default="pending")
    created = Column(Float, nullable=False)
    resolved_by = Column(Integer)
    resolved_at = Column(Float)

class BuyerReminder(Base):
    __tablename__ = "buyer_reminders"
    __table_args__ = (UniqueConstraint("order_id", "reminder_key", name="uq_buyer_reminder_order_key"),)
    id = Column(Integer, primary_key=True)
    buyer_id = Column(Integer, nullable=False, index=True)
    order_id = Column(Integer, nullable=False, index=True)
    reminder_key = Column(String, nullable=False)
    attempted_at = Column(Float, nullable=False)
    sent = Column(Boolean, nullable=False, default=False)

class MagicLink(Base):
    __tablename__ = "magic_links"
    id = Column(Integer, primary_key=True); phone = Column(String, nullable=False)
    token_hash = Column(String, unique=True, nullable=False); expires = Column(Float, nullable=False)
    used_at = Column(Float); created = Column(Float, nullable=False)

class AccessLog(Base):
    __tablename__ = "access_log"
    id = Column(Integer, primary_key=True); actor_id = Column(Integer, nullable=False)
    action = Column(String, nullable=False); target_id = Column(Integer)
    created = Column(Float, nullable=False)

class MemberConcern(Base):
    __tablename__ = "member_concerns"
    id = Column(Integer, primary_key=True); group_id = Column(Integer, nullable=False)
    user_id = Column(Integer, nullable=False); message = Column(String, nullable=False)
    created = Column(Float, nullable=False)
    status = Column(String, nullable=False, default="open")
    resolution_note = Column(String)
    resolved_at = Column(Float)

class QualityImage(Base):
    __tablename__ = "quality_images"
    id = Column(Integer, primary_key=True); sha256 = Column(String, unique=True, nullable=False)
    mime = Column(String, nullable=False); width = Column(Integer, nullable=False); height = Column(Integer, nullable=False)
    bytes = Column(Integer, nullable=False); storage_key = Column(String, nullable=False)
    exif_stripped = Column(Boolean, nullable=False, default=False); faces_blurred = Column(Boolean, nullable=False, default=False)
    uploaded_by = Column(Integer, nullable=False); order_id = Column(Integer, nullable=False)
    created_at = Column(Float, nullable=False); retention_until = Column(Float, nullable=False)
    consent_ok = Column(Boolean, nullable=False, default=False)

class QualitySpec(Base):
    __tablename__ = "quality_specs"
    id = Column(Integer, primary_key=True); order_id = Column(Integer, unique=True, nullable=False)
    checklist = Column(JSON, nullable=False); size_target_cm = Column(JSON)
    tolerance_pct = Column(Float, nullable=False, default=5); colour_target = Column(JSON)
    reference_image_id = Column(Integer); approved_by_leader = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)

class QualitySample(Base):
    __tablename__ = "quality_samples"
    id = Column(Integer, primary_key=True); order_id = Column(Integer, nullable=False); member_id = Column(Integer, nullable=False)
    stage = Column(String, nullable=False); image_id = Column(Integer); attempt_no = Column(Integer, nullable=False, default=1)
    status = Column(String, nullable=False, default="received"); ai_result = Column(JSON)
    agent_versions = Column(JSON); decided_by = Column(Integer); decision = Column(String)
    rework_pieces = Column(Integer); reason_code = Column(String); reason_text = Column(String)
    created_at = Column(Float, nullable=False); checked_at = Column(Float); decided_at = Column(Float)

class QualityLabel(Base):
    __tablename__ = "quality_labels"
    id = Column(Integer, primary_key=True); sample_id = Column(Integer, nullable=False); item = Column(String, nullable=False)
    ai_status = Column(String); ai_confidence = Column(Float)
    human_verdict = Column(String, nullable=False); reason_code = Column(String)
    created_at = Column(Float, nullable=False)

class QualityModel(Base):
    __tablename__ = "quality_models"
    id = Column(Integer, primary_key=True); version = Column(String, nullable=False)
    created_at = Column(Float, nullable=False); thresholds = Column(JSON); calibration = Column(JSON)
    metrics = Column(JSON); active = Column(Boolean, nullable=False, default=False)

class DBLedger:
    """Persistent, append-only, hash-chained audit log. Same chain rules as engine.Ledger."""
    def append(self, type_, payload, actor, order_id=None, s=None):
        own = s is None; s = s or S()
        try:
            last = s.scalars(select(LedgerEvent).order_by(LedgerEvent.i.desc())).first()
            body = {"i": last.i + 1 if last else 0, "type": type_, "actor": actor, "payload": payload,
                    "ts": round(time.time(), 2), "prev": last.hash if last else "0" * 64, "order_id": order_id}
            s.add(LedgerEvent(**body, hash=E.Ledger._h(body))); s.flush()
            if own: s.commit()
        finally:
            if own: s.close()
    def verify(self):
        with S() as s:
            prev, rows = "0" * 64, s.scalars(select(LedgerEvent).order_by(LedgerEvent.i)).all()
            for r in rows:
                body = {"i": r.i, "type": r.type, "actor": r.actor, "payload": r.payload, "ts": r.ts, "prev": r.prev, "order_id": r.order_id}
                if r.prev != prev or E.Ledger._h(body) != r.hash: return {"valid": False, "broken_at": r.i}
                prev = r.hash
            return {"valid": True, "broken_at": None, "events": len(rows)}

def ensure_columns():
    """create_all never alters existing tables: add columns introduced after the first deploy."""
    from sqlalchemy import inspect, text
    for table in (QualityImage.__table__, QualitySpec.__table__, QualitySample.__table__, QualityLabel.__table__, QualityModel.__table__):
        if not inspect(engine).has_table(table.name):
            table.create(engine)
    user_columns = {c["name"] for c in inspect(engine).get_columns("users")}
    if "lang" not in user_columns:
        with engine.begin() as c: c.execute(text("ALTER TABLE users ADD COLUMN lang VARCHAR DEFAULT 'en'"))
    if "preferred_group_id" not in user_columns:
        with engine.begin() as c: c.execute(text("ALTER TABLE users ADD COLUMN preferred_group_id INTEGER"))
    if "last_active_at" not in user_columns:
        with engine.begin() as c: c.execute(text("ALTER TABLE users ADD COLUMN last_active_at FLOAT"))
    if "preferred_language" not in user_columns:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE users ADD COLUMN preferred_language VARCHAR"))
    if "buyer_reminders_enabled" not in user_columns:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE users ADD COLUMN buyer_reminders_enabled BOOLEAN NOT NULL DEFAULT TRUE"))
    if "voice_first" not in user_columns:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE users ADD COLUMN voice_first BOOLEAN NOT NULL DEFAULT FALSE"))
    with engine.begin() as c:
        c.execute(text(
            "UPDATE users SET preferred_language = COALESCE(NULLIF(lang, ''), 'en') "
            "WHERE preferred_language IS NULL OR preferred_language = ''"
        ))
        c.execute(text("UPDATE users SET buyer_reminders_enabled = TRUE WHERE buyer_reminders_enabled IS NULL"))
        c.execute(text("UPDATE users SET voice_first = FALSE WHERE voice_first IS NULL"))
    join_request_columns = {c["name"] for c in inspect(engine).get_columns("join_requests")}
    if "consent_at" not in join_request_columns:
        with engine.begin() as c: c.execute(text("ALTER TABLE join_requests ADD COLUMN consent_at FLOAT"))
    if inspect(engine).has_table("member_concerns"):
        concern_columns = {c["name"] for c in inspect(engine).get_columns("member_concerns")}
        if "status" not in concern_columns:
            with engine.begin() as c: c.execute(text("ALTER TABLE member_concerns ADD COLUMN status VARCHAR DEFAULT 'open'"))
        if "resolution_note" not in concern_columns:
            with engine.begin() as c: c.execute(text("ALTER TABLE member_concerns ADD COLUMN resolution_note VARCHAR"))
        if "resolved_at" not in concern_columns:
            with engine.begin() as c: c.execute(text("ALTER TABLE member_concerns ADD COLUMN resolved_at FLOAT"))
