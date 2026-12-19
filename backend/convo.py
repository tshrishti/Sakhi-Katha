"""Guided WhatsApp conversation: welcome menu -> buyer name -> order (text / voice / photo / PDF) -> missing details -> confirm -> pricing and
leader review -> member tasks -> earnings. It remembers the step per phone number (db.Convo). It only calls the same service layer as the
dashboards and the typed commands, so permissions and the ledger are unchanged. handle() returns None when the old command handler should answer.
The AI recommends and explains; the leader and the group decide. Nothing here sets anyone's pay."""
import datetime, os, re, time
from dataclasses import dataclass
from decimal import Decimal as D
from sqlalchemy import select
import db, defaults, engine as E, i18n, llm, screening, svc, voice
import pay_explainer
import buyer_bot

TTL = max(1, int(os.getenv("CHAT_TTL_MIN", "30"))) * 60
@dataclass(frozen=True)
class VoiceReplay:
    text: str

class VoiceReply(str):
    def __new__(cls, text, voice_text=None):
        result = super().__new__(cls, text)
        result.voice_text = voice_text or text
        return result

GREET = {"hi", "hii", "hiii", "hello", "hey", "hlo", "namaste", "namaskar", "menu", "start", "नमस्ते", "हेलो", "हाय", "मेनू", "ನಮಸ್ಕಾರ", "ನಮಸ್ತೆ"}
STOP = {"cancel", "exit", "stop", "reset"}
YES, EDIT, NO = {"1", "confirm", "confirm order", "yes", "y", "ok", "okay", "haan", "ha", "theek hai", "sahi", "हाँ", "हां", "ठीक है", "सही", "होय", "হ্যাঁ", "ஆம்", "ஆமாம்", "ಹೌದು", "ಸರಿ"}, {"2", "edit", "edit details", "change", "badlo", "ಬದಲಿಸಿ", "बदलें", "बदला", "পরিবর্তন", "மாற்று"}, {"3", "cancel", "cancel order", "no", "n", "nahi", "nahin", "nako", "नहीं", "नही", "नको", "না", "নয়", "இல்லை", "வேண்டாம்", "ಇಲ್ಲ"}
CMDS = {"buyer": {"status", "accept", "group", "help"},
        "leader": {"orders", "quote", "plan", "start", "pass", "rework", "risk", "progress", "checklist", "payout", "approve", "resolve", "accept", "join", "buyerrequests", "help"},
        "seller": {"tasks", "earnings", "done", "sample", "checklist", "accept", "decline", "approve", "dispute", "help", "lang", "language"}}
EARN_WORDS = ("kitna", "kamaya", "earnings", "paise", "earned", "कमाई", "कमाया")
MENUS = {"buyer": [("new", "Place an order"), ("check", "Check my orders"), ("talk", "Talk to the group"), ("dashboard", "Open my dashboard")],
         "leader": [("new", "New orders"), ("check", "Orders in progress"), ("samples", "Samples to check"), ("payments", "Payments to approve"), ("more", "More")],
         "seller": [("work", "My tasks"), ("report", "Report work"), ("earn", "My pay"),
                    ("talk", "Talk to my leader"), ("dashboard", "Open my dashboard")]}
WORDS = [("check", ("check", "status", "existing")), ("earn", ("earn", "kitna", "kamai", "paise", "pay")), ("work", ("work", "task", "kaam", "काम")),
         ("review", ("review", "manage", "pending")), ("new", ("order", "new", "place", "naya", "नया")),
         ("report", ("report", "done", "pieces")), ("talk", ("talk", "person", "leader", "group")),
         ("dashboard", ("dashboard", "web", "login"))]
STATUS = {"submitted": "waiting for the leader's quote", "quoted": "quote sent, waiting for the buyer", "accepted": "accepted, needs a work plan",
          "planned": "work plan ready for approval", "in_production": "in production", "payout_pending": "payout waiting for approvals", "settled": "paid, packing next", "ready_for_delivery": "packed, ready for delivery", "dispatched": "on the way, confirm when it arrives", "partially_delivered": "part delivered, rest still to come", "closed": "delivered and closed", "blocked": "on hold", "cancelled": "cancelled"}
REQUIRED = [("product", "What product is it? (for example, cloth bags)", None), ("qty", "How many pieces do you need?", "{n} pieces"),
            ("offered_price", "What price per piece are you offering? (in ₹)", "Rs {n} per piece"), ("deadline_days", "By when do you need delivery? (a date, or a number of days)", "{n} days")]

# ---------- state ----------
def _load(phone):
    with db.S() as s:
        c = s.get(db.ChatState, phone)
        if c:
            data, step, updated = dict(c.data or {}), c.step, c.updated_at or 0
            if step and time.time() - updated > TTL:
                if data.get("parts") and step not in ("expired", "menu"):
                    c.step, c.data, c.updated_at = "expired", {"previous_step": step, "flow": data}, time.time()
                    step, data = "expired", dict(c.data)
                else:
                    c.step, c.data, c.updated_at = None, {}, time.time()
                    step, data = None, {}
                s.commit()
            return {"step": step, "data": data, "updated_at": updated, "pending_action": c.pending_action}
        legacy = s.get(db.Convo, phone)
        if not legacy: return None
        if not legacy.step or time.time() - (legacy.ts or 0) > TTL: return None
        return {"step": legacy.step, "data": dict(legacy.data or {}), "updated_at": legacy.ts or 0, "pending_action": None}
def _save(phone, step, data):
    with db.S() as s:
        c = s.get(db.ChatState, phone) or db.ChatState(phone=phone, history=[], lang="en")
        c.step, c.data, c.updated_at = step, data, time.time()
        s.merge(c); s.commit()
def _clear(phone):
    with db.S() as s:
        c = s.get(db.ChatState, phone)
        if c:
            c.step, c.data, c.updated_at = None, {}, time.time()
            s.commit()
        legacy = s.get(db.Convo, phone)
        if legacy:
            legacy.step, legacy.data = None, {}
            s.commit()
def _go(phone, step, data, text): _save(phone, step, data); return text

# ---------- small helpers ----------
def _num(t):
    t = re.sub(r"(?i)rs\.?|₹|rupees?|,|\s", "", t or ""); return int(t) if t.isdigit() else None
def _date(iso):
    try: return datetime.date.fromisoformat(iso).strftime("%d %b %Y")
    except Exception: return None
def _name(v):
    o = v["order"]; return (o.get("product") or "Order").strip().capitalize()
def _line(v, lang="en"): return f"#{v['id']} {_name(v)} × {v['order']['qty']} - {i18n.status_label(v['status'], lang)}"
def _menu_text(role, lang="en", user=None):
    key = {"buyer": "buyer_menu", "leader": "leader_menu", "seller": "member_menu"}[role]
    if role == "leader" and user:
        rows = svc.my_orders(user)
        return i18n.t(key, lang,
                      new=sum(x["status"] == "submitted" for x in rows),
                      active=sum(x["status"] in ("accepted", "planned", "in_production", "payout_pending", "settled", "ready_for_delivery", "dispatched", "partially_delivered", "blocked") for x in rows),
                      samples=sum(any(q.get("status") == "pending" for q in x.get("quality", [])) for x in rows),
                      payments=sum(x["status"] == "payout_pending" for x in rows))
    return i18n.t(key, lang)

def role_menu(user):
    return _menu_text(user["role"], user.get("lang", "en"), user)

def _welcome(u, returning=False):
    if u["role"] not in MENUS:
        return i18n.t("leader_menu", u.get("lang", "en"))
    return _menu_text(u["role"], u.get("lang", "en"), u)
def _choose(options, t):
    t = (t or "").strip().lower()
    if t.isdigit(): i = int(t) - 1; return options[i] if 0 <= i < len(options) else None
    for key, syn in WORDS:
        if key in options and any(x in t for x in syn): return key
    return None
def _is_command(role, w):
    if not w: return False
    return (w[0] in CMDS.get(role, ())
            or (role == "seller" and (
                any(x in w for x in EARN_WORDS) or pay_explainer.detect_intent(" ".join(w))
            )))
def _looks_like_order(t):
    return E.parse_order(t or "")["order"]["qty"] is not None or (any(c.isdigit() for c in (t or "")) and len((t or "").split()) >= 5)
def _opts(pairs): return "\n".join(f"{i}. {lab}" for i, (_, lab) in enumerate(pairs, 1))
def _pick_order(rows, t):
    t = (t or "").strip().lstrip("#"); return next((x for x in rows if str(x["id"]) == t or str(x.get("order_id")) == t), None)

def _buyer_lang(u): return u.get("preferred_language") or u.get("lang") or "en"

def _buyer_status_line(v, lang):
    order, delivery = v["order"], v.get("delivery") or {}
    ordered = int(order.get("qty") or delivery.get("ordered") or 0)
    delivered = int(delivery.get("delivered") or 0)
    remaining = max(ordered - delivered, 0)
    return buyer_bot.render(
        "buyer_status_line", lang,
        number_values=[v["id"], ordered, delivered, remaining],
        order=v["id"], product=order.get("product") or v.get("product") or "Order",
        quantity=ordered, status=buyer_bot.status_label(v["status"], lang),
        delivered=delivered, ordered=ordered, remaining=remaining,
    )

def _buyer_order_list(rows, lang):
    return "\n".join(_buyer_status_line(row, lang) for row in rows[:8])

def _buyer_status(u, text):
    lang = _buyer_lang(u)
    rows = svc.buyer_orders(u)
    order_id = buyer_bot.order_number(text)
    if order_id is not None:
        order = next((row for row in rows if row["id"] == order_id), None)
        if not order: return i18n.t("buyer_status_none", lang)
        return _buyer_status_line(order, lang)
    if not rows: return i18n.t("buyer_status_empty", lang)
    return _buyer_order_list(rows, lang)

def _reorder_prompt(u, phone, source_order_id):
    lang = _buyer_lang(u)
    try:
        previous = svc.buyer_reorder_data(u, source_order_id)
    except svc.Err:
        return i18n.t("buyer_status_none", lang)
    order = dict(previous["order"])
    quantity = int(order.get("qty") or 0)
    price = order.get("offered_price") or 0
    days = int(order.get("deadline_days") or 0)
    if days > 0:
        order["delivery_date"] = (
            datetime.date.today() + datetime.timedelta(days=days)
        ).isoformat()
    details = i18n.t(
        "buyer_reorder_details", lang,
        size=order.get("size") or "-",
        colour=order.get("colour") or "-",
        specs=order.get("specs") or order.get("specifications") or "-",
        location=order.get("location") or order.get("delivery_address") or "-",
        packaging=order.get("packaging") or "-",
        date=order.get("delivery_date") or "-",
    )
    numbers = [previous["id"], quantity, price, days]
    numbers.extend(re.findall(r"\d+", details))
    data = {
        "order": order, "buyer_name": u.get("name"),
        "group_id": previous["group_id"], "source_order_id": previous["id"],
    }
    return _go(
        phone, "repeat_confirm", data,
        buyer_bot.render(
            "buyer_reorder_confirm", lang, number_values=numbers,
            previous=previous["id"], product=order.get("product") or "Order",
            quantity=quantity, price=price, days=days, details=details,
        ),
    )

def _start_reorder(u, phone, text):
    rows, lang = svc.buyer_orders(u), _buyer_lang(u)
    if not rows: return i18n.t("buyer_reorder_none", lang)
    order_id = buyer_bot.order_number(text)
    if order_id is not None:
        if not any(row["id"] == order_id for row in rows):
            return i18n.t("buyer_status_none", lang)
        return _reorder_prompt(u, phone, order_id)
    normalized = " ".join((text or "").casefold().split())
    if any(term in normalized for term in ("last", "पिछला", "मागची", "আগের", "முந்தைய")):
        return _reorder_prompt(u, phone, rows[0]["id"])
    return _go(
        phone, "buyer_reorder_pick", {"ids": [row["id"] for row in rows[:8]]},
        i18n.t("buyer_order_list", lang, orders=_buyer_order_list(rows, lang)),
    )

def _begin_buyer_request(u, phone, text, request_kind):
    rows, lang = svc.buyer_orders(u), _buyer_lang(u)
    if not rows: return i18n.t("buyer_reorder_none", lang)
    order_id = buyer_bot.order_number(text)
    if order_id is not None:
        if not any(row["id"] == order_id for row in rows):
            return i18n.t("buyer_status_none", lang)
        return _go(
            phone, "buyer_request_details",
            {"order_id": order_id, "kind": request_kind},
            i18n.t("buyer_request_details", lang),
        )
    return _go(
        phone, "buyer_request_pick",
        {"ids": [row["id"] for row in rows[:8]], "kind": request_kind},
        i18n.t("buyer_request_pick", lang,
               request_type=i18n.t("buyer_request_" + request_kind, lang),
               orders=_buyer_order_list(rows, lang)),
    )

def _buyer_intent(u, phone, text, intent):
    lang = _buyer_lang(u)
    if intent == "status": return _buyer_status(u, text)
    if intent == "quote": return _start_buyer_quote(u, phone, text)
    if intent == "reorder": return _start_reorder(u, phone, text)
    if intent in ("cancel_request", "change_request"):
        kind = "cancel" if intent == "cancel_request" else "change"
        return _begin_buyer_request(u, phone, text, kind)
    if intent in ("reminders_on", "reminders_off"):
        enabled = intent == "reminders_on"
        if svc.buyer_reminder_preference(u) == enabled:
            return i18n.t("buyer_reminders_on" if enabled else "buyer_reminders_off", lang)
        choice = i18n.t(
            "buyer_reminder_choice_on" if enabled else "buyer_reminder_choice_off",
            lang,
        )
        return _go(
            phone, "buyer_reminder_pref_confirm", {"enabled": enabled},
            i18n.t("buyer_reminder_pref_confirm", lang, choice=choice),
        )
    return None

def _advance_buyer_quote(phone, data, lang):
    if not data.get("product"):
        products = "; ".join(
            f"{index}. {item['label']}"
            for index, item in enumerate(defaults.TEMPLATES.values(), 1)
        )
        return _go(phone, "buyer_quote_missing", {**data, "awaiting": "product"},
                   i18n.t("buyer_quote_product", lang, products=products))
    if not data.get("qty"):
        return _go(phone, "buyer_quote_missing", {**data, "awaiting": "qty"},
                   i18n.t("buyer_quote_quantity", lang))
    if not data.get("deadline_days"):
        return _go(phone, "buyer_quote_missing", {**data, "awaiting": "deadline_days"},
                   i18n.t("buyer_quote_deadline", lang))
    return _go(
        phone, "buyer_quote_confirm", data,
        buyer_bot.render(
            "buyer_quote_confirm", lang,
            number_values=[data["qty"], data["deadline_days"]],
            product=data["product"], quantity=data["qty"], days=data["deadline_days"],
        ),
    )

def _start_buyer_quote(u, phone, text):
    extracted = llm.extract_details([text])
    order = extracted["order"]
    product_key = defaults.detect(order.get("product") or text)
    data = {
        "product": defaults.TEMPLATES[product_key]["label"] if product_key else None,
        "qty": order.get("qty"),
        "deadline_days": order.get("deadline_days"),
    }
    return _advance_buyer_quote(phone, data, _buyer_lang(u))

def _step_buyer_quote_missing(u, phone, st, t, w, media):
    data, lang = dict(st["data"]), _buyer_lang(u)
    value = buyer_bot.normalize_digits(t).strip()
    field = st["data"]["awaiting"]
    if field == "product":
        options = list(defaults.TEMPLATES)
        if value.isdigit():
            index = int(value) - 1
            key = options[index] if 0 <= index < len(options) else None
        else:
            key = defaults.detect(value)
        if key:
            data["product"] = defaults.TEMPLATES[key]["label"]
    else:
        try:
            number = int(value)
        except ValueError:
            number = E.parse_order(value)["order"].get(field)
        if number and number > 0:
            data[field] = number
    return _advance_buyer_quote(phone, data, lang)

def _step_buyer_quote_confirm(u, phone, st, t, w, media):
    data, lang = st["data"], _buyer_lang(u)
    answer = " ".join(buyer_bot.normalize_digits(t).strip().lower().split())
    if answer in ("2", "no", "नहीं", "नही", "नाही", "नको", "না", "இல்லை"):
        _clear(phone)
        return i18n.t("buyer_request_cancelled", lang)
    if answer not in ("1", "yes", "हाँ", "हां", "हो", "होय", "হ্যাঁ", "ஆம்", "ஆமாம்"):
        return _advance_buyer_quote(phone, data, lang)
    try:
        result = svc.buyer_quote(u, data)
    except svc.Err as error:
        if error.code == 409:
            _clear(phone)
            return i18n.t("buyer_group_required", lang)
        raise
    _clear(phone)
    if result["status"] == "review":
        return buyer_bot.render(
            "buyer_quote_review", lang, number_values=[result["request_id"]],
            request=result["request_id"],
        )
    return buyer_bot.render(
        "buyer_quote_ready", lang,
        number_values=[result["quote"], result["total"], result["quantity"],
                       result["deadline_days"]],
        product=result["product"], quote=result["quote"], total=result["total"],
        quantity=result["quantity"], days=result["deadline_days"],
    )

def _step_buyer_reorder_pick(u, phone, st, t, w, media):
    order_id = buyer_bot.order_number(t)
    if order_id not in st["data"].get("ids", []):
        return i18n.t("buyer_order_list", _buyer_lang(u),
                      orders=_buyer_order_list(svc.buyer_orders(u), _buyer_lang(u)))
    return _reorder_prompt(u, phone, order_id)

def _step_buyer_request_pick(u, phone, st, t, w, media):
    order_id = buyer_bot.order_number(t)
    if order_id not in st["data"].get("ids", []):
        lang = _buyer_lang(u)
        return i18n.t(
            "buyer_request_pick", lang,
            request_type=i18n.t("buyer_request_" + st["data"]["kind"], lang),
            orders=_buyer_order_list(svc.buyer_orders(u), lang),
        )
    return _go(
        phone, "buyer_request_details",
        {"order_id": order_id, "kind": st["data"]["kind"]},
        i18n.t("buyer_request_details", _buyer_lang(u)),
    )

def _step_buyer_request_details(u, phone, st, t, w, media):
    data, lang = dict(st["data"]), _buyer_lang(u)
    message = (t or "").strip()
    if message.casefold() in (
            "skip", "none", "छोड़ें", "वगळा", "এড়িয়ে যান", "தவிர்க்கவும்"):
        message = ""
    if data["kind"] == "change" and not message:
        return i18n.t("buyer_request_details", lang)
    data["message"] = message[:500]
    request_type = i18n.t("buyer_request_" + data["kind"], lang)
    numbers = [data["order_id"]] + re.findall(r"\d+", message)
    return _go(
        phone, "buyer_request_confirm", data,
        buyer_bot.render(
            "buyer_request_confirm", lang, number_values=numbers,
            request_type=request_type, order=data["order_id"],
            details=message or i18n.t("buyer_request_no_details", lang),
        ),
    )

def _buyer_request_confirmation(data, lang):
    details = data.get("message") or i18n.t("buyer_request_no_details", lang)
    numbers = [data["order_id"]] + re.findall(r"\d+", details)
    return buyer_bot.render(
        "buyer_request_confirm", lang, number_values=numbers,
        request_type=i18n.t("buyer_request_" + data["kind"], lang),
        order=data["order_id"], details=details,
    )

def _step_buyer_request_confirm(u, phone, st, t, w, media):
    data, lang = st["data"], _buyer_lang(u)
    answer = buyer_bot.normalize_digits(t).strip()
    if answer in ("2", "no", "नहीं", "नही", "नाही", "নয়", "இல்லை", "வேண்டாம்"):
        _clear(phone)
        return i18n.t("buyer_request_cancelled", lang)
    if answer not in ("1", "yes", "हाँ", "हां", "हो", "होय", "হ্যাঁ", "ஆம்", "ஆமாம்"):
        return _buyer_request_confirmation(data, lang)
    request = svc.buyer_request_order_change(
        u, data["order_id"], data["kind"], data.get("message", ""),
    )
    _clear(phone)
    return buyer_bot.render(
        "buyer_request_sent", lang,
        number_values=[request["request_id"], request["order_id"]],
        request=request["request_id"], order=request["order_id"],
    )

def _step_buyer_reminder_pref_confirm(u, phone, st, t, w, media):
    lang = _buyer_lang(u)
    answer = buyer_bot.normalize_digits(t).strip()
    if answer in ("1", "yes"):
        result = svc.set_buyer_reminders(u, st["data"]["enabled"])
        _clear(phone)
        return i18n.t(
            "buyer_reminders_on" if result["enabled"] else "buyer_reminders_off",
            lang,
        )
    if answer in ("2", "no", "change"):
        _clear(phone)
        return i18n.t("buyer_request_cancelled", lang)
    choice = i18n.t(
        "buyer_reminder_choice_on" if st["data"]["enabled"]
        else "buyer_reminder_choice_off", lang,
    )
    return i18n.t("buyer_reminder_pref_confirm", lang, choice=choice)

# ---------- reading what the user sent: text, voice transcript, photo, PDF ----------
def _ingest(t, media):
    """-> (text, evidence, error). Never pretends a photo, PDF or voice note was understood when it was not."""
    kind = (media or {}).get("kind")
    if kind == "image":
        txt = llm.read_image(media.get("photo_hi") or media.get("photo"))
        if not txt: return None, None, "I could not read that photo clearly. Please send a clearer, well-lit photo, or send a voice note or type the order."
        return (txt + ("\n" + t if t else "")), {"source": "photo", "extracted_text": txt, "photo": media.get("photo"), "media_url": media.get("url")}, None
    if kind == "pdf":
        if not media.get("text"): return None, None, "I could not read any text in that PDF. Please send a photo of the order, a voice note, or type it."
        return (media["text"] + ("\n" + t if t else "")), {"source": "pdf", "extracted_text": media["text"][:3000], "media_url": media.get("url")}, None
    if kind == "voice": return t, {"source": "voice", "transcript": t}, None
    return t, {"source": "text", "text": t}, None

# ---------- new order ----------
def _product_prompt(u=None):
    lang = u["lang"] if u else "en"
    heading = i18n.t("order_product_prompt", lang)
    return heading + "\n" + "\n".join(
        f"{i}. {tpl['label']}" for i, tpl in enumerate(defaults.TEMPLATES.values(), 1)
    ) + "\nReply 0 to go back or 9 for the menu."

def _missing_prompt(u, key):
    mapping = {
        "qty": "order_qty_prompt",
        "offered_price": "order_price_prompt",
        "deadline_days": "order_delivery_prompt",
    }
    return i18n.t(mapping[key], u["lang"]) if key in mapping else ""


def _ask_missing(u, phone, d, missing):
    key, question, _ = missing[0]
    d["missing"], d["awaiting"] = [key], key
    body = _product_prompt(u) if key == "product" else _missing_prompt(u, key)
    return _go(phone, "missing", d, i18n.t("order_missing_start", u["lang"]) + "\n" + body)

def _summary(u, d):
    o = d["order"]
    lang = u["lang"]
    labels = {
        "en": ("Buyer", "Product", "Quantity", "Size", "Colour", "Specifications", "Packaging", "Delivery date", "Delivery location", "Offered price"),
        "hi": ("खरीदार", "सामान", "मात्रा", "साइज़", "रंग", "विवरण", "पैकिंग", "डिलीवरी तिथि", "डिलीवरी स्थान", "प्रति पीस कीमत"),
        "mr": ("खरेदीदार", "उत्पादन", "मात्रा", "आकार", "रंग", "तपशील", "पॅकेजिंग", "डिलिव्हरी तारीख", "डिलिव्हरी ठिकाण", "प्रति नग किंमत"),
        "bn": ("ক্রেতা", "পণ্য", "সংখ্যা", "আকার", "রং", "বিবরণ", "প্যাকেজিং", "ডেলিভারির তারিখ", "ডেলিভারির স্থান", "প্রতি পিস দাম"),
        "ta": ("வாங்குபவர்", "பொருள்", "எண்ணிக்கை", "அளவு", "நிறம்", "விவரங்கள்", "பொதி", "டெலிவரி தேதி", "டெலிவரி இடம்", "ஒரு பொருளுக்கு விலை"),
    }
    name = labels.get(lang, labels["en"])
    rows = [(name[0], d.get("buyer_name")), (name[1], o.get("product")),
            (name[2], f"{o['qty']} pieces" if o.get("qty") else None),
            (name[3], o.get("size")), (name[4], o.get("colour")), (name[5], o.get("specs")),
            (name[6], o.get("packaging")),
            (name[7], (_date(o.get("delivery_date")) or "") + (f" (in {o['deadline_days']} days)" if o.get("deadline_days") else "") or None),
            (name[8], o.get("location")),
            (name[9], f"₹{o['offered_price']} per piece" if o.get("offered_price") else None)]
    txt = i18n.t("order_summary_heading", lang) + "\n\n" + "\n".join(f"{k}: {v}" for k, v in rows if v)
    ev = d.get("evidence") or {}
    if ev.get("source") in ("voice", "photo", "pdf"):
        said = ev.get("transcript") or ev.get("extracted_text") or ""
        heard_labels = {
            "en": ("What I heard", "What I read in the photo", "What I read in the PDF"),
            "hi": ("मैंने सुना", "मैंने फोटो में पढ़ा", "मैंने PDF में पढ़ा"),
            "mr": ("मी ऐकले", "मी फोटोमध्ये वाचले", "मी PDF मध्ये वाचले"),
            "bn": ("আমি শুনেছি", "আমি ছবিতে পড়েছি", "আমি PDF-এ পড়েছি"),
            "ta": ("நான் கேட்டது", "நான் படத்தில் படித்தது", "நான் PDF-ல் படித்தது"),
        }
        labels_for_lang = heard_labels.get(lang, heard_labels["en"])
        heard = labels_for_lang[{"voice": 0, "photo": 1, "pdf": 2}[ev["source"]]]
        txt += f"\n\n({heard}: “{said[:260]}{'…' if len(said) > 260 else ''}”)"
    if d.get("unclear"):
        txt += "\n\n" + "; ".join(d["unclear"][:4])
    txt += "\n\n" + i18n.t("order_confirm_prompt", lang)
    delivery = _date(o.get("delivery_date")) or (
        f"{o['deadline_days']} days" if o.get("deadline_days") else ""
    )
    voice_text = i18n.t(
        "order_summary_voice", lang,
        product=o.get("product") or "",
        qty=o.get("qty") or "",
        price=o.get("offered_price") or "",
        delivery=delivery,
    )
    return VoiceReply(txt, voice_text=voice_text)

def _process(u, phone, d, attempted=None):
    """Understand everything said so far; ask only for what is still missing; otherwise show the summary for confirmation."""
    ex = llm.extract_details(d["parts"]); d["order"], d["unclear"] = ex["order"], ex["unclear"]
    product_key = defaults.detect(d["order"].get("product") or "")
    d["order"]["product"] = defaults.TEMPLATES[product_key]["label"] if product_key else None
    missing = [r for r in REQUIRED if not d["order"].get(r[0])]
    if attempted and missing and missing[0][0] == attempted:
        failures = dict(d.get("failures", {})); failures[attempted] = failures.get(attempted, 0) + 1; d["failures"] = failures
        if failures[attempted] >= 2:
            group_id = d.get("group_id") or u.get("preferred_group_id") or u.get("group_id")
            delivered = svc.handoff(u, group_id, "A buyer needs help completing an order but the bot could not read one of the details. Please contact them.")
            _clear(phone)
            if delivered:
                return "I could not read this after two tries. I have asked your group leader to call you. Reply 1 to start again or 9 for the menu."
            return "I could not read this after two tries. Please ask your group leader to call you. Reply 1 to start again or 9 for the menu."
    elif attempted:
        failures = dict(d.get("failures", {})); failures.pop(attempted, None); d["failures"] = failures
    if missing: return _ask_missing(u, phone, d, missing)
    return _go(phone, "confirm", d, _summary(u, d))

def _group_prompt(phone, d, groups, mode="order"):
    d["group_options"] = [g["id"] for g in groups]
    d["group_mode"] = mode
    lines = [f"{i}. {g['name']}" + (f", {g['village']}" if g.get("village") else "") +
             f" ({g['orders_delivered']} delivered)" for i, g in enumerate(groups, 1)]
    return _go(phone, "group_pick", d, "Which group should receive the order?\n" + "\n".join(lines) + "\nReply 0 to go back or 9 for the menu.")

def change_group(u, phone):
    groups = svc.groups()
    if len(groups) < 2: return "There is only one group available, so no change is needed."
    return _group_prompt(phone, {}, groups, mode="change")

def _start_for_group(u, phone, d):
    groups = svc.groups()
    if not groups: return "No SHG group is set up yet. Please ask the programme team."
    if u["role"] == "buyer":
        chosen = d.get("group_id") or u.get("preferred_group_id") or svc.preferred_group(u)
        if len(groups) == 1:
            chosen = groups[0]["id"]
            svc.set_preferred_group(u, chosen)
        if chosen not in {g["id"] for g in groups}:
            return _group_prompt(phone, d, groups)
        d["group_id"] = chosen
    if d.get("ingest_error"):
        return _go(phone, "details", d, d["ingest_error"] + "\n\nPlease type the order details instead. Reply 0 to go back or 9 for the menu.")
    if d["parts"]: return _process(u, phone, d)
    if u["role"] == "leader":
        return _go(phone, "buyer_name", d, "First, what is the buyer's or business's name?")
    details = i18n.t("order_details_prompt", u["lang"])
    return _go(phone, "details", d, details + "\nReply 0 to go back or 9 for the menu.")

def _start_order(u, phone, t, media):
    if u["role"] == "buyer" and buyer_bot.detect_intent(t) == "reorder":
        return _start_reorder(u, phone, t)
    d = {"parts": [], "evidence": None, "buyer_name": u.get("name") if u["role"] == "buyer" else None}
    if t or media:
        txt, ev, err = _ingest(t, media)
        if err:
            if u["role"] == "buyer":
                d["ingest_error"] = err
                groups = svc.groups()
                chosen = u.get("preferred_group_id") or svc.preferred_group(u)
                if len(groups) > 1 and chosen not in {g["id"] for g in groups}:
                    return _group_prompt(phone, d, groups)
                return _go(phone, "details", d, err + "\n\nPlease type the order details instead. Reply 0 to go back or 9 for the menu.")
            _go(phone, "buyer_name", d, ""); return err + "\n\nFirst, who is the buyer (person or business)?"
        d["parts"], d["evidence"] = [txt], ev
    if u["role"] == "buyer": return _start_for_group(u, phone, d)
    return _go(phone, "buyer_name", d, "Sure! Let's create a new order.\n\nFirst, who is the buyer (person or business)?")

def _step_buyer_name(u, phone, st, t, w, media):
    d = st["data"]; name = (t or "").strip()[:60]
    if not name: return "Please tell me the buyer's name or business name."
    d["buyer_name"] = name
    if d["parts"]: return _process(u, phone, d)
    return _go(phone, "details", d, "Now share the order details. You can send text, a voice note, a photo or PDF. Reply 0 to go back or 9 for the menu.")

def _step_details(u, phone, st, t, w, media):
    d = st["data"]; txt, ev, err = _ingest(t, media)
    if err: return err
    if not (txt or "").strip(): return "Please send the order details as a voice note, photo, PDF or text."
    d["parts"], d["evidence"] = [txt], ev
    return _process(u, phone, d)

def _step_missing(u, phone, st, t, w, media):
    d = st["data"]; txt, ev, err = _ingest(t, media)
    if err: return err
    miss = d.get("missing", [])
    if not miss: return _start_for_group(u, phone, d)
    key = miss[0]
    if key == "product":
        options = list(defaults.TEMPLATES)
        if (txt or "").strip().isdigit():
            idx = int(txt.strip()) - 1
            product_key = options[idx] if 0 <= idx < len(options) else None
        else:
            product_key = defaults.detect(txt or "")
        if product_key:
            d["parts"] = d["parts"] + [f"Product: {defaults.TEMPLATES[product_key]['label']}"]
        return _process(u, phone, d, attempted=key)
    n = _num(txt)
    lab = next(x for x in REQUIRED if x[0] == key)
    d["parts"] = d["parts"] + [lab[2].format(n=n) if lab[2] and n else str(txt)]
    return _process(u, phone, d, attempted=key)

def _step_edit(u, phone, st, t, w, media):
    d = st["data"]; txt, ev, err = _ingest(t, media)
    if err: return err
    d["parts"] = d["parts"] + [f"Correction from the buyer: {txt}"]; d["failures"] = {}
    return _process(u, phone, d)

def _step_confirm(u, phone, st, t, w, media):
    d, a = st["data"], " ".join((t or "").strip().lower().split())
    if a in YES: return _place(u, phone, d)
    if a in EDIT: return _go(phone, "edit", d, "No problem. What would you like to change? For example: quantity 250, or price 65, or delivery 20 November.")
    if a in NO or a in STOP:
        _clear(phone); _save(phone, "menu", {})
        return "Okay, the order was not placed. Reply 1 to start another order or 9 for the menu."
    return "Please reply with:\n1. Confirm order\n2. Edit details\n3. Cancel order"


def _step_voice_confirm(u, phone, st, t, w, media):
    data = st["data"]
    answer = " ".join((t or "").strip().lower().split())
    if answer in YES:
        _save(phone, data.get("prior_step"), data.get("prior_data") or {})
        transcript = data["transcript"]
        result = handle(u, phone, transcript, transcript.lower().split(),
                        {"kind": "voice", "voice_confirmed": True})
        return result if result is not None else VoiceReplay(transcript)
    if answer in NO or answer in STOP:
        _save(phone, data.get("prior_step"), data.get("prior_data") or {})
        return i18n.t("voice_repeat", u["lang"])
    return i18n.t("voice_confirmation", u["lang"], text=data["transcript"])

def _step_group_pick(u, phone, st, t, w, media):
    d = st["data"]
    if not (t or "").strip().isdigit(): return _group_prompt(phone, d, svc.groups(), d.get("group_mode", "order"))
    idx = int(t.strip()) - 1
    ids = d.get("group_options", [])
    if not 0 <= idx < len(ids): return _group_prompt(phone, d, svc.groups(), d.get("group_mode", "order"))
    group_id = ids[idx]
    svc.set_preferred_group(u, group_id)
    if d.get("group_mode") == "change":
        _clear(phone); _save(phone, "menu", {})
        group = next(g for g in svc.groups() if g["id"] == group_id)
        return f"Your selected group is {group['name']}. Reply 1 to place an order or 9 for the menu."
    d["group_id"] = group_id
    if d.get("group_mode") == "submit": return _place(u, phone, d, group_id)
    u["preferred_group_id"] = group_id
    return _start_for_group(u, phone, d)

def _step_repeat_confirm(u, phone, st, t, w, media):
    d, answer = st["data"], " ".join(
        buyer_bot.normalize_digits(t).strip().lower().split()
    )
    if answer in YES: return _place(u, phone, d, d.get("group_id"))
    if answer in EDIT:
        _clear(phone)
        return _start_order(u, phone, "", None)
    if answer in NO or answer in STOP:
        _clear(phone); _save(phone, "menu", {})
        return i18n.t("buyer_request_cancelled", _buyer_lang(u))
    if d.get("source_order_id"):
        return _reorder_prompt(u, phone, d["source_order_id"])
    return i18n.t(
        "buyer_reorder_confirm", _buyer_lang(u),
        previous=d.get("source_order_id", 0), product=d["order"].get("product") or "Order",
        quantity=d["order"].get("qty") or 0, price=d["order"].get("offered_price") or 0,
        days=d["order"].get("deadline_days") or 0,
        details=i18n.t("buyer_reorder_details", _buyer_lang(u),
                       size=d["order"].get("size") or "-",
                       colour=d["order"].get("colour") or "-",
                       specs=d["order"].get("specs") or d["order"].get("specifications") or "-",
                       location=d["order"].get("location") or d["order"].get("delivery_address") or "-",
                       packaging=d["order"].get("packaging") or "-",
                       date=d["order"].get("delivery_date") or "-"),
    )

def _money(x): return f"{D(str(x)):.2f}".rstrip("0").rstrip(".")
def _pricing_block(r, offered):
    p, off = r["price"], D(str(offered)); floor = D(p["per_unit"]["floor"]); lines = [f"Per piece: materials ₹{_money(p['per_unit']['material'])}, labour ₹{_money(p['per_unit']['labour'])}, overhead ₹{_money(p['per_unit']['overhead'])}, minimum group margin ₹{_money(p['per_unit']['minimum_margin'])}.",
                                                                                 f"Minimum sustainable price: ₹{_money(floor)} per piece", f"Offered price: ₹{_money(off)} per piece"]
    if p["below_floor"]: lines.append(f"⚠️ Shortfall: ₹{_money(p['per_unit']['shortfall'])} per piece (₹{_money(p['order_total']['shortfall'])} for this order). Estimated average effective hourly earning, based on configured total labor minutes: ₹{_money(D(p['effective_hourly_at_offer']))}/hour against a fair-wage target of ₹{_money(D(p['target_hourly']))}/hour.")
    else: lines.append("✅ The offer covers the minimum sustainable price.")
    lines.append("Delivery: " + ("✅ the group has the skills and capacity to deliver on time." if r["feasible"] else "⚠️ " + "; ".join(r["issues"])))
    if not r["feasible"] and r.get("options"):
        lines.append("Ways to make it work:"); lines += [f"{i}. {x['label']}" for i, x in enumerate(r["options"], 1)]
    return "\n".join(lines), p["below_floor"], p["suggested_counter"]

def _place(u, phone, d, group_id=None):
    o = dict(d["order"]); o["buyer_name"] = d["buyer_name"]
    g = svc.groups()
    if not g: return "No SHG group is set up yet. Please ask the programme team."
    if u["role"] == "buyer":
        group_id = group_id or d.get("group_id") or u.get("preferred_group_id") or svc.preferred_group(u)
        if not group_id and len(g) == 1: group_id = g[0]["id"]
        if not group_id or group_id not in {group["id"] for group in g}:
            return _group_prompt(phone, d, g, mode="submit")
    else:
        group_id = u["group_id"]
    v = svc.submit_order(u, group_id, "\n".join(d.get("parts", [])), pre={"order": o, "unclear": d.get("unclear", []), "evidence": d.get("evidence")})
    if u["role"] != "leader":
        _clear(phone)
        return i18n.t("order_placed", u["lang"], order=v["id"], group=v["group"])
    r = svc.review(u, v["id"]); block, under, counter = _pricing_block(r, o["offered_price"])
    opts = ([("quote_auto", f"Send a counteroffer of ₹{counter} per piece")] if under else [("quote_auto", f"Accept the offered price (send quote ₹{o['offered_price']})")]) + [("quote_own", "Send a quote at my own price"), ("later", "Review it later")]
    return _go(phone, "after_submit", {"oid": v["id"], "opts": [k for k, _ in opts], "auto": str(counter if under else o["offered_price"])},
               f"✅ Order #{v['id']} for {d['buyer_name']} is recorded.\n\nHere is the price and delivery check (worked out by fixed calculations, not by AI):\n\n{block}\n\nThe group decides. What would you like to do?\n{_opts(opts)}")

def _step_after_submit(u, phone, st, t, w, media):
    d = st["data"]; normalized = " ".join((t or "").strip().lower().split())
    k = _choose(d["opts"], t)
    if not k:
        if any(phrase in normalized for phrase in ("send quote", "accept quote", "quote at suggested")):
            k = "quote_auto" if "quote_auto" in d["opts"] else None
        elif any(phrase in normalized for phrase in ("own price", "my price", "different price")):
            k = "quote_own" if "quote_own" in d["opts"] else None
        elif "later" in normalized:
            k = "later" if "later" in d["opts"] else None
    if k:
        return _leader_do(u, phone, d, k, t)
    return "Say the option you want: " + _opts(
        [(key, key.replace("_", " ")) for key in d["opts"]]
    )

# ---------- leader: price actions on an order ----------
def _leader_do(u, phone, d, k, t):
    oid = d["oid"]
    if k == "later": _clear(phone); return f"Okay. Order #{oid} is on your dashboard. Send MENU to review it later."
    if k == "quote_own": return _go(phone, "quote_price", d, "What price per piece (in ₹) should I quote?")
    if k == "quote_auto":
        order = _mine(u, oid); price = d["auto"]
        total = _money(D(str(price)) * D(str(order["order"]["qty"])))
        return _go(phone, "quote_confirm", {"oid": oid, "price": str(price), "total": total},
                   i18n.t("quote_confirm", u["lang"], order=oid, price=price, total=total))
    return _quote(u, phone, oid, None)

def _quote(u, phone, oid, price, override_reason=None, guardrail_alert=True):
    try:
        v = svc.quote(u, oid, price, override_reason, guardrail_alert)
    except svc.Err as error:
        if error.code != 428:
            raise
        return _go(
            phone, "quote_override_reason", {"oid": oid, "price": price},
            error.msg + "\n\n" + i18n.t("price_override_reason_again", u["lang"]),
        )
    _clear(phone)
    tail = f"\n\nWhen the buyer agrees, send ACCEPT {oid}." if _on_behalf(oid) else "\n\nThe buyer has been sent this quote."
    return f"✅ Quote of ₹{v['quote']} per piece recorded for order #{oid}." + tail
def _on_behalf(oid):
    with db.S() as s: o = s.get(db.Order, oid); return bool(o and o.data.get("on_behalf"))
def _mine(u, oid): return next((x for x in svc.my_orders(u) if x["id"] == oid), None)

def _step_quote_price(u, phone, st, t, w, media):
    n = _num(t)
    if not n: return "Please send just the price per piece in rupees, for example 85."
    oid = st["data"]["oid"]; order = _mine(u, oid)
    if not order: return i18n.t("invalid_choice", u["lang"])
    total = _money(D(str(n)) * D(str(order["order"]["qty"])))
    return _go(phone, "quote_confirm", {"oid": oid, "price": str(n), "total": total},
               i18n.t("quote_confirm", u["lang"], order=oid, price=n, total=total))

def _step_quote_confirm(u, phone, st, t, w, media):
    answer = (t or "").strip()
    if answer.lower() in ("1", "yes"): return _quote(u, phone, st["data"]["oid"], st["data"]["price"])
    if answer.lower() in ("2", "no", "change"): return _open(u, phone, st["data"]["oid"], "Okay, the quote was not sent.")
    return i18n.t("invalid_choice", u["lang"]) + "\n" + i18n.t(
        "quote_confirm", u["lang"], order=st["data"]["oid"],
        price=st["data"]["price"], total=st["data"]["total"])

def _step_quote_override_reason(u, phone, st, t, w, media):
    reason = str(t or "").strip()
    if not reason or len(reason) > 300:
        return i18n.t("price_override_reason_again", u["lang"])
    return _quote(
        u, phone, st["data"]["oid"], st["data"].get("price"), reason,
        guardrail_alert=False,
    )

# ---------- check an existing order ----------
def _card(u, v):
    o, st = v["order"], i18n.status_label(v["status"], u["lang"]); rows = [f"Order #{v['id']} - {_name(v)}", f"Status: {st}", f"Quantity: {o['qty']} pieces", f"Offered price: ₹{o['offered_price']} per piece"]
    if v.get("quote"): rows.append(f"Quote: ₹{v['quote']} per piece")
    when = _date(o.get("delivery_date")); rows.append("Delivery by: " + (when or f"{o['deadline_days']} days from the order date"))
    if u["role"] == "buyer": return "\n".join(rows + ([f"Work completed: {v['progress_pct']}%"] if v.get("progress_pct") else []))
    prog = v.get("progress") or {}; prs = prog.get("rows", [])
    if prs: rows.append(f"Work completed: {sum(r['done'] for r in prs)} of {sum(r['units'] for r in prs)} task pieces ({int(100 * sum(r['done'] for r in prs) / max(1, sum(r['units'] for r in prs)))}%)")
    pend = [r for r in prs if r["done"] < r["units"]]
    if pend: rows.append("Pending tasks: " + "; ".join(f"{r['name']} {r['stage']} {r['done']}/{r['units']}" for r in pend[:6]))
    ql = v.get("quality") or []
    if ql: rows.append(f"Quality reviews: {sum(x['status'] == 'pending' for x in ql)} waiting, {sum(x['status'] == 'passed' for x in ql)} passed, {sum(x['status'] == 'rework' for x in ql)} need rework")
    issues = [d for d in v.get("disputes", []) if d.get("open")]
    rows.append(f"Unresolved issues: {len(issues)} open pay dispute(s)" if issues else "Unresolved issues: none")
    if v.get("unclear"): rows.append("Unclear details: " + "; ".join(v["unclear"][:3]))
    return "\n".join(rows)

def _check(u, phone):
    rows = svc.my_orders(u)
    if not rows:
        return _go(phone, "menu", {}, "You have no orders yet.\n1. Place a new order\n2. Check an existing order\nReply 9 for the menu.")
    if len(rows) == 1: _clear(phone); return _card(u, rows[0]) + "\n\nSend MENU for more options."
    rows = rows[:10]
    return _go(phone, "check_pick", {"ids": [v["id"] for v in rows]},
               "Which order would you like to check?\n\n" + "\n".join(f"{i}. {_line(v, u['lang'])}" for i, v in enumerate(rows, 1)))

def _step_check_pick(u, phone, st, t, w, media):
    ids = st["data"].get("ids", [])
    number = _num(t)
    if not number or not 1 <= number <= len(ids):
        return i18n.t("invalid_choice", u["lang"]) + "\n" + "\n".join(f"{i}. #{oid}" for i, oid in enumerate(ids, 1))
    v = _mine(u, ids[number - 1])
    if not v: return i18n.t("invalid_choice", u["lang"])
    _clear(phone); return _card(u, v) + "\n\nSend MENU for more options."

# ---------- leader: review and manage ----------
def _leader_orders(u, phone, bucket="all"):
    rows = svc.my_orders(u)
    if bucket == "new": rows = [v for v in rows if v["status"] == "submitted"]
    elif bucket == "active": rows = [v for v in rows if v["status"] in ("accepted", "planned", "in_production", "payout_pending", "settled", "ready_for_delivery", "dispatched", "partially_delivered", "blocked")]
    elif bucket == "samples": rows = [v for v in rows if any(q.get("status") == "pending" for q in v.get("quality", []))]
    elif bucket == "payments": rows = [v for v in rows if v["status"] == "payout_pending"]
    if not rows:
        return _go(phone, "menu", {}, "There are no orders in this list right now. Send 9 for the menu.")
    rows = rows[:10]
    return _go(phone, "review_pick", {"ids": [v["id"] for v in rows]},
               "Choose an order to open:\n\n" + "\n".join(f"{i}. {_line(v, u['lang'])}" for i, v in enumerate(rows, 1)))

def _review(u, phone):
    return _leader_orders(u, phone)

def _actions(v):
    s = v["status"]; back = ("back", "Back to the order list")
    if s == "submitted": return [("quote_auto", "Send a quote at the suggested price"), ("quote_own", "Send a quote at my own price"), back]
    if s == "quoted": return ([("accept_for_buyer", "Record that the buyer accepted")] if _on_behalf(v["id"]) else []) + [("quote_own", "Change the quote"), back]
    if s == "accepted": return [("plan", "Propose a work plan"), back]
    if s == "planned": return [("start", "Approve the plan and start production"), ("plan", "Propose a new plan"), back]
    if s == "in_production": return [("progress", "Show progress"), ("risk", "Check deadline risk"), ("payout", "Prepare the payout proposal"), back]
    if s == "payout_pending": return [("approve", "Approve the payout")] + ([("resolve", "Resolve a pay dispute")] if any(d.get("open") for d in v.get("disputes", [])) else []) + [back]
    return [back]

def _open(u, phone, oid, extra=""):
    v = _mine(u, oid)
    if not v: _clear(phone); return "I could not find that order."
    txt = _card(u, v); acts = _actions(v); sug = None
    if v["status"] == "submitted":
        r = svc.review(u, oid); block, under, counter = _pricing_block(r, v["order"]["offered_price"]); txt += "\n\n" + block; sug = str(counter if under else v["order"]["offered_price"])
        acts[0] = ("quote_auto", f"Send a quote at ₹{sug} per piece")
    if v["status"] == "planned" and v.get("plan"):
        pl = v["plan"]; txt += "\n\nProposed work:\n" + "\n".join(f"{x['name']}: {x['stage']} × {x['units']} (₹{x['expected_pay']})" for x in pl["assignments"]) + ("\n⚠️ " + "; ".join(pl["issues"]) if pl["issues"] else "")
    pend = [x for x in v.get("quality", []) if x["status"] == "pending"]
    if v["status"] == "in_production" and pend:
        txt += "\n\nSamples are waiting for you:\n" + "\n".join(f"{x['name']} ({x['stage']}): " + screening.describe(x.get("screening")) for x in pend)
        txt += "\nSend PASS <order> <name>, or REWORK <order> <name> <pieces> <reason>. CHECKLIST <order> shows the buyer's checklist."
    return _go(phone, "review_act", {"oid": oid, "opts": [k for k, _ in acts], "auto": sug}, (extra + "\n\n" if extra else "") + txt + f"\n\nWhat would you like to do?\n{_opts(acts)}")

def _step_review_pick(u, phone, st, t, w, media):
    ids = st["data"].get("ids", [])
    number = _num(t)
    if not number or not 1 <= number <= len(ids):
        return i18n.t("invalid_choice", u["lang"]) + "\n" + "\n".join(f"{i}. #{oid}" for i, oid in enumerate(ids, 1))
    return _open(u, phone, ids[number - 1])

def _risk_text(r):
    head = f"{r['done']} of {r['needed']} pieces finished through every stage, {r['days_left']} day(s) left. Slowest stage: {r['slowest_stage']} ({r['per_day']} pieces/day). Projected {r['projected']}."
    return head + ("\nOn time." if not r["shortfall"] else f"\nShort by {r['shortfall']} pieces. Options (you and the group decide):\n- " + "\n- ".join(r["options"]))

def _step_review_act(u, phone, st, t, w, media):
    d = st["data"]; k = _choose(d["opts"], t) if (t or "").strip().isdigit() else None
    if not k: return "Please reply with a number from the list, or send MENU."
    oid = d["oid"]
    if k == "back": return _review(u, phone)
    if k == "quote_own": return _go(phone, "quote_price", {"oid": oid}, "What price per piece (in ₹) should I quote?")
    if k == "resolve": return _go(phone, "resolve_note", {"oid": oid}, "Please tell me how this dispute was resolved (a short note).")
    msg = ""
    if k == "quote_auto":
        order = _mine(u, oid); price = d.get("auto")
        total = _money(D(str(price)) * D(str(order["order"]["qty"])))
        return _go(phone, "quote_confirm", {"oid": oid, "price": str(price), "total": total},
                   i18n.t("quote_confirm", u["lang"], order=oid, price=price, total=total))
    elif k == "accept_for_buyer": svc.accept_quote(u, oid); msg = "✅ Recorded: the buyer accepted the quote."
    elif k == "plan": svc.plan(u, oid); msg = "✅ A work plan is proposed below. Nothing starts until you approve it."
    elif k == "start":
        order = _mine(u, oid); members = len({a["member"] for a in order.get("plan", {}).get("assignments", [])})
        return _go(phone, "start_confirm", {"oid": oid, "members": members},
                   i18n.t("start_confirm", u["lang"], order=oid, members=members))
    elif k == "progress": rows = (_mine(u, oid) or {}).get("progress", {}).get("rows", []); msg = "\n".join(f"{r['name']}: {r['stage']} {r['done']}/{r['units']}" for r in rows) or "No work has been planned yet."
    elif k == "risk": msg = _risk_text(svc.risk(u, oid, None))
    elif k == "payout":
        preview = svc.payout_preview(u, oid)
        lines = "\n".join(f"{line['name']} — {i18n.stage(line['stage'], u['lang'])}: {line['accepted']} accepted, {line['pending']} rework, ₹{line['total_expected']}" for line in preview["lines"])
        return _go(phone, "payout_confirm", {"oid": oid},
                   i18n.t("payout_confirm", u["lang"], order=oid, lines=lines, total=preview["total"]))
    elif k == "approve":
        order = _mine(u, oid); payout = order.get("payout") or {}
        units = sum(int(line["accepted"]) + int(line.get("pending", 0)) for line in payout.get("lines", []))
        return _go(phone, "payout_approve_confirm", {"oid": oid},
                   i18n.t("leader_payout_confirm", u["lang"], order=oid,
                          amount=payout.get("total", "0"), units=units))
    return _open(u, phone, oid, msg)

def _step_start_confirm(u, phone, st, t, w, media):
    oid = st["data"]["oid"]
    if (t or "").strip().lower() in ("1", "yes"):
        svc.start(u, oid)
        return _open(u, phone, oid, "✅ Production started. Every member has received a task choice.")
    if (t or "").strip().lower() in ("2", "no", "change"): return _open(u, phone, oid, "Okay, production has not started.")
    return i18n.t("invalid_choice", u["lang"]) + "\n" + i18n.t(
        "start_confirm", u["lang"], order=oid, members=st["data"]["members"])

def _step_payout_confirm(u, phone, st, t, w, media):
    oid = st["data"]["oid"]
    if (t or "").strip().lower() in ("1", "yes"):
        proposal = svc.propose_payout(u, oid, None)
        return _open(u, phone, oid, f"✅ Payout proposal sent for member review. Total: ₹{proposal['payout']['total']}.")
    if (t or "").strip().lower() in ("2", "no", "change"): return _open(u, phone, oid, "Okay, the payout was not proposed.")
    preview = svc.payout_preview(u, oid)
    lines = "\n".join(f"{line['name']} — {i18n.stage(line['stage'], u['lang'])}: {line['accepted']} accepted, {line['pending']} rework, ₹{line['total_expected']}" for line in preview["lines"])
    return i18n.t("invalid_choice", u["lang"]) + "\n" + i18n.t(
        "payout_confirm", u["lang"], order=oid, lines=lines, total=preview["total"])

def _step_payout_approve_confirm(u, phone, st, t, w, media):
    oid = st["data"]["oid"]
    if (t or "").strip().lower() in ("1", "yes"):
        result = svc.approve_payout(u, oid)
        return _open(u, phone, oid, f"✅ Your approval is recorded. Order status: {i18n.status_label(result['status'], u['lang'])}.")
    if (t or "").strip().lower() in ("2", "no", "change"): return _open(u, phone, oid, "Okay, payout approval was not recorded.")
    return i18n.t("invalid_choice", u["lang"])

def _step_resolve_note(u, phone, st, t, w, media):
    oid = st["data"]["oid"]; o = _mine(u, oid); i = next((k for k, x in enumerate((o or {}).get("disputes", [])) if x["open"]), None)
    if i is None: return _open(u, phone, oid, "There is no open dispute on this order.")
    svc.resolve_dispute(u, oid, i, (t or "resolved by leader")[:300]); return _open(u, phone, oid, "✅ Dispute resolved and recorded.")

# ---------- member: assigned work ----------
WORK = [("accept", "Accept a task"), ("done", "Report work done"), ("sample", "Send a sample photo"), ("decline", "Decline a task"), ("issue", "Report a problem or delay"), ("back", "Back to the menu")]
def _work(u, phone):
    ts = svc.tasks(u)
    if not ts:
        return _go(phone, "menu", {}, "You have no assigned work right now. Reply 2 to check earnings or 9 for the menu.")
    lines = "\n".join(i18n.t("task_line", u["lang"], o=x["order_id"], stage=i18n.stage(x["stage"], u["lang"]), n=x["units"], pay=x["expected_pay"], done=x["done"], st=x["status"].replace("_", " ")) for x in ts)
    return _go(phone, "work_menu", {}, f"Your assigned work:\n\n{lines}\n\nWhat would you like to do?\n{_opts(WORK)}")

ACT_STATUS = {"accept": ("planned", "in_production"), "done": ("in_production",), "sample": ("in_production",), "decline": ("accepted", "planned"), "issue": ("planned", "in_production", "accepted")}
def _after_order(u, phone, act, oid):
    if act == "accept": svc.accept_task(u, oid); _clear(phone); return f"✅ " + i18n.t("task_accepted", u["lang"], o=oid) + " Send MENU for more options."
    if act == "decline": svc.decline(u, oid); _clear(phone); return i18n.t("declined", u["lang"]) + " Send MENU for more options."
    if act == "done": return _go(phone, "work_pieces", {"oid": oid}, f"How many pieces did you finish just now for order #{oid}?")
    if act == "sample": return _go(phone, "work_sample", {"oid": oid}, f"Please send a clear photo of your first finished piece for order #{oid}. You can add a short note with it.")
    return _go(phone, "work_issue", {"oid": oid}, f"Please tell me the problem for order #{oid} (for example: more material needed, or I will be late). You can send a voice note.")

def _step_work_menu(u, phone, st, t, w, media):
    act = _choose([k for k, _ in WORK], t) if (t or "").strip().isdigit() else None
    if not act: return "Please reply with a number from the list, or send MENU."
    if act == "back": _clear(phone); _save(phone, "menu", {}); return _welcome(u)
    rows = [x for x in svc.tasks(u) if x["status"] in ACT_STATUS[act]]
    if not rows:
        _save(phone, "menu", {})
        return {"accept": "There is no task waiting for you to accept.", "done": "None of your orders is in production yet.", "sample": "None of your orders is in production yet.", "decline": "You can only decline a task before production starts, and there is none like that now.", "issue": "You have no active task to report on."}[act] + " Reply 2 to check earnings or 9 for the menu."
    ids = list(dict.fromkeys(x["order_id"] for x in rows))
    if len(ids) == 1: return _after_order(u, phone, act, ids[0])
    return _go(phone, "work_order", {"act": act, "ids": ids},
               "Choose an order:\n" + "\n".join(f"{i}. Order #{oid}" for i, oid in enumerate(ids, 1)))

def _step_work_order(u, phone, st, t, w, media):
    d = st["data"]; n = _num(t)
    if not n or not 1 <= n <= len(d["ids"]):
        return i18n.t("invalid_choice", u["lang"]) + "\n" + "\n".join(f"{i}. Order #{oid}" for i, oid in enumerate(d["ids"], 1))
    return _after_order(u, phone, d["act"], d["ids"][n - 1])

def _step_work_pieces(u, phone, st, t, w, media):
    n = _num(t)
    if not n: return "Please send just a number, for example 20."
    r = svc.report_done(u, st["data"]["oid"], n); _clear(phone)
    return i18n.t("done_ok", u["lang"], n=r["done"], tot=r["units"], stage=i18n.stage(r["stage"], u["lang"]), o=r["order_id"]) + " Send MENU for more options."

def _step_work_sample(u, phone, st, t, w, media):
    if not media or media.get("kind") != "image": return "Please send a photo of your finished piece."
    oid = st["data"]["oid"]; result = svc.submit_sample(u, oid, (t or "")[:200], media.get("photo")); _clear(phone)
    sc = result.get("screening") or {}
    if sc.get("status") == "retake":
        message = "✅ Photo received.\nPlease send the photo again. " + sc.get("summary", "It is not clear enough.") + " " + sc.get("tip", "") + "\nSend 9 for the menu."
        if result.get("measuring_card_tip"):
            message += "\n" + i18n.t("measuring_card_tip", u["lang"], url=result["measuring_card_url"])
        return message
    message = i18n.t("sample_ok", u["lang"], o=oid, photo=" (photo)") + " The leader will make the final check. Send 9 for the menu."
    if result.get("measuring_card_tip"):
        message += "\n" + i18n.t("measuring_card_tip", u["lang"], url=result["measuring_card_url"])
    return message

def _step_work_issue(u, phone, st, t, w, media):
    if not (t or "").strip(): return "Please describe the problem in words or a voice note."
    svc.report_issue(u, st["data"]["oid"], t); _clear(phone); return "✅ I have told your leader. She will decide what to do next. Send MENU for more options."

# ---------- member: earnings ----------
def _earn(u, phone):
    es = svc.earnings(u)
    if not es:
        return _go(phone, "menu", {}, i18n.t("no_earn", u["lang"]) + " Reply 1 to check work or 9 for the menu.")
    txt = "Your earnings:\n\n" + "\n\n".join(f"Order #{e['order_id']}: {e['explain']}" for e in es) + "\n\n(These figures come from the recorded work and the approved rate card. A machine does not decide your pay.)"
    pend = next((e for e in es if e["status"] == "payout_pending" and not e["approved_by_me"]), None)
    if not pend: _clear(phone); return txt + "\n\nSend MENU for other options."
    return _go(phone, "earn_act", {"oid": pend["order_id"]}, txt + f"\n\nThe payout for order #{pend['order_id']} is waiting for you.\n1. I agree, approve it\n2. I disagree, raise a dispute\n3. Back to the menu")

def _step_earn_act(u, phone, st, t, w, media):
    a, oid = (t or "").strip(), st["data"]["oid"]
    if a == "1": v = svc.approve_payout(u, oid); _clear(phone); return i18n.t("thanks", u["lang"], st=v["status"].replace("_", " "))
    if a == "2": return _go(phone, "earn_reason", st["data"], "I am sorry about that. Please tell me what looks wrong (for example, the count of pieces). The payment waits until your leader looks at it.")
    if a == "3": _clear(phone); _save(phone, "menu", {}); return _welcome(u)
    return "Please reply 1, 2 or 3."
def _step_earn_reason(u, phone, st, t, w, media):
    if not (t or "").strip(): return "Please tell me what looks wrong, in words or a voice note."
    svc.dispute(u, st["data"]["oid"], t); _clear(phone); return i18n.t("disputed", u["lang"]) + " Send MENU for more options."

# ---------- menu ----------
def _step_menu(u, phone, st, t, w, media):
    k = _choose([x for x, _ in MENUS[u["role"]]], t)
    if not k:
        if media.get("kind") == "voice":
            return i18n.t("voice_help", u["lang"]) + "\n" + _menu_text(u["role"], u["lang"], u)
        return i18n.t("invalid_choice", u["lang"]) + "\n" + _menu_text(u["role"], u["lang"], u)
    return _run(u, phone, k)

def _step_leader_more(u, phone, st, t, w, media):
    choice = (t or "").strip()
    if choice == "1": return _run(u, phone, "dashboard")
    if choice == "2": return _review(u, phone)
    if choice == "9": return _menu(u, phone)
    return i18n.t("invalid_choice", u["lang"]) + "\n" + i18n.t("leader_more", u["lang"])

def _run(u, phone, k):
    if k == "new":
        return _leader_orders(u, phone, "new") if u["role"] == "leader" else _start_order(u, phone, "", None)
    if u["role"] == "leader":
        if k == "check": return _leader_orders(u, phone, "active")
        if k == "samples": return _leader_orders(u, phone, "samples")
        if k == "payments": return _leader_orders(u, phone, "payments")
        if k == "more": return _go(phone, "leader_more", {}, i18n.t("leader_more", u["lang"]))
    if k == "report": return _work(u, phone)
    if k == "talk":
        group_id = u.get("group_id") or u.get("preferred_group_id")
        if not svc.handoff(u, group_id, "A user asked to talk with their group."):
            return i18n.t("talk_unavailable", u["lang"])
        return i18n.t("talk_requested", u["lang"])
    if k == "dashboard":
        link = svc.issue_magic_link(u["phone"])
        message = i18n.t("dashboard_link", u["lang"])
        return message + "\n" + link["url"] if link.get("url") else i18n.t("dashboard_unavailable", u["lang"])
    return {"check": _check, "review": _review, "work": _work, "earn": _earn}[k](u, phone)

def _step_expired(u, phone, st, t, w, media):
    a = " ".join((t or "").strip().lower().split())
    d = st["data"]
    if a in YES:
        _save(phone, d["previous_step"], d["flow"])
        return "Your earlier draft is restored. Please continue with the current question, or reply 0 to go back / 9 for the menu."
    if a == "2" or a in NO:
        _clear(phone); _save(phone, "menu", {})
        return _welcome(u)
    return "Welcome back. Your previous order draft expired. Reply 1 to continue it or 2 to start fresh."

def _step_cancel_confirm(u, phone, st, t, w, media):
    a = " ".join((t or "").strip().lower().split())
    d = st["data"]
    if a in YES:
        _clear(phone); _save(phone, "menu", {})
        return "Okay, the current step was cancelled. Reply 1 to start again or 9 for the menu."
    if a == "2" or a in NO:
        _save(phone, d["previous_step"], d["flow"])
        return "Kept your current work. Continue with the question, or reply 0 to go back / 9 for the menu."
    return "Cancel this step? Reply 1 to cancel or 2 to continue."

def _step_cancel_from_menu(u, phone, st, t, w, media):
    return _step_cancel_confirm(u, phone, st, t, w, media)

def _back(u, phone, st):
    step, data = st["step"], st["data"]
    if step == "buyer_request_confirm":
        return _go(phone, "buyer_request_details",
                   {k: v for k, v in data.items() if k != "message"},
                   i18n.t("buyer_request_details", _buyer_lang(u)))
    if step in ("buyer_quote_missing", "buyer_quote_confirm",
                "buyer_reorder_pick", "buyer_request_pick",
                "buyer_request_details", "buyer_reminder_pref_confirm"):
        return _menu(u, phone)
    if step in ("missing", "details"):
        return _go(phone, "details", data, "Please share the order details again. Reply 0 to go back or 9 for the menu.")
    if step == "confirm":
        return _go(phone, "edit", data, "What would you like to change? Reply 0 to return to the summary or 9 for the menu.")
    if step == "edit":
        return _go(phone, "confirm", data, _summary(u, data))
    if step == "group_pick":
        if data.get("group_mode") == "change":
            _clear(phone); _save(phone, "menu", {}); return _welcome(u)
        return _go(phone, "details", data, "Tell me the order details. Reply 0 to go back or 9 for the menu.")
    if step == "repeat_confirm":
        _clear(phone); _save(phone, "menu", {}); return _welcome(u)
    if step == "work_order": return _work(u, phone)
    if step in ("work_pieces", "work_sample", "work_issue"): return _work(u, phone)
    if step == "earn_reason": return _earn(u, phone)
    if step in ("quote_price", "quote_override_reason", "review_act"): return _open(u, phone, data.get("oid", 0))
    if step == "resolve_note": return _open(u, phone, data.get("oid", 0))
    if step == "review_pick": return _welcome(u)
    if step == "check_pick": return _welcome(u)
    if step == "after_submit": return _review(u, phone)
    if step == "earn_act": return _earn(u, phone)
    _clear(phone); _save(phone, "menu", {})
    return _welcome(u)

def _menu(u, phone):
    _clear(phone); _save(phone, "menu", {})
    return _welcome(u)

STEPS = {"menu": _step_menu, "leader_more": _step_leader_more, "buyer_name": _step_buyer_name, "details": _step_details, "missing": _step_missing, "confirm": _step_confirm, "edit": _step_edit,
         "group_pick": _step_group_pick, "repeat_confirm": _step_repeat_confirm, "expired": _step_expired, "cancel_confirm": _step_cancel_confirm,
         "buyer_quote_missing": _step_buyer_quote_missing, "buyer_quote_confirm": _step_buyer_quote_confirm,
         "buyer_reorder_pick": _step_buyer_reorder_pick, "buyer_request_pick": _step_buyer_request_pick,
         "buyer_request_details": _step_buyer_request_details, "buyer_request_confirm": _step_buyer_request_confirm,
         "buyer_reminder_pref_confirm": _step_buyer_reminder_pref_confirm,
         "voice_confirm": _step_voice_confirm,
         "quote_confirm": _step_quote_confirm, "quote_override_reason": _step_quote_override_reason,
         "start_confirm": _step_start_confirm, "payout_confirm": _step_payout_confirm, "payout_approve_confirm": _step_payout_approve_confirm,
         "after_submit": _step_after_submit, "quote_price": _step_quote_price, "check_pick": _step_check_pick, "review_pick": _step_review_pick,
         "review_act": _step_review_act, "resolve_note": _step_resolve_note, "work_menu": _step_work_menu, "work_order": _step_work_order, "work_pieces": _step_work_pieces,
         "work_sample": _step_work_sample, "work_issue": _step_work_issue, "earn_act": _step_earn_act, "earn_reason": _step_earn_reason}
FREE = {"buyer_name", "details", "missing", "edit", "work_issue", "earn_reason", "resolve_note", "work_sample"}     # steps where typed words are content, not commands

ESCAPE = {"after_submit", "review_pick", "review_act", "check_pick", "work_menu", "work_order", "earn_act", "leader_more"}   # numbered-choice steps: a typed command still works
VOICE_CONFIRMATION_STEPS = frozenset({
    "confirm", "voice_confirm", "buyer_quote_confirm", "buyer_request_confirm",
    "buyer_reminder_pref_confirm", "repeat_confirm", "quote_confirm",
    "start_confirm", "payout_confirm", "payout_approve_confirm",
})


def confirmation_pending(phone):
    state = _load(phone)
    return bool(state and state.get("step") in VOICE_CONFIRMATION_STEPS)


def _voice_escalation_group(user, data):
    group_id = user.get("group_id") or user.get("preferred_group_id")
    order_id = (data or {}).get("order_id") or (data or {}).get("oid") or (
        data or {}
    ).get("source_order_id")
    if not order_id:
        return group_id
    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        return group_id
    with db.S() as session:
        order = session.get(db.Order, order_id)
        if not order:
            return group_id
        if user["role"] == "buyer" and order.buyer_id != user["id"]:
            return group_id
        if user["role"] in ("leader", "seller") and order.group_id != user.get("group_id"):
            return group_id
        return order.group_id


def handle(u, phone, t, w, media):
    """Returns the reply, or None to let the typed-command handler answer (HELP, QUOTE 1, DONE 1 20 ... still work)."""
    role, st, word = u["role"], _load(phone), (w[0] if w else "")
    if role not in MENUS: return None
    media = media or {}
    kind = media.get("kind")
    active = st and st.get("step")
    if (kind == "voice" and not media.get("voice_confirmed") and not u.get("voice_first")
            and active not in VOICE_CONFIRMATION_STEPS and (
            active not in ("buyer_name", "details", "missing", "edit") or _is_command(role, w))):
        prior_data = dict(st.get("data") or {}) if st else {}
        transcript = (t or "")[:300]
        return _go(phone, "voice_confirm", {"transcript": transcript, "prior_step": active,
                                             "prior_data": prior_data},
                   i18n.t("voice_confirmation", u["lang"], text=transcript))
    if kind == "voice" and media.get("voice_first") and active in VOICE_CONFIRMATION_STEPS:
        intent = voice.detect_intent(t, u["lang"])
        if intent in ("yes", "no", "change"):
            t, w = intent, [intent]
            st["data"].pop("voice_unclear", None)
            _save(phone, active, st["data"])
        else:
            data = dict(st.get("data") or {})
            tries = int(data.get("voice_unclear", 0)) + 1
            if tries == 1:
                data["voice_unclear"] = tries
                _save(phone, active, data)
                return i18n.t("voice_unclear_once", u["lang"])
            svc.handoff(
                u, _voice_escalation_group(u, st["data"]),
                "A member needs help with an unclear spoken confirmation. No action was confirmed.",
            )
            _clear(phone)
            return i18n.t("voice_escalated", u["lang"])
    elif kind == "voice" and media.get("voice_first"):
        spoken_digit = voice.spoken_digit(t, u["lang"])
        if spoken_digit is not None:
            t, w, word = spoken_digit, [spoken_digit], spoken_digit
    if active == "expired": return _step_expired(u, phone, st, t, w, media)
    if role == "buyer" and active in (None, "menu"):
        intent = buyer_bot.detect_intent(t)
        if intent: return _buyer_intent(u, phone, t, intent)
    if word in ("menu", "9", "help"): return _menu(u, phone)
    if word in ("0", "back"): return _back(u, phone, st) if active else _menu(u, phone)
    if u["role"] == "buyer" and " ".join((t or "").lower().split()) in ("change group", "group change"):
        if active and active != "menu": return "Please finish this step or reply 9 for the menu before changing groups."
        return change_group(u, phone)
    if word in STOP and active != "buyer_request_details":
        if word == "cancel" and len(w) > 1: return None
        if active and active not in ("menu", "cancel_confirm"):
            return _go(phone, "cancel_confirm", {"previous_step": active, "flow": st["data"]},
                       "Cancel this step? Reply 1 to cancel or 2 to continue.")
        return _menu(u, phone)
    if len(w) <= 2 and word in GREET and not any(x.isdigit() for x in w):
        if active and active != "menu":
            return "Please answer the current question, or reply 0 to go back / 9 for the menu."
        recent = bool(st and st.get("updated_at") and time.time() - st["updated_at"] < 86400)
        _save(phone, "menu", {})
        return _welcome(u, returning=recent)
    if active is None or active == "menu":
        if _is_command(role, w): return None
        if role == "seller" and kind == "image": return None                                  # a photo from a member is a work sample, as before
        if role in ("buyer", "leader") and (kind in ("image", "pdf", "voice") or _looks_like_order(t)): return _start_order(u, phone, t, media)
        if _is_command(role, w): return None
        if not active:
            _save(phone, "menu", {})
            return _welcome(u, returning=bool(st and st.get("updated_at") and time.time() - st["updated_at"] < 86400))
    if _is_command(role, w): return None
    fn = STEPS.get(active) if active else None
    if not fn: _save(phone, "menu", {}); return _welcome(u)
    return fn(u, phone, st, t, w, media)
