"""Phone + one-time-code login, signed HttpOnly session cookie, server-side role checks.
(MaaSakhi logged in by phone number alone; this does not.)"""
import base64, hashlib, hmac, json, os, secrets, time
from fastapi import HTTPException, Request
from sqlalchemy import select
import db, notify

DEV = os.getenv("ENV", "prod") == "dev"
SECRET = os.getenv("SECRET_KEY", "")
if not SECRET:
    if not DEV: raise RuntimeError("SECRET_KEY is required when ENV=prod. Use ENV=dev for local development only.")
    SECRET = "dev-only-secret"
TTL = 8 * 3600
SECURE_COOKIE = os.getenv("PUBLIC_URL", "").startswith("https")   # Secure cookies only work over https (ngrok / hosted); plain http://localhost needs them off
OFFICER_USERNAME = os.getenv("OFFICER_USERNAME", "admin").strip().lower()
OFFICER_PASSWORD = os.getenv("OFFICER_PASSWORD", "sakhi@123")
def norm(phone):
    raw = str(phone).strip().replace("whatsapp:", "")
    if raw.startswith("+"):
        digits = "".join(c for c in raw[1:] if c.isdigit())
        return "+" + digits if digits else "+91"
    digits = "".join(c for c in raw if c.isdigit())
    if digits.startswith("91") and len(digits) == 12:
        return "+" + digits
    return "+91" + digits[-10:] if len(digits) >= 10 else "+91" + digits
def valid_phone(phone):
    raw = str(phone).strip().replace("whatsapp:", "")
    digits = "".join(c for c in raw if c.isdigit())
    if raw.startswith("+"):
        return len(digits) == 12 and digits.startswith("91")
    return len(digits) == 10
def _h(code): return hashlib.sha256((code + SECRET).encode()).hexdigest()
def _sig(b): return hmac.new(SECRET.encode(), b, hashlib.sha256).hexdigest()
def make_token(uid):
    b = base64.urlsafe_b64encode(json.dumps({"u": uid, "e": int(time.time()) + TTL}).encode())
    return b.decode() + "." + _sig(b)
def read_token(tok):
    try:
        b, sig = tok.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sig(b.encode())): return None
        d = json.loads(base64.urlsafe_b64decode(b))
        return d["u"] if d["e"] > time.time() else None
    except Exception:
        return None

def token_expiry(tok):
    """Return a signed session token's expiry after validating its signature."""
    try:
        b, sig = tok.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sig(b.encode())): return None
        return int(json.loads(base64.urlsafe_b64decode(b))["e"])
    except Exception:
        return None

def request_otp(phone):
    if not valid_phone(phone):
        raise HTTPException(422, "Enter a valid 10-digit Indian phone number")
    phone, now = norm(phone), time.time()
    with db.S() as s:
        u = s.scalars(select(db.User).where(db.User.phone == phone, db.User.active == True)).first()  # noqa: E712
        if not u: return {"sent": True}                       # same answer for unknown numbers: no account enumeration
        o = s.get(db.Otp, phone)
        if not o: o = db.Otp(phone=phone, sent=0, window_start=now, attempts=0); s.add(o)
        if now - o.window_start > 3600: o.window_start, o.sent = now, 0
        if o.sent >= 5: raise HTTPException(429, "Too many codes requested. Try again later.")
        code = f"{secrets.randbelow(10**6):06d}"
        o.code_hash, o.expires, o.attempts = _h(code), now + 300, 0
        s.commit()
    sent = notify.send(phone, f"Sakhi Khata login code: {code}. Valid for 5 minutes. Do not share it.")
    if not sent:
        with db.S() as s:
            o = s.get(db.Otp, phone)
            if o:
                o.expires = 0
                s.commit()
        raise HTTPException(503, "The sign-in code could not be sent by WhatsApp. Please try again.")
    with db.S() as s:
        o = s.get(db.Otp, phone)
        if o:
            o.sent += 1
            s.commit()
    return {"sent": True, **({"dev_code": code} if DEV else {})}

def verify_officer_credentials(username, password):
    username_ok = hmac.compare_digest(str(username or "").strip().lower(), OFFICER_USERNAME)
    password_ok = hmac.compare_digest(str(password or ""), OFFICER_PASSWORD)
    if not (username_ok and password_ok):
        raise HTTPException(401, "Invalid mission-officer username or password")
    with db.S() as s:
        u = s.scalars(select(db.User).where(
            db.User.role == "officer", db.User.active == True
        ).order_by(db.User.id)).first()  # noqa: E712
        if not u:
            raise HTTPException(401, "No active mission-officer account is configured")
        return {"id": u.id, "name": u.name, "role": u.role}

def verify_otp(phone, code):
    if not valid_phone(phone):
        raise HTTPException(422, "Enter a valid 10-digit Indian phone number")
    phone, now = norm(phone), time.time()
    with db.S() as s:
        o = s.get(db.Otp, phone)
        if not o or o.expires < now or o.attempts >= 5: raise HTTPException(401, "Invalid or expired code")
        o.attempts += 1
        ok = hmac.compare_digest(o.code_hash or "", _h(code))
        if ok: o.expires = 0                                   # single use
        s.commit()
        if not ok: raise HTTPException(401, "Invalid or expired code")
        u = s.scalars(select(db.User).where(db.User.phone == phone, db.User.active == True)).first()  # noqa: E712
        return {"id": u.id, "name": u.name, "role": u.role}

def current_user(request: Request):
    uid = read_token(request.cookies.get("sk", ""))
    if uid is None: return None
    with db.S() as s:
        u = s.get(db.User, uid)
        if not u or not u.active: return None
        now = time.time()
        if not u.last_active_at or now - u.last_active_at >= 30:
            u.last_active_at = now
            s.commit()
        return {"id": u.id, "name": u.name, "role": u.role, "group_id": u.group_id,
                "phone": u.phone, "lang": u.preferred_language or u.lang or "en",
                "preferred_language": u.preferred_language or u.lang or "en",
                "consented": bool(u.consent_at)}

def require(*roles):
    def dep(request: Request):
        u = current_user(request)
        if not u: raise HTTPException(401, "Please log in")
        if roles and u["role"] not in roles: raise HTTPException(403, "Not allowed for your role")
        return u
    return dep
