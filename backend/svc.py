"""Business rules shared by the REST dashboards and the WhatsApp bot. Every function checks the caller's role and scope."""
import base64, hashlib, logging, math, os, re, time
from datetime import datetime, timezone
from dataclasses import asdict
from decimal import Decimal as D, ROUND_CEILING
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
import db, engine as E, i18n, llm, notify, screening
import defaults, ratecards
from quality.intake import prepare
from quality.storage import QualityStorage
from quality import learning as quality_learning
import pay_explainer

LED = db.DBLedger()
log = logging.getLogger("sakhi.service")
QUORUM = int(os.getenv("PAYOUT_MEMBER_QUORUM", "2"))   # members who must approve besides the leader
ALL_STAGES = list(dict.fromkeys(st["name"] for t in defaults.TEMPLATES.values() for st in t["stages"]))
def _card(o):
    """The rate card this order was priced on (snapshot). Orders made before rate cards existed use the cloth-bag default."""
    return o.data.get("rate_card") or ratecards.default_card(defaults.DEFAULT_PRODUCT)
def _product_key(value):
    value = str(value or "").strip().lower()
    if value == "custom":
        return "custom"
    return value if value in defaults.TEMPLATES else defaults.detect(value)
def _snapshot(s, o):
    od = o.data["order"]; key = defaults.detect(od.get("product")) or defaults.detect((o.data.get("evidence") or {}).get("text", "")) or o.data.get("product_key") or defaults.DEFAULT_PRODUCT
    _set(o, product_key=key, rate_card=ratecards.active(s, o.group_id, key))

POST_PAY = ("settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed")   # money is settled; delivery states follow
DELIVERY_OPEN = ("settled", "ready_for_delivery", "dispatched", "partially_delivered")
CANCELLABLE = ("submitted", "quoted", "accepted", "planned")
def _dv(o):
    d = o.data.get("delivery") or {}
    return {"shipments": d.get("shipments", []), "delivered": d.get("delivered", 0), "qc": d.get("qc")}
def _dview(o):
    d, q = _dv(o), o.data["order"]["qty"]
    qc = d["qc"] or {"counted": 0, "owed": max(q - d["delivered"], 0), "match": False,
                     "note": "", "by": None, "ts": None}
    return {"ordered": q, "delivered": d["delivered"], "remaining": max(q - d["delivered"], 0), "qc": qc,
            "blocked": o.data.get("blocked"), "cancelled": o.data.get("cancelled"),
            "shipments": [{k: x.get(k) for k in ("i", "qty", "courier", "tracking", "date", "note", "received", "signoff", "ts")} | {"has_photo": bool(x.get("photo"))} for x in d["shipments"]]}

class Err(Exception):
    def __init__(self, code, msg): self.code, self.msg = code, msg

def _log(s, o, type_, user, payload=None): LED.append(type_, payload or {}, f"{user['role']}:{user['id']}", o.id, s=s)
def _set(o, status=None, **kw):
    o.data = {**o.data, **kw}                           # reassign so the JSON column is saved
    if status: o.status = status
def _need(o, *st):
    if o.status not in st: raise Err(409, f"Order is '{o.status}', expected {' or '.join(st)}")
def _order(s, oid, user):
    o = s.get(db.Order, oid)
    ok = o and ((user["role"] == "buyer" and o.buyer_id == user["id"]) or (user["role"] in ("leader", "seller") and o.group_id == user["group_id"]))
    if not ok: raise Err(404, "Order not found")
    return o
def _tell(s, group_id, role, text):
    for u in s.scalars(select(db.User).where(db.User.group_id == group_id, db.User.role == role, db.User.active == True)):  # noqa: E712
        notify.send(u.phone, text)

def _price_guardrail_alert(s, group_id, order_id, product, quantity, analysis, price_label_key):
    p = analysis
    leaders = list(s.scalars(select(db.User).where(
        db.User.group_id == group_id, db.User.role == "leader", db.User.active == True)))  # noqa: E712
    if not leaders:
        log.warning("Price guardrail alert has no active group leader")
    for leader in leaders:
        lang = leader.preferred_language or leader.lang or "en"
        sent = notify.send(leader.phone, i18n.t(
            "price_guardrail_alert", lang,
            order=order_id, product=product, quantity=quantity,
            price_label=i18n.t(price_label_key, lang), offered=p["offered"],
            material=p["per_unit"]["material"], labour=p["per_unit"]["labour"],
            overhead=p["per_unit"]["overhead"], margin=p["per_unit"]["minimum_margin"],
            floor=p["per_unit"]["floor"], shortfall=p["per_unit"]["shortfall"],
            order_shortfall=p["order_total"]["shortfall"],
            effective_hourly=p["effective_hourly_at_offer"], target_hourly=p["target_hourly"],
        ))
        if not sent:
            log.warning("Price guardrail WhatsApp alert delivery failed")

def _queue_action(s, user, kind, oid, key, args, title_key, title_args=None, remind=False):
    """Persist a recipient-specific WhatsApp choice before sending its prompt."""
    state = s.get(db.ChatState, user.phone) or db.ChatState(
        phone=user.phone, history=[], lang=user.lang or "en", updated_at=time.time()
    )
    pending = dict(state.pending_action or {})
    items = list(pending.get("items", []))
    if pending.get("type") == "join_request":
        for request_id in pending.get("ids", []):
            request = s.get(db.JoinRequest, request_id)
            if request and request.status == "pending":
                items.append({
                    "kind": "join_request", "id": request.id, "key": "leader_join_request",
                    "args": {"name": request.name, "skill": request.skill},
                    "title_key": "action_title_join", "title_args": {"order": request.id},
                })
    item = {
        "kind": kind, "id": int(oid), "key": key, "args": args,
        "title_key": title_key,
        "title_args": {"order": int(oid), **(title_args or {})},
    }
    duplicate_index = next((i for i, x in enumerate(items)
                            if x.get("kind") == kind and x.get("id") == int(oid)), None)
    if duplicate_index is not None and not remind and items[duplicate_index].get("key") == key:
        return False
    if duplicate_index is not None:
        items[duplicate_index] = item
        selected = pending.get("selected")
        if selected and selected.get("kind") == kind and selected.get("id") == int(oid):
            selected = None
        else:
            selected = pending.get("selected")
        state.pending_action = {"type": "actions", "items": items, "selected": selected}
        state.updated_at = time.time()
        s.merge(state)
        s.commit()
    else:
        items.append(item)
        state.pending_action = {"type": "actions", "items": items, "selected": None}
        state.updated_at = time.time()
        s.merge(state)
        s.commit()
    lang = user.lang or "en"
    if len(items) == 1:
        message = i18n.action_text(item, lang)
    else:
        rows = [f"{i}. {i18n.t(x['title_key'], lang, **x.get('title_args', {}))}"
                for i, x in enumerate(items, 1)]
        message = i18n.t("multiple_actions", lang, items="\n".join(rows))
    notify.send(user.phone, message)
    return True

def _remove_action(s, user, kind, oid):
    state = s.get(db.ChatState, user.phone)
    if not state or not state.pending_action:
        return
    pending = dict(state.pending_action)
    items = [x for x in pending.get("items", [])
             if not (x.get("kind") == kind and x.get("id") == int(oid))]
    state.pending_action = {"type": "actions", "items": items, "selected": None} if items else None
    state.updated_at = time.time()

def _view(s, o, user):
    d = o.data
    lang = _lang(s, user["id"])
    v = {"id": o.id, "status": o.status, "status_label": i18n.status_label(o.status, lang), "order": d["order"], "unclear": d.get("unclear", []), "quote": d.get("quote"), "product": (d.get("rate_card") or {}).get("product", defaults.DEFAULT_PRODUCT), "delivery": _dview(o), "due_at": o.data.get("due_at"), "days_left": _days_left(o), "task_accepted": o.data.get("task_accepted", []) ,
         "counter_offer": d.get("counter_offer"),
         "payment_milestones": d.get("payment_milestones", {}),
         "payout_releases": d.get("payout_releases", [])}
    pg = _progress(o)
    if user["role"] == "buyer":                         # buyers never see cost, plan, members or pay: only how far along the work is
        g = s.get(db.Group, o.group_id)
        payments = _buyer_payment_rows(s, o.id)
        rating = s.scalars(select(db.BuyerRating).where(db.BuyerRating.order_id == o.id)).first()
        return {**v, "group": g.name if g else "", "progress_pct": pg["pct"],
                "buyer_payment": {"status": payments[-1]["status"], "amount": payments[-1]["amount"],
                                  "note": payments[-1]["note"]} if payments else {"status": "not_recorded"},
                "rating": {"stars": rating.stars, "comment": rating.comment} if rating else None}
    q = [{**{k: x[k] for k in x if k != "photo"}, "has_photo": bool(x.get("photo"))} for x in d.get("quality", [])]
    return {**v, "quality_reference_photo": bool(d.get("quality_reference_image_id")),
            "rate_card": {k: (d.get("rate_card") or ratecards.default_card(defaults.DEFAULT_PRODUCT)).get(k) for k in ("product", "version", "source")}, "price": d.get("price"), "plan": d.get("plan"), "payout": d.get("payout"), "approvals": d.get("approvals"),
            "disputes": d.get("disputes", []), "declined": d.get("declined", []), "decline_details": d.get("decline_details", []), "quality": q, "progress": pg, "risk": d.get("risk"),
            "checklist": _checklist(o)}
def _checklist(o):
    """The buyer-specification checklist. Orders made before this feature get one built from their details."""
    data = o.data if isinstance(o.data, dict) else {}
    checklist = data.get("checklist")
    if isinstance(checklist, list) and checklist:
        return [
            {"id": item.get("id") or f"c{index}",
             "text": item.get("text") or item.get("label") or ""}
            for index, item in enumerate(checklist, 1)
            if isinstance(item, dict)
        ]
    order = data.get("order")
    if isinstance(order, dict):
        return screening.build_checklist(order)
    return []
def _lines(o):
    data = o.data if isinstance(o.data, dict) else {}
    payout = data.get("payout")
    lines = payout.get("lines", []) if isinstance(payout, dict) else []
    return [line for line in lines if isinstance(line, dict)] if isinstance(lines, list) else []
def _key(x): return f"{x['member']}:{x['stage']}"
def _lang(s, uid):
    u = s.get(db.User, uid); return (u.lang if u and u.lang else "en")
def _size_target_cm(order):
    """Convert only explicit, numeric buyer dimensions; never infer a product's size."""
    size = str((order or {}).get("size") or "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:x|×|\*)\s*(\d+(?:\.\d+)?)\s*(cm|mm|inches|inch|in|\"|centimet(?:er|re)s?)", size, re.I)
    if not match:
        return None
    a, b = float(match.group(1)), float(match.group(2))
    unit = match.group(3).lower()
    factor = 2.54 if unit in ("inches", "inch", "in", '"') else 0.1 if unit == "mm" else 1.0
    dimensions = sorted((round(a * factor, 1), round(b * factor, 1)), reverse=True)
    return {"length_cm": dimensions[0], "width_cm": dimensions[1]}

def _colour_target(order):
    colour = str((order or {}).get("colour") or "").strip()
    return {"hex": colour} if re.fullmatch(r"#?[0-9a-fA-F]{6}", colour) else None

def _local_quality_agents(photo, order, quality_spec):
    """Attach transparent local measurements; they never replace screening or leader decisions."""
    from quality.agents import colour, measure, shape
    size_target = (quality_spec.size_target_cm if quality_spec else None) or _size_target_cm(order)
    colour_target = (quality_spec.colour_target if quality_spec else None) or _colour_target(order)
    outline = (order or {}).get("shape_outline")
    tolerance = quality_spec.tolerance_pct if quality_spec else float(os.getenv("QUALITY_SIZE_TOLERANCE_PCT", "5"))
    results = [measure.check(photo, size_target, tolerance)]
    results.append(colour.check(photo, colour_target, results[0].region,
                                float(os.getenv("QUALITY_COLOUR_DELTA_E", "8"))))
    results.append(shape.check(photo, reference=outline))
    return [asdict(result) for result in results]

def _leader_only(user):
    if user["role"] != "leader": raise Err(403, "Only the group leader can do this")
def _buyer_only(user):
    if user["role"] != "buyer": raise Err(403, "Only a registered buyer can do this")
def _n_members(o): return len({x["member"] for x in (o.data.get("plan") or {}).get("assignments", [])})
def _days_left(o, now=None):
    """Whole days until the real delivery date (negative = overdue). None until work has started."""
    due = o.data.get("due_at")
    return None if due is None else math.ceil((due - (time.time() if now is None else now)) / 86400)
def _progress(o):
    """Pieces reported done per task. Reported by members, so it is an estimate until the leader's quality check."""
    pr, a = o.data.get("progress", {}), (o.data.get("plan") or {}).get("assignments", [])
    rows = [{"member": x["member"], "name": x["name"], "stage": x["stage"], "units": x["units"], "done": min(int(pr.get(_key(x), 0)), x["units"])} for x in a]
    tot, by = sum(r["units"] for r in rows), {}
    for r in rows: by[r["stage"]] = by.get(r["stage"], 0) + r["done"]
    return {"rows": rows, "finished": min(by.values()) if by else 0, "needed": o.data["order"]["qty"],      # a piece is finished only when it has passed EVERY stage
            "pct": int(100 * sum(r["done"] for r in rows) / tot) if tot else 0}

def order_health(order, now=None):
    """Return the leader-facing health label from the order's persisted facts."""
    now = time.time() if now is None else now
    status = order.get("status")
    if status not in ("closed", "cancelled") and order.get("due_at") is not None and order["due_at"] < now:
        return "Late"
    if status == "blocked" or (order.get("delivery") or {}).get("blocked"):
        return "Blocked"
    if (order.get("risk") or {}).get("shortfall"):
        return "At risk"
    if order.get("needs_leader"):
        return "Waiting"
    stale_hours = max(1, int(os.getenv("STALE_HOURS", "24")))
    if status == "in_production":
        last_report = order.get("last_reported_at") or order.get("started_at") or order.get("created")
        if last_report is None or now - last_report >= stale_hours * 3600:
            return "Stale"
    return "On track"

def demand_forecast(user):
    """Explainable 30-day demand forecast using order history and active backlog."""
    _leader_only(user)
    now = time.time()
    recent_start = now - 30 * 86400
    previous_start = now - 60 * 86400
    older_start = now - 90 * 86400
    active_statuses = {"submitted", "quoted", "accepted", "planned", "in_production",
                       "payout_pending", "settled", "ready_for_delivery", "dispatched",
                       "partially_delivered"}
    with db.S() as s:
        orders = list(s.scalars(select(db.Order).where(
            db.Order.group_id == user["group_id"],
            db.Order.status != "cancelled"
        ).order_by(db.Order.created.desc())).all())
        catalogue = list(s.scalars(select(db.CatalogueItem).where(
            db.CatalogueItem.active == True  # noqa: E712
        ).order_by(db.CatalogueItem.id)).all())

        buckets = {}
        labels = {}
        observed = {}
        for order in orders:
            od = order.data.get("order") or {}
            raw_key = str(od.get("product_key") or "").strip().lower()
            label = str(od.get("product") or raw_key.replace("_", " ").title()).strip()
            key = raw_key or defaults.detect(label) or "custom"
            if key == "product_key":
                key = "custom"
            key = str(key).replace(" ", "_").lower()
            labels.setdefault(key, label)
            qty = max(0, int(od.get("qty") or 0))
            created = float(order.created or 0)
            row = buckets.setdefault(key, {
                "recent": 0, "previous": 0, "older": 0,
                "active": 0, "orders": 0, "revenue": D("0"),
            })
            row["orders"] += 1
            observed[key] = observed.get(key, 0) + 1
            price = D(str(order.data.get("quote") or od.get("offered_price") or 0))
            row["revenue"] += price * D(str(qty))
            if created >= recent_start:
                row["recent"] += qty
            elif created >= previous_start:
                row["previous"] += qty
            elif created >= older_start:
                row["older"] += qty
            if order.status in active_statuses:
                row["active"] += qty

        for item in catalogue:
            key = item.key
            buckets.setdefault(key, {"recent": 0, "previous": 0, "older": 0,
                                     "active": 0, "orders": 0, "revenue": D("0")})
            labels.setdefault(key, item.name)

        month = datetime.now(timezone.utc).month
        predictions = []
        for key, row in buckets.items():
            observed_count = row["orders"]
            recent = row["recent"]
            previous = row["previous"]
            older = row["older"]
            trend = (recent - previous) / previous if previous else (0.10 if recent else 0)
            base = recent
            if previous:
                base = E.q(D(str(recent)) * (D("1") + D(str(max(-0.5, min(0.5, trend * 0.35))))))
            elif older:
                base = D(str(round((recent + older / 2) * 0.8)))

            seasonal = D("1")
            lower_label = labels.get(key, key).lower()
            if month in (10, 11) and any(word in lower_label for word in ("saree", "kurta", "gift")):
                seasonal = D("1.10")
            elif month in (3, 4, 5) and any(word in lower_label for word in ("cotton", "shirt", "kurta")):
                seasonal = D("1.08")

            forecast = int(max(0, (base * seasonal).to_integral_value(rounding=ROUND_CEILING)))
            forecast = max(forecast, row["active"])
            trend_pct = int(round(trend * 100))
            if observed_count >= 3 and recent > 0:
                confidence = "high"
            elif observed_count >= 1:
                confidence = "medium"
            else:
                confidence = "low"
            stock_buffer = int(round(forecast * 0.15))
            average_price = (row["revenue"] / D(str(max(row["orders"], 1)))).quantize(D("0.01"), rounding="ROUND_HALF_UP")
            predictions.append({
                "key": key,
                "name": labels.get(key, key),
                "forecast_30d": forecast,
                "stock_buffer": stock_buffer,
                "current_30d": recent,
                "previous_30d": previous,
                "active_backlog": row["active"],
                "trend_pct": trend_pct,
                "confidence": confidence,
                "observed_orders": observed_count,
                "suggested_revenue": str(E.q(D(str(forecast)) * average_price)),
            })

    predictions.sort(key=lambda item: (-item["forecast_30d"], item["name"].lower()))
    total_forecast = sum(item["forecast_30d"] for item in predictions)
    return {
        "generated_at": now,
        "period": "next 30 days",
        "total_forecast": total_forecast,
        "stock_buffer_total": sum(item["stock_buffer"] for item in predictions),
        "method": "Recent 30-day demand, prior 30-day trend, active backlog and a transparent seasonal adjustment.",
        "products": predictions,
    }

def leader_overview(user, now=None, summary_only=False):
    """Leader-scoped overview data assembled from the same orders and ledger as WhatsApp."""
    _leader_only(user)
    now = time.time() if now is None else now
    day_start = now - ((now + 5 * 3600 + 30 * 60) % 86400)
    with db.S() as s:
        group = s.get(db.Group, user["group_id"])
        latest_seq = s.scalar(select(func.max(db.LedgerEvent.i)))
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"]).order_by(db.Order.id.desc())))
        order_ids = [o.id for o in orders]
        events = list(s.scalars(select(db.LedgerEvent).where(db.LedgerEvent.order_id.in_(order_ids)).order_by(db.LedgerEvent.i))) if order_ids else []
        latest_report, started_at, pieces_today = {}, {}, {}
        previous_done = {}
        for event in events:
            if event.type == "production.started":
                started_at[event.order_id] = event.ts
            if event.type != "progress.reported":
                continue
            latest_report[event.order_id] = max(latest_report.get(event.order_id, 0), event.ts or 0)
            payload = event.payload or {}
            key = (event.order_id, event.actor, payload.get("stage"))
            done = int(payload.get("done") or 0)
            if (event.ts or 0) >= day_start:
                pieces_today[event.order_id] = pieces_today.get(event.order_id, 0) + max(0, done - previous_done.get(key, 0))
            previous_done[key] = done

        buyers = {u.id: u.name for u in s.scalars(select(db.User).where(db.User.id.in_({o.buyer_id for o in orders})))} if orders else {}
        rows, queue = [], []
        active_statuses = {"submitted", "quoted", "accepted", "planned", "in_production", "payout_pending", "settled", "ready_for_delivery", "dispatched", "partially_delivered", "blocked"}
        queue_status = {"submitted": ("Send quote", "quote"), "planned": ("Approve and start plan", "start"),
                        "payout_pending": ("Review payout approvals", "payout")}
        for o in orders:
            v = _view(s, o, user)
            quality_waiting = [q for q in v.get("quality", []) if q.get("status") == "pending"]
            quality_waiting = quality_learning.active_learning_sort([
                {**q, "screening": q.get("screening"), "ts": q.get("ts")}
                for q in quality_waiting
            ])
            disputes = [d for d in v.get("disputes", []) if d.get("open")]
            declined = v.get("declined", [])
            needs_leader = o.status in queue_status or bool(quality_waiting or disputes or (declined and o.status == "planned"))
            v["buyer_name"] = buyers.get(o.buyer_id, (v.get("order") or {}).get("buyer_name", "Buyer"))
            v["last_reported_at"] = latest_report.get(o.id)
            v["started_at"] = started_at.get(o.id)
            v["needs_leader"] = needs_leader
            v["health"] = order_health(v, now)
            v["pieces_finished_today"] = pieces_today.get(o.id, 0)
            assignments = (v.get("progress") or {}).get("rows", [])
            by_stage = {}
            for assignment in assignments:
                stage = assignment["stage"]
                entry = by_stage.setdefault(stage, {"name": stage, "done": 0, "units": 0})
                entry["done"] += assignment.get("done", 0)
                entry["units"] += assignment.get("units", 0)
            v["stages"] = [{**stage, "pct": int(stage["done"] * 100 / stage["units"]) if stage["units"] else 0} for stage in by_stage.values()]
            rows.append(v)
            if o.status in queue_status:
                label, action = queue_status[o.status]
                queue.append({"order_id": o.id, "kind": o.status, "label": label, "action": action})
            queue.extend({"order_id": o.id, "kind": "sample", "label": f"Review {q.get('name', 'member')}'s sample", "action": "quality"}
                         for q in quality_waiting)
            queue.extend({"order_id": o.id, "kind": "dispute", "label": f"Resolve pay dispute from {d.get('name', 'member')}", "action": "payout"}
                         for d in disputes)
            if declined and o.status == "planned":
                queue.append({"order_id": o.id, "kind": "declined", "label": "Replan after a task decline", "action": "replan"})
            if o.status == "blocked":
                queue.append({"order_id": o.id, "kind": "blocked", "label": "Unblock or review blocked delivery", "action": "delivery"})
        proposed = list(s.scalars(select(db.RateCard).where(db.RateCard.group_id == user["group_id"], db.RateCard.status == "proposed")))
        queue.extend({"order_id": None, "ratecard_id": card.id, "kind": "ratecard", "label": f"Rate-card vote needed: {card.product} v{card.version}", "action": "pricing"} for card in proposed)
        active_orders = [o for o in orders if o.status in active_statuses]
        group_name = group.name if group else ""
        buyer_money_due = 0.0
        for order in orders:
            payments = _buyer_payment_rows(s, order.id)
            if not payments: continue
            latest = payments[-1]
            billed = float(order.data.get("quote") or order.data["order"].get("offered_price") or 0) * int(order.data["order"]["qty"])
            if latest["status"] == "unpaid": buyer_money_due += float(latest["amount"] or billed)
            elif latest["status"] == "advance": buyer_money_due += max(0, billed - float(latest["amount"] or 0))
        activity = [{"seq": event.i, "type": event.type, "order_id": event.order_id,
                     "summary": event.type.replace(".", " ").replace("_", " ").capitalize(),
                     "ts": event.ts} for event in events[-8:]]
        response = {"group": group_name, "kpis": {
                    "active_orders": len(active_orders),
                    "pieces_finished_today": sum(pieces_today.values()),
                    "orders_on_track": sum(1 for o in rows if o["status"] in active_statuses and o["health"] == "On track"),
                    "waiting_for_leader": len(queue),
                    "payout_waiting": sum(o.status == "payout_pending" for o in active_orders),
                    "buyer_money_due": round(buyer_money_due, 2)},
                "decision_queue": queue[:5], "decision_count": len(queue), "orders": rows,
                "activity": activity, "updated_at": now, "last_seq": -1 if latest_seq is None else latest_seq}
        if summary_only:
            response.pop("orders")
        return response

def leader_order_detail(user, oid):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user)
        v = _view(s, o, user)
        buyer = s.get(db.User, o.buyer_id)
        v["buyer_name"] = buyer.name if buyer else (v.get("order") or {}).get("buyer_name", "Buyer")
        payments = _buyer_payment_rows(s, o.id)
        history = list(s.scalars(select(db.Order).where(
            db.Order.buyer_id == o.buyer_id, db.Order.group_id == user["group_id"],
            db.Order.id != o.id).order_by(db.Order.id.desc()).limit(5)))
        v["buyer"] = {"id": buyer.id if buyer else None, "name": buyer.name if buyer else "Buyer",
                      "past_orders": [{"id": previous.id, "status": previous.status,
                                       "product": (previous.data.get("order") or {}).get("product", "Order"),
                                       "qty": (previous.data.get("order") or {}).get("qty")}
                                      for previous in history]}
        v["buyer_payment"] = {"status": payments[-1]["status"] if payments else "not_recorded",
                              "payments": payments}
        v["notes"] = [{"id": note.id, "note": note.note, "created": note.created}
                      for note in s.scalars(select(db.OrderNote).where(db.OrderNote.order_id == o.id)
                                           .order_by(db.OrderNote.created.desc()))]
        latest_report = s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id == o.id, db.LedgerEvent.type == "progress.reported"
        ).order_by(db.LedgerEvent.i.desc())).first()
        started = s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id == o.id, db.LedgerEvent.type == "production.started"
        ).order_by(db.LedgerEvent.i.desc())).first()
        v["last_reported_at"] = latest_report.ts if latest_report else None
        v["started_at"] = started.ts if started else None
        v["needs_leader"] = (o.status in ("submitted", "planned", "payout_pending")
                             or any(q.get("status") == "pending" for q in v.get("quality", []))
                             or any(d.get("open") for d in v.get("disputes", [])))
        v["health"] = order_health(v)
        by_stage = {}
        for assignment in (v.get("progress") or {}).get("rows", []):
            entry = by_stage.setdefault(assignment["stage"], {"name": assignment["stage"], "done": 0, "units": 0})
            entry["done"] += assignment["done"]
            entry["units"] += assignment["units"]
        v["stages"] = [{**stage, "pct": int(stage["done"] * 100 / stage["units"]) if stage["units"] else 0}
                       for stage in by_stage.values()]
        return v

def leader_team(user, now=None):
    """Return group-scoped workload and availability without exposing individual pay."""
    _leader_only(user)
    now = time.time() if now is None else now
    tolerance = max(0, int(os.getenv("BEHIND_TOLERANCE_PCT", "15"))) / 100
    with db.S() as s:
        members = list(s.scalars(select(db.User).where(
            db.User.group_id == user["group_id"], db.User.role == "seller", db.User.active == True
        )).all())  # noqa: E712
        orders = list(s.scalars(select(db.Order).where(
            db.Order.group_id == user["group_id"],
            db.Order.status.in_(("planned", "in_production"))
        )).all())
        member_rows = {m.id: {"id": m.id, "name": m.name, "phone": m.phone, "language": m.lang or "en",
                              "skills": m.skills or [],
                              "capacity": m.capacity or 0, "last_active_at": m.last_active_at,
                              "tasks": [], "status": "Idle"} for m in members}
        order_ids = [o.id for o in orders]
        reports = list(s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id.in_(order_ids), db.LedgerEvent.type == "progress.reported"
        ).order_by(db.LedgerEvent.i.desc())).all()) if order_ids else []
        latest_report = {}
        for event in reports:
            latest_report.setdefault((event.order_id, event.actor), event.ts)
        starts = {}
        for event in s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id.in_(order_ids), db.LedgerEvent.type == "production.started"
        ).order_by(db.LedgerEvent.i)).all() if order_ids else []:
            starts.setdefault(event.order_id, event.ts)

        for order in orders:
            for assignment in (order.data.get("plan") or {}).get("assignments", []):
                row = member_rows.get(assignment["member"])
                if row is None:
                    continue
                done = min(int((order.data.get("progress") or {}).get(_key(assignment), 0)), assignment["units"])
                due_at = order.data.get("due_at")
                started_at = starts.get(order.id)
                elapsed = (now - started_at) / (due_at - started_at) if started_at and due_at and due_at > started_at else 0
                pace = (done / assignment["units"]) if assignment["units"] else 1
                behind = order.status == "in_production" and pace + tolerance < min(max(elapsed, 0), 1)
                row["tasks"].append({"order_id": order.id, "stage": assignment["stage"],
                                     "units": assignment["units"], "done": done,
                                     "due_at": due_at, "status": order.status,
                                     "work_status": "Behind" if behind else "Working",
                                     "last_reported_at": latest_report.get((order.id, f"seller:{assignment['member']}"))})
        for row in member_rows.values():
            if row["tasks"]:
                row["status"] = "Behind" if any(t["work_status"] == "Behind" for t in row["tasks"]) else "Working"
        return list(member_rows.values())

# ---- buyer ----
def digital_passport(user, gid=None):
    if user["role"] not in ("buyer", "leader", "officer"):
        raise Err(403, "Digital passports are for buyers and group leaders")
    if gid is None:
        gid = user.get("group_id")
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        raise Err(422, "Choose a valid group")
    with db.S() as s:
        group = s.get(db.Group, gid)
        if not group:
            raise Err(404, "Group not found")
        if user["role"] == "leader" and user["group_id"] != gid:
            raise Err(403, "You cannot view another group's passport")

        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == gid)).all())
        closed = [o for o in orders if o.status == "closed"]
        delivered = [o for o in orders if o.status in (
            "settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed"
        )]
        ratings = list(s.scalars(select(db.BuyerRating).where(db.BuyerRating.group_id == gid)).all())
        members = list(s.scalars(select(db.User).where(
            db.User.group_id == gid, db.User.role == "seller", db.User.active == True
        )).all())  # noqa: E712
        samples = list(s.scalars(select(db.QualitySample).where(
            db.QualitySample.order_id.in_([o.id for o in delivered])
        )).all()) if delivered else []

        on_time = 0
        on_time_known = 0
        for order in closed:
            due = (order.data or {}).get("due_at")
            shipment_times = [
                float(x.get("ts") or 0)
                for x in ((order.data.get("delivery") or {}).get("shipments") or [])
                if x.get("ts") is not None
            ]
            if due is not None and shipment_times:
                on_time_known += 1
                on_time += int(max(shipment_times) <= float(due))

        decided = [x for x in samples if x.status == "decided" and x.decision in ("pass", "rework")]
        passed = sum(x.decision == "pass" for x in decided)
        quality_pct = round(passed * 100 / len(decided)) if decided else None
        on_time_pct = round(on_time * 100 / on_time_known) if on_time_known else None
        rating_pct = None
        average_rating = None
        if ratings:
            average_rating = round(sum(r.stars for r in ratings) / len(ratings), 1)
            rating_pct = round(average_rating * 20)

        open_disputes = sum(
            1 for o in orders
            for d in (o.data.get("disputes") or [])
            if d.get("open")
        )
        delivery_pct = round(len(closed) * 100 / max(len(delivered), 1)) if delivered else 0
        score_parts = [
            (delivery_pct, 25),
            ((on_time_pct or 0), 25),
            ((quality_pct or 0), 25),
            ((rating_pct or 0), 25),
        ]
        score = round(sum(value * weight for value, weight in score_parts) / 100)
        if open_disputes:
            score = max(0, score - min(open_disputes * 3, 15))

        if score >= 85:
            badge, badge_label = "verified", "Verified SHG"
        elif score >= 65:
            badge, badge_label = "established", "Established SHG"
        else:
            badge, badge_label = "developing", "Growing SHG"

        skills = sorted({
            skill
            for member in members
            for skill in (member.skills or [])
            if skill
        })
        member_pieces = sum(max(0, int(member.capacity or 0)) for member in members)
        return {
            "id": group.id,
            "name": group.name,
            "village": group.village or "",
            "block": group.block or "",
            "district": group.district or "",
            "score": score,
            "badge": badge,
            "badge_label": badge_label,
            "member_count": len(members),
            "declared_daily_capacity": member_pieces,
            "skills": skills,
            "order_count": len(orders),
            "delivered_orders": len(delivered),
            "closed_orders": len(closed),
            "on_time_pct": on_time_pct,
            "quality_pct": quality_pct,
            "average_rating": average_rating,
            "rating_count": len(ratings),
            "open_disputes": open_disputes,
            "explanation": [
                "25% delivery completion",
                "25% on-time delivery",
                "25% quality pass rate",
                "25% buyer rating",
            ],
        }

def leader_passport(user):
    _leader_only(user)
    return digital_passport(user, user["group_id"])

def buyer_passport(user, group_id):
    if user["role"] != "buyer":
        raise Err(403, "Only buyers can view group passports")
    return digital_passport(user, group_id)

def groups():
    with db.S() as s:
        out = []
        for g in s.scalars(select(db.Group)):
            orders = list(s.scalars(select(db.Order).where(db.Order.group_id == g.id)))
            closed = [o for o in orders if o.status == "closed"]
            delivered = [o for o in orders if o.status in ("settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed")]
            ratings = list(s.scalars(select(db.BuyerRating).where(db.BuyerRating.group_id == g.id)))
            on_time = sum(1 for o in closed if (o.data or {}).get("due_at") and
                          max((x.get("ts", 0) for x in ((o.data.get("delivery") or {}).get("shipments") or [])), default=0) <= o.data["due_at"])
            first_samples = {}
            for order in closed:
                for sample in order.data.get("quality", []):
                    key = (order.id, sample.get("member"), sample.get("stage"))
                    if key not in first_samples or sample.get("i", 0) < first_samples[key].get("i", 0):
                        first_samples[key] = sample
            passed_first = sum(sample.get("status") == "passed" for sample in first_samples.values())
            sample_count = len(first_samples)
            out.append({"id": g.id, "name": g.name, "village": g.village, "orders_delivered": len(closed),
                        "leader_phone": next((u.phone for u in s.scalars(select(db.User).where(
                            db.User.group_id == g.id, db.User.role == "leader", db.User.active == True
                        ))), None),
                        "on_time_pct": round(on_time * 100 / len(closed)) if len(closed) >= 3 else None,
                        "average_rating": round(sum(r.stars for r in ratings) / len(ratings), 1) if len(closed) >= 3 and ratings else None,
                        "first_pass_quality_pct": round(passed_first * 100 / sample_count) if len(closed) >= 3 and sample_count else None,
                        "rating_count": len(ratings) if len(closed) >= 3 else None,
                        "passport_note": "Based on recorded closed orders; fewer than 3 deliveries is too little data." if len(closed) < 3 else ""})
        return out

def preferred_group(user):
    with db.S() as s:
        u = s.get(db.User, user["id"])
        return u.preferred_group_id if u else None

def set_preferred_group(user, group_id):
    if user["role"] != "buyer": raise Err(403, "Only buyers can select an order group")
    try: group_id = int(group_id)
    except (TypeError, ValueError): raise Err(422, "Choose a listed group")
    with db.S() as s:
        if not s.get(db.Group, group_id): raise Err(404, "Group not found")
        u = s.get(db.User, user["id"])
        u.preferred_group_id = group_id
        s.commit()
    return {"ok": True, "group_id": group_id}

def last_order(user):
    if user["role"] != "buyer": raise Err(403, "Only buyers can repeat an order")
    with db.S() as s:
        order = s.scalars(select(db.Order).where(db.Order.buyer_id == user["id"]).order_by(db.Order.id.desc())).first()
        return {"order": {**dict(order.data.get("order") or {}),
                          "product_key": order.data.get("product_key")}, "group_id": order.group_id} if order else None

def buyer_home(user):
    if user["role"] != "buyer": raise Err(403, "Only buyers can view this dashboard")
    with db.S() as s:
        profile = s.get(db.User, user["id"])
        orders = list(s.scalars(select(db.Order).where(db.Order.buyer_id == user["id"])).all())
        order_ids = [order.id for order in orders]
        activity_rows = list(s.scalars(select(db.LedgerEvent).where(db.LedgerEvent.order_id.in_(order_ids))
                                       .order_by(db.LedgerEvent.i.desc()).limit(50))) if order_ids else []
        by_order = {order.id: order for order in orders}
        import events as event_projection
        activity = []
        for event in activity_rows:
            item = event_projection.project(event, user, by_order.get(event.order_id))
            if item: activity.append(item)
            if len(activity) == 5: break
        return {"orders": my_orders(user), "groups": groups(),
                "preferred_group_id": profile.preferred_group_id,
                "profile": {"name": profile.name, "language": profile.lang or "en",
                            "consented": bool(profile.consent_at)},
                "last_order": last_order(user), "activity": activity}

def buyer_products(user):
    if user["role"] != "buyer": raise Err(403, "Only buyers can view these products")
    with db.S() as s:
        items = list(s.scalars(select(db.CatalogueItem).where(
            db.CatalogueItem.active == True  # noqa: E712
        ).order_by(db.CatalogueItem.id)).all())
        if items:
            return [{"key": item.key, "label": item.name, "unit": item.unit,
                     "description": item.description, "price": item.price,
                     "image": item.image_url} for item in items]
    return [{"key": key, "label": product["label"], "unit": product["unit"],
             "description": "", "price": 0, "image": ""}
            for key, product in defaults.TEMPLATES.items()]

def leader_catalogue(user):
    _leader_only(user)
    with db.S() as s:
        return [{"id": item.id, "key": item.key, "name": item.name,
                 "description": item.description, "unit": item.unit,
                 "price": item.price, "image": item.image_url,
                 "active": item.active}
                for item in s.scalars(select(db.CatalogueItem).order_by(db.CatalogueItem.id)).all()]

def leader_update_catalogue_item(user, item_id, data):
    _leader_only(user)
    try:
        price = float(data.get("price"))
    except (TypeError, ValueError):
        raise Err(422, "Enter a valid catalogue price")
    if price <= 0:
        raise Err(422, "Catalogue price must be above zero")
    with db.S() as s:
        item = s.get(db.CatalogueItem, int(item_id))
        if not item:
            raise Err(404, "Catalogue item not found")
        item.name = str(data.get("name", item.name)).strip()[:100] or item.name
        item.description = str(data.get("description", item.description)).strip()[:500]
        item.unit = str(data.get("unit", item.unit)).strip()[:30] or item.unit
        item.price = price
        item.image_url = str(data.get("image", item.image_url)).strip()[:500]
        item.active = bool(data.get("active", item.active))
        s.commit()
        return {"id": item.id, "key": item.key, "name": item.name,
                "description": item.description, "unit": item.unit,
                "price": item.price, "image": item.image_url,
                "active": item.active}

def _buyer_group_id(s, user):
    _buyer_only(user)
    profile = s.get(db.User, user["id"])
    if not profile:
        raise Err(404, "Buyer not found")
    group_id = profile.preferred_group_id
    if not group_id:
        rows = list(s.scalars(select(db.Group).order_by(db.Group.id)))
        if len(rows) == 1:
            group_id = rows[0].id
    if not group_id or not s.get(db.Group, group_id):
        raise Err(409, "Choose a group before requesting a quote")
    return int(group_id)

def buyer_orders(user):
    _buyer_only(user)
    with db.S() as s:
        rows = s.scalars(select(db.Order).where(
            db.Order.buyer_id == user["id"]
        ).order_by(db.Order.id.desc()))
        return [_view(s, order, user) for order in rows]

def buyer_reorder_data(user, order_id):
    _buyer_only(user)
    with db.S() as s:
        order = _order(s, order_id, user)
        return {
            "id": order.id, "group_id": order.group_id,
            "order": dict(order.data.get("order") or {}),
        }

def _notify_buyer_request(s, request):
    leaders = list(s.scalars(select(db.User).where(
        db.User.group_id == request.group_id, db.User.role == "leader",
        db.User.active == True)))  # noqa: E712
    details = request.details or {}
    buyer = s.get(db.User, request.buyer_id)
    buyer_name = buyer.name if buyer and buyer.name else "Buyer"
    for leader in leaders:
        lang = leader.preferred_language or leader.lang or "en"
        request_label = i18n.t("buyer_request_" + request.kind, lang)
        if request.kind == "quote_review":
            summary = i18n.t(
                "buyer_quote_review_reason_" + details.get("review_reason", "cannot_evaluate"),
                lang,
            )
        else:
            summary = details.get("message") or i18n.t("buyer_request_no_details", lang)
        sent = notify.send(leader.phone, i18n.t(
            "buyer_leader_request_alert", lang,
            request=request.id, request_type=request_label, buyer=buyer_name,
            order=request.order_id or "-", product=details.get("product") or "-",
            quantity=details.get("qty") or "-", days=details.get("deadline_days") or "-",
            summary=summary,
        ))
        if not sent:
            log.warning("Buyer request leader notification delivery failed")

def _create_buyer_request(s, user, group_id, kind, details, order_id=None):
    request = db.BuyerRequest(
        buyer_id=user["id"], group_id=group_id, order_id=order_id,
        kind=kind, details=details, status="pending", created=time.time(),
    )
    s.add(request)
    s.flush()
    LED.append("buyer.requested", {
        "request_id": request.id, "kind": kind, "group_id": group_id,
        "order_id": order_id,
    }, f"buyer:{user['id']}", order_id, s=s)
    s.commit()
    _notify_buyer_request(s, request)
    return request

def buyer_quote(user, details):
    """Return only a safe quote; create a leader-review request when pricing or timing is uncertain."""
    _buyer_only(user)
    try:
        quantity = int(details.get("qty"))
        days = int(details.get("deadline_days"))
    except (TypeError, ValueError):
        raise Err(422, "A quantity and delivery deadline are required")
    if not 1 <= quantity <= 100000 or not 1 <= days <= 365:
        raise Err(422, "Quantity or delivery deadline is outside the allowed range")
    product_key = _product_key(details.get("product"))
    if product_key not in defaults.TEMPLATES:
        raise Err(422, "Choose a listed product")
    order_details = {
        "product": defaults.TEMPLATES[product_key]["label"],
        "product_key": product_key, "qty": quantity, "deadline_days": days,
    }

    with db.S() as s:
        group_id = _buyer_group_id(s, user)
        reason = "cannot_evaluate"
        quote = None
        review_required = False
        try:
            card = ratecards.active(s, group_id, product_key)
            floor_check = E.price_check(
                quantity, **card["cost"], offered="1"
            )
            quote = floor_check["suggested_counter"]
            analysis = E.price_check(quantity, **card["cost"], offered=quote)
            members = [{
                "id": member.id, "name": member.name,
                "skills": member.skills or [], "capacity": member.capacity or 1,
            } for member in s.scalars(select(db.User).where(
                db.User.group_id == group_id, db.User.role == "seller",
                db.User.active == True))]  # noqa: E712
            fit = E.allocate(quantity, card["stages"], members, days=days) if members else {
                "feasible": False, "issues": ["No available members"],
            }
            if analysis["below_floor"]:
                review_required, reason = True, "below_floor"
            elif not fit["feasible"]:
                review_required, reason = True, "deadline_infeasible"
        except (ArithmeticError, KeyError, TypeError, ValueError):
            review_required, reason = True, "cannot_evaluate"

        if review_required:
            order_details["review_reason"] = reason
            request = _create_buyer_request(
                s, user, group_id, "quote_review", order_details,
            )
            return {"status": "review", "request_id": request.id}

        total = E.q(D(str(quote)) * quantity)
        return {
            "status": "quoted", "product": order_details["product"],
            "quantity": quantity, "deadline_days": days,
            "quote": str(quote), "total": str(total),
        }

def buyer_request_order_change(user, order_id, request_kind, message=""):
    _buyer_only(user)
    if request_kind not in ("cancel", "change"):
        raise Err(422, "Choose a cancellation or change request")
    message = str(message or "").strip()[:500]
    with db.S() as s:
        order = _order(s, order_id, user)
        if order.status in ("closed", "cancelled"):
            raise Err(409, "This order is already closed")
        request = _create_buyer_request(
            s, user, order.group_id, request_kind,
            {"message": message}, order.id,
        )
        return {"request_id": request.id, "order_id": order.id,
                "status": request.status, "kind": request_kind}

def buyer_reminder_preference(user):
    _buyer_only(user)
    with db.S() as s:
        profile = s.get(db.User, user["id"])
        if not profile:
            raise Err(404, "Buyer not found")
        return bool(profile.buyer_reminders_enabled)

def set_buyer_reminders(user, enabled):
    _buyer_only(user)
    with db.S() as s:
        profile = s.get(db.User, user["id"])
        if not profile:
            raise Err(404, "Buyer not found")
        profile.buyer_reminders_enabled = bool(enabled)
        LED.append("buyer.reminders_changed", {"enabled": bool(enabled)},
                   f"buyer:{user['id']}", s=s)
        s.commit()
        return {"enabled": bool(profile.buyer_reminders_enabled)}

def leader_buyer_requests(user):
    _leader_only(user)
    with db.S() as s:
        rows = s.scalars(select(db.BuyerRequest).where(
            db.BuyerRequest.group_id == user["group_id"],
            db.BuyerRequest.status == "pending",
        ).order_by(db.BuyerRequest.id.desc()).limit(20))
        return [{
            "id": request.id, "kind": request.kind, "order_id": request.order_id,
            "details": request.details, "created": request.created,
            "buyer_name": (s.get(db.User, request.buyer_id).name
                           if s.get(db.User, request.buyer_id) else "Buyer"),
        } for request in rows]

def buyer_submit_order(user, group_id, details):
    if user["role"] != "buyer": raise Err(403, "Only buyers can place orders")
    try: group_id = int(group_id)
    except (TypeError, ValueError): raise Err(422, "Choose a group")
    try:
        qty = int(details.get("qty"))
        days = int(details.get("deadline_days"))
        offered = float(details.get("offered_price"))
    except (TypeError, ValueError):
        raise Err(422, "Enter a quantity, price per piece and delivery days")
    if qty < 1 or qty > 100000: raise Err(422, "Quantity must be between 1 and 100,000 pieces")
    if days < 1 or days > 365: raise Err(422, "Delivery time must be between 1 and 365 days")
    if not math.isfinite(offered) or offered <= 0: raise Err(422, "Price per piece must be positive")
    product_key = _product_key(details.get("product"))
    if product_key == "custom":
        custom_name = str(details.get("custom_product") or "").strip()[:100]
        if not custom_name:
            raise Err(422, "Enter the custom product name")
        product_label = custom_name
    elif product_key in defaults.TEMPLATES:
        product_label = defaults.TEMPLATES[product_key]["label"]
    else:
        raise Err(422, "Choose a catalogue product or enter a custom product")
    order = {"product": product_label, "product_key": product_key,
             "qty": qty, "offered_price": offered, "deadline_days": days,
             "colour": str(details.get("colour") or "")[:80],
             "specifications": str(details.get("specifications") or "")[:1000],
             "delivery_address": str(details.get("delivery_address") or "")[:300]}
    reference_photo = details.get("reference_photo")
    if reference_photo is not None and not isinstance(reference_photo, str):
        raise Err(422, "Choose a valid reference photo")
    if isinstance(reference_photo, str) and len(reference_photo) > 16_500_000:
        raise Err(422, "Reference photo is too large; choose a smaller image")
    if reference_photo and reference_photo.split(",", 1)[0].split(";", 1)[0] not in (
        "data:image/jpeg", "data:image/png", "data:image/webp"
    ):
        raise Err(422, "Choose a JPEG, PNG or WebP reference photo")
    response = submit_order(user, group_id, "", {"order": order, "unclear": [], "reference_photo": reference_photo})
    if user.get("id"):
        with db.S() as s:
            buyer = s.get(db.User, user["id"])
            if buyer and buyer.preferred_group_id != int(group_id):
                buyer.preferred_group_id = int(group_id); s.commit()
    return response

def handoff(user, group_id, message):
    """Notify only the chosen group's active leaders; never broadcast buyer details across groups."""
    if not group_id and user.get("role") == "buyer":
        rows = groups()
        if len(rows) == 1: group_id = rows[0]["id"]
    if not group_id: return 0
    with db.S() as s:
        leaders = list(s.scalars(select(db.User).where(db.User.group_id == group_id, db.User.role == "leader", db.User.active == True)))  # noqa: E712
        for leader in leaders: notify.send(leader.phone, message)
        return len(leaders)

def submit_order(user, group_id, text, pre=None):
    """pre = details already extracted and confirmed in the WhatsApp conversation: {"order": {...}, "unclear": [...], "evidence": {...}}."""
    ex = {"order": pre["order"], "unclear": pre.get("unclear", [])} if pre else llm.extract_order(text); od = ex["order"]
    missing = [k for k in ("qty", "offered_price", "deadline_days") if od.get(k) is None]
    if missing: raise Err(422, "Could not find: " + ", ".join(missing) + ". Please include quantity, price per piece and days.")
    with db.S() as s:
        g = s.get(db.Group, group_id)
        if not g: raise Err(404, "Group not found")
        checklist = screening.build_checklist(od)
        data = {"order": od, "unclear": ex["unclear"], "declined": [], "disputes": [], "checklist": checklist}
        if pre and pre.get("evidence"): data["evidence"] = pre["evidence"]           # original text / transcript / photo / PDF text the order was read from
        if user["role"] == "leader": data["on_behalf"] = True                          # the leader placed it for a buyer (named in the order)
        o = db.Order(group_id=g.id, buyer_id=user["id"], status="submitted", created=time.time(), data=data)
        data["product_key"] = od.get("product_key") or defaults.detect(od.get("product")) or defaults.detect(text) or defaults.DEFAULT_PRODUCT
        data["rate_card"] = ratecards.active(s, g.id, data["product_key"])
        try:
            price = E.price_check(od["qty"], **data["rate_card"]["cost"],
                                  offered=od["offered_price"])
        except (ArithmeticError, TypeError, ValueError):
            raise Err(422, "Enter a positive quantity and a valid offered price")
        s.add(o); s.flush()
        reference_image_id = None
        reference_photo = (pre or {}).get("reference_photo")
        if reference_photo:
            prepared = prepare(reference_photo)
            if not prepared:
                raise Err(422, "That reference photo could not be opened; choose a JPEG, PNG or WebP image")
            storage_key = hashlib.sha256(f"{o.id}:reference:{prepared['sha256']}".encode()).hexdigest()
            key = QualityStorage().put(storage_key, prepared["mime"], prepared["bytes"])
            image = db.QualityImage(
                sha256=storage_key, mime=prepared["mime"], width=prepared["width"], height=prepared["height"],
                bytes=len(prepared["bytes"]), storage_key=key, exif_stripped=prepared["exif_stripped"],
                faces_blurred=prepared["faces_blurred"], uploaded_by=user["id"], order_id=o.id,
                created_at=time.time(), retention_until=time.time() + int(os.getenv("QUALITY_PHOTO_RETENTION_DAYS", "60")) * 86400,
                consent_ok=False,
            )
            s.add(image); s.flush()
            reference_image_id = image.id
            _set(o, quality_reference_image_id=reference_image_id)
        s.add(db.QualitySpec(
            order_id=o.id, checklist=checklist,
            tolerance_pct=float(os.getenv("QUALITY_SIZE_TOLERANCE_PCT", "5")),
            reference_image_id=reference_image_id, approved_by_leader=False, version=1,
        ))
        _log(s, o, "order.submitted", user, {**od, "rate_card": {"product": data["rate_card"]["product"], "version": data["rate_card"]["version"]}}); s.commit()
        if user["role"] != "leader":
            leaders = s.scalars(select(db.User).where(
                db.User.group_id == g.id, db.User.role == "leader", db.User.active == True
            ))  # noqa: E712
            for leader in leaders:
                _queue_action(s, leader, "leader_order", o.id, "new_order_notice", {
                    "order": o.id, "buyer": od.get("buyer_name") or user.get("name") or "Buyer",
                    "qty": od["qty"], "product": od.get("product") or defaults.DEFAULT_PRODUCT,
                    "price": od["offered_price"], "days": od["deadline_days"],
                }, "action_title_order")
            if price["below_floor"]:
                _price_guardrail_alert(
                    s, g.id, o.id, data["rate_card"]["product"], od["qty"], price,
                    "price_buyer_offer",
                )
        return _view(s, o, user)
def my_orders(user):
    with db.S() as s:
        q = select(db.Order).where(db.Order.buyer_id == user["id"] if user["role"] == "buyer" else db.Order.group_id == user["group_id"])
        return [_view(s, o, user) for o in s.scalars(q.order_by(db.Order.id.desc()))]

def _order_total(o):
    price = o.data.get("quote") or o.data["order"].get("offered_price") or 0
    return D(str(price)) * D(str(o.data["order"]["qty"]))

def _member_work_total(o):
    assignments = (o.data.get("plan") or {}).get("assignments") or []
    return sum(
        (D(str(x.get("expected_pay"))) if x.get("expected_pay") is not None else
         D(str(x.get("rate") or 0)) * D(str(x.get("units") or 0)))
        for x in assignments
    )

def _payment_milestones(o):
    total = _order_total(o)
    member_total = _member_work_total(o)
    if not member_total:
        member_total = D("0")
    return {
        "advance": {"percent": 25, "amount": str(E.q(total * D("0.25"))),
                    "member_amount": str(E.q(member_total * D("0.25"))), "label": "Start / 25%"},
        "production": {"percent": 25, "amount": str(E.q(total * D("0.25"))),
                       "member_amount": str(E.q(member_total * D("0.25"))), "label": "Production / 25%"},
        "delivery": {"percent": 50, "amount": str(E.q(total * D("0.50"))),
                     "member_amount": str(E.q(member_total * D("0.50"))), "label": "Delivery / 50%"},
    }

def _release_member_milestone(s, o, milestone):
    existing = o.data.get("payout_releases") or []
    if any(r.get("milestone") == milestone for r in existing):
        return
    plan = o.data.get("plan") or {}
    assignments = plan.get("assignments") or []
    if not assignments:
        return
    work_total = sum(D(str(x.get("expected_pay") or 0)) for x in assignments)
    if not work_total:
        work_total = sum(D(str(x.get("rate") or 0)) * D(str(x.get("units") or 0)) for x in assignments)
    percent = {"advance": D("0.25"), "production": D("0.25"), "delivery": D("0.50")}[milestone]
    releases = list(existing)
    totals = {}
    for assignment in assignments:
        member_id = int(assignment["member"])
        member_work = D(str(assignment.get("expected_pay") or 0))
        if not member_work:
            member_work = D(str(assignment.get("rate") or 0)) * D(str(assignment.get("units") or 0))
        totals[member_id] = totals.get(member_id, D("0")) + member_work
    rows = []
    remaining = E.q(work_total * percent)
    ids = list(totals)
    for index, member_id in enumerate(ids):
        if index == len(ids) - 1:
            amount = remaining
        else:
            amount = E.q(totals[member_id] / work_total * work_total * percent)
            remaining -= amount
        amount = E.q(amount)
        row = {"milestone": milestone, "member": member_id,
               "amount": str(amount), "status": "released",
               "provider": "demo", "reference": f"demo-{o.id}-{milestone}-{member_id}",
               "released_at": time.time()}
        releases.append(row)
        rows.append(row)
        member = s.get(db.User, member_id)
        if member:
            notify.send(member.phone, f"Order #{o.id}: ₹{amount} {milestone} payout released to you in the demo payment ledger.")
    _set(o, payout_releases=releases)
    LED.append("payout.milestone_released", {"milestone": milestone, "releases": rows},
               "system:fair-payout", o.id, s=s)

def _ensure_payment_milestones(s, o):
    milestones = dict(o.data.get("payment_milestones") or {})
    plan = _payment_milestones(o)
    for key, spec in plan.items():
        row = dict(milestones.get(key) or {})
        milestones[key] = {**spec, **{k:v for k,v in row.items() if k in ("status","paid_at","demo_reference","stock_reserved")}}
    _set(o, payment_milestones=milestones)
    return milestones

def demo_buyer_payment(user, oid, milestone):
    if user["role"] != "buyer":
        raise Err(403, "Only the buyer can make a demo payment")
    if milestone not in ("advance","production","delivery"):
        raise Err(422, "Choose advance, production or delivery")
    with db.S() as s:
        o = _order(s, oid, user)
        milestones = _ensure_payment_milestones(s, o)
        if milestone == "production":
            progress = _progress(o)["pct"]
            if progress < 50:
                raise Err(409, "The 25% production payment unlocks at 50% work progress")
            if milestones["advance"].get("status") != "paid":
                raise Err(409, "Pay the 25% advance first")
        if milestone == "delivery" and o.status not in ("closed","partially_delivered"):
            raise Err(409, "The 50% final payment unlocks after delivery sign-off")
        if milestones[milestone].get("status") == "paid":
            return _view(s, o, user)
        amount = D(milestones[milestone]["amount"])
        milestones[milestone]["status"] = "paid"
        milestones[milestone]["paid_at"] = time.time()
        milestones[milestone]["demo_reference"] = f"DEMO-{o.id}-{milestone.upper()}-{int(time.time())}"
        material = D(str(_card(o)["cost"]["material"])) * D(str(o.data["order"]["qty"]))
        percent = D(str(milestones[milestone]["percent"])) / D("100")
        milestones[milestone]["stock_reserved"] = str(E.q(min(material * percent, amount)))
        _set(o, payment_milestones=milestones)
        s.add(db.BuyerPayment(order_id=o.id, status={"advance":"advance","production":"advance","delivery":"paid"}[milestone],
                              amount=float(amount), paid_at=time.time(),
                              note=f"Demo milestone: {milestones[milestone]['label']}", actor_id=user["id"]))
        _release_member_milestone(s, o, milestone)
        _log(s, o, "payment.demo_received", user, {
            "milestone": milestone, "amount": str(amount),
            "member_amount": milestones[milestone]["member_amount"],
            "stock_reserved": milestones[milestone]["stock_reserved"],
        })
        s.commit()
        return _view(s, o, user)

def accept_quote(user, oid):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "quoted")
        if user["role"] == "leader" and not o.data.get("on_behalf"): raise Err(403, "Only the buyer can accept this quote")
        _set(o, "accepted"); _log(s, o, "quote.accepted", user, {"quote": o.data["quote"]}); s.commit()
        for leader in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True)):  # noqa: E712
            _queue_action(s, leader, "leader_order", o.id, "accepted_order_action", {
                "order": o.id, "price": o.data["quote"],
            }, "action_title_plan")
        return _view(s, o, user)

def buyer_counter_offer(user, oid, amount, note=""):
    if user["role"] != "buyer":
        raise Err(403, "Only the buyer can offer a counterprice")
    try:
        offered = D(str(amount))
    except Exception:
        raise Err(422, "Enter a valid counterprice")
    if not offered.is_finite() or offered <= 0:
        raise Err(422, "Counterprice must be above zero")
    with db.S() as s:
        o = _order(s, oid, user)
        if o.status not in ("submitted", "quoted"):
            raise Err(409, "Counterprices are only accepted before work starts")
        previous = o.data.get("counter_offer")
        history = list(o.data.get("counter_offer_history") or [])
        if previous:
            history.append(dict(previous))
        counter = {
            "amount": str(E.q(offered)),
            "note": str(note or "").strip()[:300],
            "status": "pending",
            "buyer_id": user["id"],
            "created": time.time(),
        }
        _set(o, counter_offer=counter, counter_offer_history=history)
        _log(s, o, "buyer.counter_offer", user,
             {"amount": counter["amount"], "note": counter["note"],
              "previous_quote": o.data.get("quote")})
        s.commit()
        for leader in s.scalars(select(db.User).where(
            db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True
        )):
            notify.send(leader.phone,
                        f"Buyer counter-offer for order #{o.id}: ₹{counter['amount']} per piece.")
        return _view(s, o, user)

def leader_resolve_counter_offer(user, oid, accept):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user)
        counter = dict(o.data.get("counter_offer") or {})
        if counter.get("status") != "pending":
            raise Err(409, "There is no pending buyer counter-offer")
        if accept:
            amount = counter["amount"]
            counter["status"] = "accepted"
            counter["resolved_by"] = user["id"]
            counter["resolved_at"] = time.time()
            _set(o, "quoted", counter_offer=counter, quote=amount)
            message = f"Your counter-offer for order #{o.id} was accepted at ₹{amount} per piece."
        else:
            counter["status"] = "rejected"
            counter["resolved_by"] = user["id"]
            counter["resolved_at"] = time.time()
            _set(o, counter_offer=counter)
            message = f"Your counter-offer for order #{o.id} was not accepted. The existing quote remains."
        _log(s, o, "leader.counter_offer_resolved", user,
             {"status": counter["status"], "amount": counter["amount"]})
        buyer = s.get(db.User, o.buyer_id)
        if buyer:
            notify.send(buyer.phone, message)
        s.commit()
        return _view(s, o, user)

# ---- leader ----
def review(user, oid):
    """Read-only price check and feasibility for the leader. Saves nothing and commits the group to nothing."""
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); od = o.data["order"]; dec = o.data.get("declined", [])
        rc = _card(o); p = E.price_check(od["qty"], **rc["cost"], offered=od["offered_price"])
        ms = [m for m in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "seller", db.User.active == True)) if m.id not in dec]  # noqa: E712
        a = E.allocate(od["qty"], rc["stages"], [{"id": m.id, "name": m.name, "skills": m.skills or [], "capacity": m.capacity or 1} for m in ms], days=od["deadline_days"]) if ms else {"feasible": False, "issues": ["No available members in the group"]}
        return {"rate_card": {"product": rc["product"], "version": rc["version"], "source": rc["source"]}, "price": p, "feasible": a["feasible"], "issues": a["issues"], "options": _options(od, rc, p, ms, dec, a)}
def _options(od, rc, p, ms, dec, a):
    """Revised price / smaller quantity / later deadline when the order is not viable. Empty when it is."""
    if a["feasible"]: return []
    if not ms: return [{"kind": "recruit", "label": "No members are available in the group. Add or reactivate a member first."}]
    return E.feasibility_options(od["qty"], rc["stages"], [{"id": m.id, "name": m.name, "skills": m.skills or [], "capacity": m.capacity or 1} for m in ms],
                                 od["deadline_days"], p["per_unit"]["floor"], od["offered_price"])
def quote(user, oid, counter=None, override_reason=None, guardrail_alert=True):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "submitted", "quoted"); od = o.data["order"]
        _snapshot(s, o)
        card = _card(o)
        p = E.price_check(od["qty"], **card["cost"], offered=od["offered_price"])
        try:
            proposed = D(str(counter if counter not in (None, "") else p["suggested_counter"]))
            if not proposed.is_finite() or proposed <= 0:
                raise ValueError()
        except (ArithmeticError, TypeError, ValueError):
            raise Err(422, "Counter price must be a positive number")

        quote_price = E.price_check(od["qty"], **card["cost"], offered=proposed)
        reason = str(override_reason or "").strip()
        override = None
        if quote_price["below_floor"]:
            if guardrail_alert:
                _price_guardrail_alert(
                    s, o.group_id, o.id, card["product"], od["qty"], quote_price,
                    "price_leader_quote",
                )
            if not reason:
                raise Err(428, i18n.t(
                    "price_override_prompt", _lang(s, user["id"]),
                    floor=quote_price["per_unit"]["floor"],
                    shortfall=quote_price["per_unit"]["shortfall"],
                    order_shortfall=quote_price["order_total"]["shortfall"],
                ))
            if len(reason) > 300:
                raise Err(422, "Override reason must be 300 characters or fewer")
            override = {
                "quote": str(proposed), "floor": quote_price["per_unit"]["floor"],
                "shortfall_per_piece": quote_price["per_unit"]["shortfall"],
                "shortfall_total": quote_price["order_total"]["shortfall"],
                "effective_hourly_estimate": quote_price["effective_hourly_at_offer"],
                "reason": reason, "actor_id": user["id"], "created": time.time(),
            }

        _set(o, "quoted", price=p, quote=str(proposed), guardrail_override=override)
        _log(s, o, "quote.sent", user, {
            "quote": str(proposed), "floor": p["per_unit"]["floor"],
            "rate_card_version": card["version"], "product": card["product"],
        })
        if override:
            LED.append("price.guardrail_overridden", {
                "order_id": o.id, "product": card["product"],
                "rate_card_version": card["version"], "quote": str(proposed),
                "floor": override["floor"],
                "shortfall_per_piece": override["shortfall_per_piece"],
                "shortfall_total": override["shortfall_total"],
                "effective_hourly_estimate": override["effective_hourly_estimate"],
                "reason": reason,
            }, f"leader:{user['id']}", o.id, s=s)
        s.commit()
        b = s.get(db.User, o.buyer_id)
        total = format(proposed * D(str(od["qty"])), "f").rstrip("0").rstrip(".")
        _queue_action(s, b, "quote", o.id, "quote_action",
                      {"order": o.id, "price": str(proposed), "total": total}, "action_title_quote")
        return _view(s, o, user)
def plan(user, oid):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "accepted", "planned"); dec = o.data.get("declined", [])
        ms = [m for m in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "seller", db.User.active == True))  # noqa: E712
              if m.id not in dec]
        if not ms: raise Err(409, "No available members")
        a = E.allocate(o.data["order"]["qty"], _card(o)["stages"], [{"id": m.id, "name": m.name, "skills": m.skills or [], "capacity": m.capacity or 1} for m in ms],
                       days=o.data["order"]["deadline_days"])
        if not a["feasible"]:
            od = o.data["order"]; rc = _card(o); p = E.price_check(od["qty"], **rc["cost"], offered=od["offered_price"])
            a["options"] = _options(od, rc, p, ms, dec, a)
        _set(o, "planned", plan=a, task_accepted=[]); _log(s, o, "plan.proposed", user, {"feasible": a["feasible"], "issues": a["issues"], "options": [x["kind"] for x in a.get("options", [])]}); s.commit()
        return _view(s, o, user)
def start(user, oid):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "planned"); a = o.data["plan"]
        if not a["feasible"]: raise Err(409, "Plan is not feasible: " + "; ".join(a["issues"]) + ". Options: " + " | ".join(x["label"] for x in a.get("options", [])) if a.get("options") else "Plan is not feasible: " + "; ".join(a["issues"]) + ". Replan, renegotiate, or deliver in parts.")
        due = time.time() + int(o.data["order"]["deadline_days"]) * 86400      # the real delivery date; reminders and risk checks count down from it
        _set(o, "in_production", due_at=due); _log(s, o, "production.started", user, {"assignments": len(a["assignments"]), "due_at": round(due)}); s.commit()
        for x in a["assignments"]:
            m = s.get(db.User, x["member"])
            args = {"order": o.id, "stage_code": x["stage"], "units": x["units"],
                    "pay": x["expected_pay"], "date": time.strftime("%d %b %Y", time.localtime(due))}
            if m.id in o.data.get("task_accepted", []):
                rendered = {**args, "stage": i18n.stage(x["stage"], m.lang)}
                notify.send(m.phone, i18n.t("task_started", m.lang or "en", **rendered))
            else:
                _queue_action(s, m, "task", o.id, "task_action", args, "action_title_task")
        return _view(s, o, user)
def _payout_lines(o, results=None):
    lines = []
    for x in o.data["plan"]["assignments"]:
        rw = min(int(o.data.get("rework", {}).get(_key(x), 0)), x["units"])
        r = (results or {}).get(_key(x), {"accepted": x["units"] - rw, "pending": rw})
        acc, pen = int(r.get("accepted", x["units"])), int(r.get("pending", 0))
        if acc < 0 or pen < 0 or acc + pen > x["units"]:
            raise Err(422, f"Invalid counts for {x['name']} ({x['stage']})")
        lines.append({"member": x["member"], "name": x["name"], "stage": x["stage"],
                      "accepted": acc, "pending": pen, "rate": x["rate"]})
    return lines

def payout_preview(user, oid):
    """Read-only payout totals for the leader's explicit confirmation step."""
    with db.S() as s:
        o = _order(s, oid, user)
        _need(o, "in_production", "payout_pending")
        return E.payout(_payout_lines(o))

def propose_payout(user, oid, results):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production", "payout_pending")
        lines = _payout_lines(o, results)
        _set(o, "payout_pending", payout=E.payout(lines), approvals={"leader": False, "members": []}, payout_at=time.time()); _log(s, o, "payout.proposed", user, {"total": o.data["payout"]["total"]}); s.commit()
        by_member = {}
        for line in o.data["payout"]["lines"]:
            totals = by_member.setdefault(line["member"], {"amount": D("0"), "units": 0, "pending": 0})
            totals["amount"] += D(line["total_expected"])
            totals["units"] += int(line["accepted"]) + int(line.get("pending", 0))
            totals["pending"] += int(line.get("pending", 0))
        for member_id, totals in by_member.items():
            member = s.get(db.User, member_id)
            _queue_action(s, member, "payout", o.id, "payout_action", {
                "order": o.id, "amount": str(totals["amount"]),
                "units": totals["units"], "pending": totals["pending"],
            }, "action_title_payout")
        units = sum(value["units"] for value in by_member.values())
        for leader in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True)):  # noqa: E712
            _queue_action(s, leader, "leader_payout", o.id, "leader_payout_action", {
                "order": o.id, "amount": o.data["payout"]["total"], "units": units,
            }, "action_title_leader_payout")
        return _view(s, o, user)
def _settle(s, o, user):
    ap, members = o.data["approvals"], {l["member"] for l in _lines(o)}
    if (o.status == "payout_pending" and ap["leader"] and len(ap["members"]) >= min(QUORUM, len(members))
            and not any(d["open"] for d in o.data.get("disputes", []))):
        _set(o, "settled"); _log(s, o, "payout.settled", user, {"approvers": ap, "total": o.data["payout"]["total"]})
def approve_payout(user, oid):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "payout_pending"); ap = dict(o.data["approvals"]); members = {l["member"] for l in _lines(o)}
        if user["role"] == "leader": ap["leader"] = True
        elif user["id"] in members and user["id"] not in ap["members"]: ap["members"] = ap["members"] + [user["id"]]
        elif user["id"] not in members: raise Err(403, "You have no pay line in this order")
        _set(o, approvals=ap); _log(s, o, "payout.approval", user)
        _settle(s, o, user)
        s.commit(); return _view(s, o, user)
def resolve_dispute(user, oid, idx, note=""):
    with db.S() as s:
        o = _order(s, oid, user); ds = [dict(d) for d in o.data.get("disputes", [])]
        if not 0 <= idx < len(ds): raise Err(404, "Dispute not found")
        ds[idx].update(open=False, note=str(note)[:300]); _set(o, disputes=ds); _log(s, o, "dispute.resolved", user, {"idx": idx}); _settle(s, o, user); s.commit(); return _view(s, o, user)
def add_member(user, phone, name, skills, capacity, language="en", voice_first=False):
    from auth import norm
    _leader_only(user)
    if language not in i18n.LANGUAGE_CODES:
        raise Err(422, "Choose a supported language")
    if voice_first is None:
        voice_first = False
    elif not isinstance(voice_first, bool):
        raise Err(422, "Voice-first preference must be true or false")
    with db.S() as s:
        p = norm(phone)
        if s.scalars(select(db.User).where(db.User.phone == p)).first(): raise Err(409, "Phone already registered")
        s.add(db.User(phone=p, name=str(name)[:80], role="seller", group_id=user["group_id"],
                      skills=list(skills or []), capacity=int(capacity or 0), lang=language,
                      preferred_language=language, voice_first=bool(voice_first)))
        s.commit()
        return {"ok": True}

def update_member_preferences(user, member_id, language=None, voice_first=None):
    _leader_only(user)
    if language is not None and language not in i18n.LANGUAGE_CODES:
        raise Err(422, "Choose a supported language")
    if voice_first is not None and not isinstance(voice_first, bool):
        raise Err(422, "Voice-first preference must be true or false")
    if language is None and voice_first is None:
        raise Err(422, "Provide a language or voice-first preference")
    with db.S() as s:
        member = s.scalars(select(db.User).where(
            db.User.id == member_id,
            db.User.group_id == user["group_id"],
            db.User.role == "seller",
            db.User.active == True,  # noqa: E712
        )).first()
        if not member:
            raise Err(404, "Member not found")
        if language is not None:
            member.lang = language
            member.preferred_language = language
        if voice_first is not None:
            member.voice_first = voice_first
        s.commit()
        return {"ok": True, "language": member.preferred_language or member.lang or "en",
                "voice_first": bool(member.voice_first)}

def members(user):
    _leader_only(user)
    with db.S() as s:
        return [{"id": m.id, "name": m.name, "phone": m.phone, "skills": m.skills,
                 "capacity": m.capacity, "language": m.preferred_language or m.lang or "en",
                 "voice_first": bool(m.voice_first), "last_active_at": m.last_active_at}
                for m in s.scalars(select(db.User).where(db.User.group_id == user["group_id"], db.User.role == "seller", db.User.active == True))]  # noqa: E712

# ---- seller (SHG member): sees ONLY her own lines ----
def tasks(user):
    with db.S() as s:
        out = []; lang = _lang(s, user["id"])
        for o in s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"]).order_by(db.Order.id.desc())):
            data = o.data if isinstance(o.data, dict) else {}
            assignments = (data.get("plan") or {}).get("assignments", []) if isinstance((data.get("plan") or {}), dict) else []
            if not isinstance(assignments, list):
                assignments = []
            stage_progress = {}
            for assignment in assignments:
                if not isinstance(assignment, dict):
                    continue
                stage = assignment.get("stage", "work")
                progress = stage_progress.setdefault(stage, {"name": stage, "units": 0, "done": 0})
                units = max(0, int(assignment.get("units") or 0))
                progress["units"] += units
                progress_key = f"{assignment.get('member')}:{stage}"
                progress["done"] += min(int((data.get("progress") or {}).get(progress_key, 0)) if isinstance(data.get("progress"), dict) else 0, units)
            journey = [{**stage, "pct": int(100 * stage["done"] / stage["units"]) if stage["units"] else 0}
                       for stage in stage_progress.values()]
            for x in assignments:
                if not isinstance(x, dict) or x.get("member") != user["id"]:
                    continue
                stage = x.get("stage", "work")
                sample = next((q for q in reversed(data.get("quality", []) or [])
                                   if isinstance(q, dict)
                                   if q.get("member") == user["id"] and q.get("stage") == stage), None)
                coaching_tips = {
                    "loose_thread": "Trim the loose thread.",
                    "uneven_stitch": "Check the stitching and make the line even.",
                    "puckered_seam": "Press the seam flat.",
                    "handle_not_centred": "Check that the handle is centred.",
                    "colour_variation": "Compare the colour in daylight.",
                }
                coaching_tip = coaching_tips.get((sample or {}).get("reason_code"), "") if sample else ""
                if not coaching_tip and sample:
                    screening_items = ((sample.get("screening") or {}).get("items") or [])
                    for item in screening_items:
                        if isinstance(item, dict) and item.get("result") in ("possible_defect", "cannot_tell"):
                            coaching_tip = str(item.get("note") or "")[:160]
                            break
                units = max(0, int(x.get("units") or 0))
                progress = data.get("progress") if isinstance(data.get("progress"), dict) else {}
                progress_key = f"{user['id']}:{stage}"
                out.append({"order_id": o.id, "status": o.status, "status_label": i18n.status_label(o.status, lang), **x, "accepted": user["id"] in (data.get("task_accepted") or []), "done": min(int(progress.get(progress_key, 0)), units),
                            "product": ((data.get("rate_card") or {}).get("product", defaults.DEFAULT_PRODUCT) if isinstance(data.get("rate_card"), dict) else defaults.DEFAULT_PRODUCT),
                            "quantity": (data.get("order") or {}).get("qty", units) if isinstance(data.get("order"), dict) else units,
                            "due_at": data.get("due_at"),
                            "days_left": _days_left(o), "journey": journey,
                            "quality": ({"status": sample["status"], "status_label": i18n.status_label(sample["status"], lang),
                                         "reason": sample.get("reason", ""), "rework": sample.get("rework", 0),
                                         "note": sample.get("leader_note", ""), "ts": sample.get("ts"),
                                         "coaching_tip": coaching_tip} if sample else None),
                            "checklist": [c["text"] for c in _checklist(o) if isinstance(c, dict) and c.get("text")] if o.status == "in_production" else []})
        return out
def earnings(user):
    with db.S() as s:
        out = []; lang = _lang(s, user["id"])
        for o in s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"]).order_by(db.Order.id.desc())):
            data = o.data if isinstance(o.data, dict) else {}
            for l in _lines(o):
                if l.get("member") == user["id"]:
                    disputes = [{"open": d.get("open", False), "reason": d.get("reason", ""), "note": d.get("note", ""),
                                "ts": d.get("ts")} for d in (data.get("disputes") or []) if isinstance(d, dict) and d.get("uid") == user["id"]]
                    releases = [r for r in (data.get("payout_releases") or []) if isinstance(r, dict) and r.get("member") == user["id"]]
                    approvals = data.get("approvals") if isinstance(data.get("approvals"), dict) else {}
                    approved_members = approvals.get("members") if isinstance(approvals.get("members"), list) else []
                    released_total = D("0")
                    for release in releases:
                        try:
                            released_total += D(str(release.get("amount") or 0))
                        except (ArithmeticError, ValueError, TypeError):
                            continue
                    out.append({"order_id": o.id, "status": o.status, "status_label": i18n.status_label(o.status, lang), "line": l, "explain": i18n.explain(l, lang),
                                "approved_by_me": user["id"] in approved_members,
                                "leader_approved": bool(approvals.get("leader")),
                                "payout_releases": releases,
                                "released_total": str(released_total),
                                "disputes": disputes})
        return out


def _period_for_timestamp(value):
    # Payout records use epoch timestamps. The business period follows India Standard Time.
    return time.strftime("%Y-%m", time.gmtime(float(value or 0) + 19800))


def record_member_pay_adjustment(user, member_id, kind, amount, reason,
                                 order_id=None, period=None):
    """Leader records a reasoned member advance/deduction, audited in the append-only ledger."""
    _leader_only(user)
    if kind not in ("advance", "deduction"):
        raise Err(422, "Adjustment type must be advance or deduction")
    try:
        amount = D(str(amount)).quantize(D("0.01"))
    except Exception:
        raise Err(422, "Adjustment amount must be a positive number")
    if not amount.is_finite() or amount <= 0:
        raise Err(422, "Adjustment amount must be a positive number")
    reason = str(reason or "").strip()[:300]
    if not reason:
        raise Err(422, "Give a reason for this adjustment")
    try:
        member_id = int(member_id)
        order_id = int(order_id) if order_id not in (None, "") else None
    except (TypeError, ValueError):
        raise Err(422, "Choose a valid member and order")
    period = str(period or "").strip()
    if order_id is None:
        try:
            year, month = (int(part) for part in period.split("-"))
            if len(period) != 7 or not 1 <= month <= 12 or not 2000 <= year <= 2100:
                raise ValueError()
        except (TypeError, ValueError):
            raise Err(422, "Use a pay period in YYYY-MM format or specify an order")
    with db.S() as s:
        member = s.get(db.User, member_id)
        if not member or member.role != "seller" or member.group_id != user["group_id"] or not member.active:
            raise Err(404, "Member not found in your group")
        order = None
        if order_id is not None:
            order = s.get(db.Order, order_id)
            if not order or order.group_id != user["group_id"]:
                raise Err(404, "Order not found in your group")
            assigned = any(
                int(line.get("member", -1)) == member_id
                for line in (order.data.get("plan") or {}).get("assignments", [])
            )
            has_pay_line = any(
                int(line.get("member", -1)) == member_id
                for line in _lines(order)
            )
            if not (assigned or has_pay_line):
                raise Err(404, "Member has no pay record for this order")
            period = _period_for_timestamp(order.data.get("payout_at") or order.created)
        adjustment = db.MemberPayAdjustment(
            group_id=user["group_id"], member_id=member_id, order_id=order_id,
            period=period, kind=kind, amount=amount, reason=reason,
            actor_id=user["id"], created=time.time(),
        )
        s.add(adjustment); s.flush()
        LED.append(
            "pay.adjustment_recorded",
            {"adjustment_id": adjustment.id, "member_id": member_id,
             "kind": kind, "amount": str(amount), "reason": reason, "period": period},
            f"leader:{user['id']}", order_id=order_id, s=s,
        )
        s.commit()
        return {"id": adjustment.id, "member_id": member_id, "kind": kind,
                "amount": str(amount), "period": period, "order_id": order_id}


def member_pay_explanation(user, member_id=None, order_id=None, period=None):
    """Build a DB-backed explanation. Sellers can read themselves; leaders only their own group."""
    if user["role"] not in ("seller", "leader"):
        raise Err(403, "Only a member or group leader can view this pay breakdown")
    if user["role"] == "seller":
        if member_id not in (None, "", user["id"]):
            raise Err(403, "Members can only view their own pay")
        member_id = user["id"]
    try:
        member_id = int(member_id if member_id not in (None, "") else user["id"])
        order_id = int(order_id) if order_id not in (None, "") else None
    except (TypeError, ValueError):
        raise Err(422, "Choose a valid member or order")
    with db.S() as s:
        member = s.get(db.User, member_id)
        if not member or member.role != "seller" or member.group_id != user["group_id"]:
            raise Err(404, "Member not found in your group")
        orders = list(s.scalars(select(db.Order).where(
            db.Order.group_id == user["group_id"]
        ).order_by(db.Order.id.desc())))
        pay_orders = [
            order for order in orders
            if any(int(line.get("member", -1)) == member_id for line in _lines(order))
        ]
        if order_id is not None:
            selected = [order for order in pay_orders if order.id == order_id]
            if not selected:
                raise Err(404, "No payout for this member and order")
        else:
            selected_period = str(period or "").strip()
            if selected_period:
                selected = [
                    order for order in pay_orders
                    if _period_for_timestamp(order.data.get("payout_at") or order.created) == selected_period
                ]
                if not selected:
                    raise Err(404, "No payout recorded for that period")
            elif pay_orders:
                latest_period = _period_for_timestamp(
                    pay_orders[0].data.get("payout_at") or pay_orders[0].created
                )
                selected = [
                    order for order in pay_orders
                    if _period_for_timestamp(order.data.get("payout_at") or order.created) == latest_period
                ]
                selected_period = latest_period
            else:
                return {"status": "no_payout", "member_id": member_id}
        if order_id is not None:
            selected_period = _period_for_timestamp(
                selected[0].data.get("payout_at") or selected[0].created
            )
        adjustment_query = select(db.MemberPayAdjustment).where(
            db.MemberPayAdjustment.group_id == user["group_id"],
            db.MemberPayAdjustment.member_id == member_id,
        )
        if order_id is not None:
            adjustment_query = adjustment_query.where(
                db.MemberPayAdjustment.order_id == order_id
            )
        else:
            adjustment_query = adjustment_query.where(
                db.MemberPayAdjustment.period == selected_period
            )
        adjustments = list(s.scalars(adjustment_query.order_by(db.MemberPayAdjustment.id)))
        adjustment_actors = {
            row.id: s.get(db.User, row.actor_id) for row in adjustments
        }
        order_breakdowns = []
        for order in selected:
            approval_events = list(s.scalars(select(db.LedgerEvent).where(
                db.LedgerEvent.order_id == order.id,
                db.LedgerEvent.type == "payout.approval",
            )))
            approver_ids = set()
            roles_by_id = {}
            for event in approval_events:
                try:
                    role, ident = event.actor.split(":", 1)
                    ident = int(ident)
                except (AttributeError, ValueError):
                    continue
                if role in ("leader", "seller"):
                    approver_ids.add(ident); roles_by_id[ident] = role
            approvers = []
            if approver_ids:
                for approver in s.scalars(select(db.User).where(
                        db.User.id.in_(approver_ids), db.User.group_id == user["group_id"])):
                    approvers.append({
                        "id": approver.id, "name": approver.name,
                        "actor_role": roles_by_id.get(approver.id),
                    })
            quality_rows = []
            for row in order.data.get("quality", []):
                if int(row.get("member", -1)) != member_id:
                    continue
                actor = s.get(db.User, row.get("decided_by")) if row.get("decided_by") else None
                quality_rows.append({
                    **row,
                    "source_language": (actor.preferred_language or actor.lang) if actor else None,
                })
            raw_order = {
                "id": order.id, "status": order.status, "created": order.created,
                "payout_at": order.data.get("payout_at"), "data": {
                    **order.data, "quality": quality_rows,
                },
            }
            order_adjustments = [
                {"kind": row.kind, "amount": row.amount, "reason": row.reason,
                 "source_language": ((adjustment_actors[row.id].preferred_language
                                      or adjustment_actors[row.id].lang)
                                     if adjustment_actors.get(row.id) else None)}
                for row in adjustments
                if row.order_id == order.id
            ]
            if order_id is None and order.id == selected[0].id:
                order_adjustments.extend(
                    {"kind": row.kind, "amount": row.amount, "reason": row.reason,
                     "source_language": ((adjustment_actors[row.id].preferred_language
                                          or adjustment_actors[row.id].lang)
                                         if adjustment_actors.get(row.id) else None)}
                    for row in adjustments if row.order_id is None
                )
            breakdown = pay_explainer.build_order_breakdown(
                raw_order, member_id, order_adjustments, approvers
            )
            if breakdown:
                order_breakdowns.append(breakdown)
        period_name = selected_period
        if order_id is not None:
            period_name = f"Order #{order_id}"
        breakdown = pay_explainer.build_period_breakdown(period_name, order_breakdowns)
        if not breakdown:
            return {"status": "no_payout", "member_id": member_id}
        if order_id is None:
            other_periods = []
            grouped = {}
            for row in pay_orders:
                key = _period_for_timestamp(row.data.get("payout_at") or row.created)
                grouped.setdefault(key, []).append(row.id)
            for key, ids in sorted(grouped.items(), reverse=True):
                if key == selected_period:
                    continue
                other_periods.append(f"{key} (orders {', '.join('#' + str(oid) for oid in ids[:3])})")
                if len(other_periods) == 3:
                    break
        else:
            other_periods = []
        breakdown["other_periods"] = ", ".join(other_periods) or "-"
        translated = pay_explainer.translated_reasons(breakdown, user.get("lang") or "en")
        message, voice_summary = pay_explainer.render_breakdown(
            breakdown, user.get("lang") or "en", translated
        )
        return {"status": "ok", "member_id": member_id, "period": selected_period,
                "breakdown": breakdown, "message": message, "voice_summary": voice_summary}

def seller_home(user, now=None):
    """Build the member's private live summary from her own tasks, pay lines and ledger events."""
    if user["role"] != "seller": raise Err(403, "Only a member can view this dashboard")
    now = time.time() if now is None else now
    mine, pays = tasks(user), earnings(user)
    week_start = now - 7 * 86400
    with db.S() as s:
        profile = s.get(db.User, user["id"])
        leaders = list(s.scalars(select(db.User).where(
            db.User.group_id == user["group_id"], db.User.role == "leader", db.User.active == True
        )).all())  # noqa: E712
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"])).all())
        order_ids = [o.id for o in orders]
        logs = list(s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id.in_(order_ids), db.LedgerEvent.actor == f"seller:{user['id']}"
        ).order_by(db.LedgerEvent.i)).all()) if order_ids else []
        recent_events = list(s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.order_id.in_(order_ids)
        ).order_by(db.LedgerEvent.i.desc()).limit(200)).all()) if order_ids else []
        latest_seq = s.scalar(select(func.max(db.LedgerEvent.i)))
        previous = {}
        pieces_this_week = 0
        for event in logs:
            if event.type != "progress.reported":
                continue
            payload = event.payload or {}
            key = (event.order_id, payload.get("stage"))
            done = int(payload.get("done") or 0)
            if (event.ts or 0) >= week_start:
                pieces_this_week += max(0, done - previous.get(key, 0))
            previous[key] = done
        import events as event_projection
        latest = []
        orders_by_id = {order.id: order for order in orders}
        for event in recent_events:
            message = event_projection.project(event, user, orders_by_id.get(event.order_id))
            if message:
                latest.append(message)
            if len(latest) == 3:
                break
        quality_view = quality_learning.member_quality_view(user["id"], orders)
        return {"tasks": mine, "earnings": pays,
                "profile": {"name": profile.name, "skills": profile.skills or [], "capacity": profile.capacity or 0,
                            "language": profile.lang or "en", "consented": bool(profile.consent_at)},
                "leader": [{"name": leader.name, "phone": leader.phone} for leader in leaders],
                "pieces_this_week": pieces_this_week,
                "pay_waiting": sum(
                    float(entry["line"].get("total_expected") or 0)
                    for entry in pays
                    if entry["status"] == "payout_pending"
                    and isinstance(entry.get("line"), dict)
                ),
                "quality_coaching": quality_view["history"],
                "quality_trend": quality_view["trend"],
                "latest_updates": latest, "last_seq": -1 if latest_seq is None else latest_seq}
def decline(user, oid, reason=""):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "accepted", "planned")
        assignment = next((x for x in (o.data.get("plan") or {}).get("assignments", []) if x["member"] == user["id"]), None)
        if assignment is None: raise Err(403, "You have no task in this order")
        reason = str(reason).strip()[:200]
        details = list(o.data.get("decline_details", []))
        details.append({"member": user["id"], "name": user["name"], "stage": assignment["stage"], "reason": reason})
        _set(o, "accepted", plan=None, task_accepted=[], declined=o.data.get("declined", []) + [user["id"]], decline_details=details)
        _log(s, o, "member.declined", user, {"stage": assignment["stage"], "reason": reason}); s.commit()
        suffix = f" Reason: {reason}" if reason else ""
        _tell(s, o.group_id, "leader", f"{user['name']} cannot do her task in order #{o.id}.{suffix} No penalty. Send PLAN {o.id} to replan.")
        return {"ok": True}
def accept_task(user, oid):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "planned", "in_production")
        if not any(x["member"] == user["id"] for x in (o.data.get("plan") or {}).get("assignments", [])): raise Err(403, "You have no task in this order")
        acc = list(o.data.get("task_accepted", []))
        if user["id"] in acc: return {"ok": True, "already": True, "accepted": len(acc), "of": _n_members(o)}     # tapping twice changes nothing and does not ping the leader again
        acc.append(user["id"])
        _set(o, task_accepted=acc); _log(s, o, "task.accepted", user); s.commit()
        _tell(s, o.group_id, "leader", f"{user['name']} accepted her task in order #{o.id} ({len(acc)}/{_n_members(o)} accepted).")
        return {"ok": True, "already": False, "accepted": len(acc), "of": _n_members(o)}
def report_issue(user, oid, text):
    """A member reports a problem, delay or material need. The leader decides what happens next."""
    with db.S() as s:
        o = _order(s, oid, user); text = str(text).strip()[:300]
        if not text: raise Err(422, "Please describe the problem")
        _log(s, o, "member.issue", user, {"text": text}); s.commit()
        _tell(s, o.group_id, "leader", f"{user['name']} reports a problem in order #{o.id}: {text}")
        return {"ok": True}
def dispute(user, oid, reason):
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "payout_pending")
        if not any(l["member"] == user["id"] for l in _lines(o)): raise Err(403, "You have no pay line in this order")
        _set(o, disputes=o.data.get("disputes", []) + [{"uid": user["id"], "name": user["name"], "reason": str(reason)[:300], "open": True, "ts": time.time()}])
        _log(s, o, "dispute.opened", user); s.commit(); _tell(s, o.group_id, "leader", f"{user['name']} disputed pay in order #{o.id}.")
        return {"ok": True}

# ---- consent + officer (aggregate only, small groups suppressed) ----
def consent(user):
    with db.S() as s:
        u = s.get(db.User, user["id"]); u.consent_at = time.time(); LED.append("consent.recorded", {"purpose": "order processing and earnings records"}, f"{user['role']}:{user['id']}", s=s); s.commit()
        return {"ok": True}
def officer_summary(min_cell=3):
    with db.S() as s:
        rows = []
        for g in s.scalars(select(db.Group)):
            os_ = list(s.scalars(select(db.Order).where(db.Order.group_id == g.id)))
            base = {"group": g.name, "block": g.block, "district": g.district}
            if len(os_) < min_cell:
                rows.append({**base, "group": "Suppressed", "block": "Suppressed", "district": "Suppressed", "orders": f"<{min_cell}"})
                continue
            quality_samples = list(s.scalars(select(db.QualitySample).where(
                db.QualitySample.order_id.in_([o.id for o in os_])
            ))) if os_ else []
            decided = [x for x in quality_samples if x.status == "decided"]
            reworked = [x for x in decided if x.decision == "rework"]
            rework_rate = round(len(reworked) * 100 / len(decided), 1) if decided else None
            reason_counts = {}
            for x in reworked:
                reason = x.reason_code or "other"
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
            top_reasons = [{"reason": k, "count": v} for k, v in sorted(reason_counts.items(), key=lambda x: (-x[1], x[0]))[:5]]
            rework_avoided = sum(
                quality_learning.rework_avoided(o.data)["estimate_rupees"] for o in os_
            )
            rows.append({**base, "orders": len(os_), "settled": sum(o.status in POST_PAY for o in os_),
                         "in_progress": sum(o.status in ("accepted", "planned", "in_production", "payout_pending") for o in os_),
                         "in_delivery": sum(o.status in ("ready_for_delivery", "dispatched", "partially_delivered") for o in os_),
                         "closed": sum(o.status == "closed" for o in os_), "blocked": sum(o.status == "blocked" for o in os_), "cancelled": sum(o.status == "cancelled" for o in os_),
                         "underpriced_offers": sum(bool((o.data.get("price") or {}).get("loss_making")) for o in os_),
                         "open_disputes": sum(d["open"] for o in os_ for d in o.data.get("disputes", [])),
                         "escalated_open": sum(1 for o in os_ for d in o.data.get("disputes", []) if d["open"] and d.get("escalated"))
                                           + sum(1 for o in os_ for d in o.data.get("quality", []) if d["status"] == "pending" and d.get("escalated")),
                         "quality_rework_rate": rework_rate,
                         "quality_decision_sample_size": len(decided),
                         "top_rework_categories": top_reasons,
                         "rework_avoided_estimate_rupees": round(rework_avoided, 2),
                         "rework_avoided_notice": "Estimate only; recorded cost basis; does not change pay."})
        return rows


# ---- progress, first-sample quality gate, deadline risk (the leader decides; nothing here moves money) ----
def report_done(user, oid, n, stage=None):
    """Member adds pieces she finished. Cumulative; capped at her task size."""
    try: n = int(n); assert n > 0
    except Exception: raise Err(422, "Send a positive number of pieces, e.g. DONE 1 20")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production")
        mine = [x for x in (o.data.get("plan") or {}).get("assignments", []) if x["member"] == user["id"]]
        if not mine: raise Err(403, "You have no task in this order")
        pr = dict(o.data.get("progress", {}))
        if stage is not None:
            x = next((x for x in mine if x["stage"] == str(stage)), None)
            if x is None: raise Err(403, "You have no task for that stage")
        else:
            x = next((x for x in mine if pr.get(_key(x), 0) < x["units"]), mine[-1])
        pr[_key(x)] = min(x["units"], pr.get(_key(x), 0) + n)
        _set(o, progress=pr); _log(s, o, "progress.reported", user, {"stage": x["stage"], "done": pr[_key(x)], "of": x["units"]}); s.commit()
        if pr[_key(x)] >= x["units"]: _tell(s, o.group_id, "leader", f"{user['name']} finished {x['stage']} x{x['units']} for order #{o.id}.")
        return {"order_id": o.id, "stage": x["stage"], "done": pr[_key(x)], "units": x["units"]}

def submit_sample(user, oid, note="", photo=None):
    """First-piece check: a member sends a sample (photo optional). The AI pre-screens the photo against the buyer's checklist and FLAGS
    possible defects with a confidence level; it makes no pass/fail decision. A person (the leader) reviews it."""
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production")
        x = next((x for x in (o.data.get("plan") or {}).get("assignments", []) if x["member"] == user["id"]), None)
        if not x: raise Err(403, "You have no task in this order")
        qs = list(o.data.get("quality", []))
        if any(q["member"] == user["id"] and q["status"] == "pending" for q in qs): raise Err(409, "Your last sample is still waiting for the leader")
        photo = photo if isinstance(photo, str) and photo.split(";")[0] in ("data:image/jpeg", "data:image/png", "data:image/webp") and len(photo) <= 250_000 else None
        prepared = prepare(photo) if photo else None
        if prepared:
            key = QualityStorage().put(prepared["sha256"], prepared["mime"], prepared["bytes"])
            attempt_no = sum(1 for q in qs if q["member"] == user["id"]) + 1
            image = db.QualityImage(
                sha256=f"{oid}:{user['id']}:{x['stage']}:{attempt_no}:{prepared['sha256']}", mime=prepared["mime"], width=prepared["width"], height=prepared["height"],
                bytes=len(prepared["bytes"]), storage_key=key, exif_stripped=prepared["exif_stripped"],
                faces_blurred=prepared["faces_blurred"], uploaded_by=user["id"], order_id=oid,
                created_at=time.time(), retention_until=time.time() + int(os.getenv("QUALITY_PHOTO_RETENTION_DAYS", "60")) * 86400,
                consent_ok=bool((o.data.get("quality_consent") or {}).get("group")),
            )
            s.add(image); s.flush()
            image_id = image.id
            photo = prepared["data_url"]
        else:
            image_id = None
        attempt_no = sum(1 for q in qs if q["member"] == user["id"]) + 1
        quality_sample = db.QualitySample(order_id=oid, member_id=user["id"], stage=x["stage"], image_id=image_id,
                                          attempt_no=attempt_no, status="received", created_at=time.time())
        s.add(quality_sample); s.flush()
        qs.append({"i": len(qs), "member": user["id"], "name": user["name"], "stage": x["stage"], "note": str(note)[:200], "photo": photo, "status": "pending", "ts": time.time(), "image_id": image_id, "sample_id": quality_sample.id})
        quality_spec = s.scalars(select(db.QualitySpec).where(db.QualitySpec.order_id == oid)).first()
        if not quality_spec:
            od = o.data.get("order", {})
            quality_spec = db.QualitySpec(
                order_id=oid,
                checklist=_checklist(o), reference_image_id=o.data.get("quality_reference_image_id"),
                size_target_cm=_size_target_cm(od),
                tolerance_pct=float(os.getenv("QUALITY_SIZE_TOLERANCE_PCT", "5")),
                colour_target=_colour_target(od),
                approved_by_leader=False,
                version=1,
            )
            s.add(quality_spec)
        size_matters = bool((o.data.get("order") or {}).get("size") or any(
            "size" in str(item.get("text", "")).lower() for item in _checklist(o)
        ))
        measuring_card_tip = False
        if size_matters:
            chat_state = s.get(db.ChatState, user["phone"])
            history = list(chat_state.history or []) if chat_state else []
            already_taught = any(isinstance(event, dict) and event.get("event") == "quality_measuring_card_taught"
                                 for event in history)
            if not already_taught:
                measuring_card_tip = True
                if chat_state:
                    history.append({"event": "quality_measuring_card_taught", "ts": time.time()})
                    chat_state.history = history
                    chat_state.updated_at = time.time()
                else:
                    s.add(db.ChatState(phone=user["phone"], step="menu", data={},
                                       history=[{"event": "quality_measuring_card_taught", "ts": time.time()}],
                                       lang=user.get("lang", "en"), updated_at=time.time()))
        _set(o, quality=qs); _log(s, o, "quality.sample_submitted", user, {"i": len(qs) - 1, "photo": bool(photo)}); s.commit()
        i, stage, checklist = len(qs) - 1, x["stage"], _checklist(o)
    sc = screening.screen(photo, checklist, stage, note)                          # the network call runs with no database session held open
    local_agents = _local_quality_agents(photo, (o.data.get("order") or {}), quality_spec) if photo else []
    sc["agents"] = local_agents
    with db.S() as s:
        o = s.get(db.Order, oid); qs = [dict(q) for q in o.data.get("quality", [])]
        qs[i]["screening"] = sc
        if sc["status"] == "retake":
            qs[i]["status"] = "retake"
            qs[i]["reason"] = sc.get("summary", "Please send a clearer sample photo.")
        _set(o, quality=qs)
        _log(s, o, "quality.ai_screened", {"role": "system", "id": "ai"}, {"i": i, "status": sc["status"], "flagged": sc.get("flagged", 0), "model": sc["model"],
             "flags": [{"id": f["id"], "confidence": f["confidence"]} for f in screening.flags(sc)]}); s.commit()
        quality_sample = s.get(db.QualitySample, qs[i].get("sample_id"))
        if quality_sample:
            quality_sample.status = "retake" if sc["status"] == "retake" else "checked"
            quality_sample.ai_result = sc
            quality_sample.agent_versions = {"screening": sc.get("model", ""), "prompt": "phase1-v1"}
            quality_sample.checked_at = time.time()
            s.commit()
        nm = user["name"].lower(); ai = screening.describe(sc)
        if sc["status"] != "retake":
            _tell(s, o.group_id, "leader", f"{user['name']} sent a first {stage} sample for order #{oid}{' with a photo' if photo else ''}.\n{ai}\nSend PASS {oid} {nm} or REWORK {oid} {nm} <pieces> <reason>.")
    card_path = "/api/quality/measuring-card.pdf"
    card_url = os.getenv("PUBLIC_URL", "").rstrip("/") + card_path
    return {"ok": True, "photo": bool(photo), "screening": sc,
            "measuring_card_tip": measuring_card_tip,
            "measuring_card_url": (card_url if os.getenv("PUBLIC_URL") else card_path) if measuring_card_tip else None}

def rescreen(user, oid, i):
    """Leader asks for the AI check again (e.g. it was unavailable the first time). Only on a sample still waiting for her decision."""
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production"); qs = o.data.get("quality", [])
        if not 0 <= i < len(qs) or qs[i]["status"] != "pending": raise Err(404, "No sample waiting for review with that number")
        photo, stage, note, checklist = qs[i].get("photo"), qs[i]["stage"], qs[i].get("note", ""), _checklist(o)
        quality_spec = s.scalars(select(db.QualitySpec).where(db.QualitySpec.order_id == oid)).first()
        order_data = o.data.get("order") or {}
    sc = screening.screen(photo, checklist, stage, note)
    if photo:
        sc["agents"] = _local_quality_agents(photo, order_data, quality_spec)
    with db.S() as s:
        o = _order(s, oid, user); qs = [dict(q) for q in o.data.get("quality", [])]; qs[i]["screening"] = sc; _set(o, quality=qs)
        _log(s, o, "quality.ai_screened", user, {"i": i, "status": sc["status"], "flagged": sc.get("flagged", 0), "rerun": True}); s.commit(); return _view(s, o, user)

def get_checklist(user, oid):
    """Leaders and the members working on the order can read the standard they are judged against. Buyers and officers cannot."""
    if user["role"] not in ("leader", "seller"): raise Err(403, "Not allowed")
    with db.S() as s: return _checklist(_order(s, oid, user))

def set_checklist(user, oid, items):
    """The leader edits the buyer-specification checklist (add what the buyer said on the phone, remove what does not apply)."""
    _leader_only(user)
    try: cl = screening.normalise_checklist(items)
    except ValueError as e: raise Err(422, str(e))
    with db.S() as s:
        o = _order(s, oid, user)
        if o.status in POST_PAY + ("blocked", "cancelled"): raise Err(409, "This order is already settled")
        _set(o, checklist=cl)
        spec = s.scalars(select(db.QualitySpec).where(db.QualitySpec.order_id == oid)).first()
        if spec:
            spec.checklist = cl
            spec.approved_by_leader = True
            spec.version = (spec.version or 1) + 1
        else:
            s.add(db.QualitySpec(
                order_id=oid, checklist=cl, tolerance_pct=float(os.getenv("QUALITY_SIZE_TOLERANCE_PCT", "5")),
                reference_image_id=o.data.get("quality_reference_image_id"), approved_by_leader=True, version=1,
            ))
        _log(s, o, "quality.checklist_set", user, {"criteria": len(cl)}); s.commit(); return cl

def review_sample(user, oid, who, decision, rework=0, reason="", item_verdicts=None, note=""):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production")
        qs = [dict(q) for q in o.data.get("quality", [])]
        q = next((q for q in qs if q["status"] == "pending" and (q["name"].lower() == str(who).lower() or str(q["member"]) == str(who))), None)
        if not q: raise Err(404, f"No sample from {who} is waiting for review")
        rw = dict(o.data.get("rework", {}))
        if decision == "pass": q.update(status="passed", rework=0); rw.pop(f"{q['member']}:{q['stage']}", None)
        else:
            units = next(x["units"] for x in o.data["plan"]["assignments"] if x["member"] == q["member"] and x["stage"] == q["stage"])
            try: n = int(rework); assert 1 <= n <= units
            except Exception: raise Err(422, f"Say how many pieces need rework (1 to {units}), e.g. REWORK {o.id} {q['name'].lower()} 4 stitching loose")
            q.update(status="rework", rework=n, reason=str(reason or "see leader")[:200]); rw[f"{q['member']}:{q['stage']}"] = n
        q.update(decided_by=user["id"], decided_ts=time.time())
        if note:
            q["leader_note"] = str(note)[:200]
        sc = q.get("screening") or {}; q["ai_flagged"] = sc.get("flagged", 0); _set(o, quality=qs, rework=rw)               # kept so the leader's decision can be compared with the AI's flags later
        quality_sample = s.get(db.QualitySample, q.get("sample_id"))
        if not quality_sample:
            quality_sample = s.scalars(select(db.QualitySample).where(
                db.QualitySample.order_id == oid, db.QualitySample.member_id == q["member"],
                db.QualitySample.status.in_(("received", "checked")),
            ).order_by(db.QualitySample.id.desc())).first()
        if quality_sample:
            quality_sample.status = "decided"
            quality_sample.decision = "pass" if decision == "pass" else "rework"
            quality_sample.rework_pieces = q.get("rework", 0)
            quality_sample.reason_code = str(reason or "")[:80] or None
            quality_sample.reason_text = str(reason or "")[:200] or None
            quality_sample.decided_by = user["id"]
            quality_sample.decided_at = time.time()
            ai_items = {item.get("id"): item for item in sc.get("items", [])}
            supplied = {}
            for verdict in item_verdicts or []:
                if not isinstance(verdict, dict) or verdict.get("verdict") not in ("ok", "defect"):
                    continue
                supplied[str(verdict.get("item") or verdict.get("id") or "")] = verdict["verdict"]
            for criterion in _checklist(o):
                item = ai_items.get(criterion["id"], {})
                ai_status = "ok" if item.get("result") == "met" else "defect" if item.get("result") == "possible_defect" else "unsure"
                confidence = {"high": 0.9, "medium": 0.65, "low": 0.3}.get(item.get("confidence"))
                human_verdict = supplied.get(criterion["id"], "ok" if decision == "pass" else "defect")
                s.add(db.QualityLabel(
                    sample_id=quality_sample.id,
                    item=criterion["id"],
                    ai_status=ai_status,
                    ai_confidence=confidence,
                    human_verdict=human_verdict,
                    reason_code=str((next((v.get("reason_code") for v in item_verdicts or []
                                           if isinstance(v, dict) and (v.get("item") or v.get("id")) == criterion["id"]), None)
                                    or reason or ""))[:80] or None,
                    created_at=time.time(),
                ))
        _log(s, o, "quality.decided", user, {"i": q["i"], "member": q["member"], "decision": q["status"], "rework": q.get("rework", 0),
             "ai_status": sc.get("status", "none"), "ai_flagged": sc.get("flagged", 0),
             "item_labels": len(_checklist(o))}); s.commit()
        m = s.get(db.User, q["member"])
        notify.send(m.phone, i18n.t("q_pass", m.lang, o=o.id) if decision == "pass" else i18n.t("q_rework", m.lang, o=o.id, n=q["rework"], why=q["reason"]))
        return _view(s, o, user)

def request_retake(user, oid, i, reason=""):
    """Ask the member for another sample; this never decides quality or changes payment."""
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production")
        qs = [dict(q) for q in o.data.get("quality", [])]
        if not 0 <= i < len(qs) or qs[i].get("status") != "pending":
            raise Err(404, "No sample waiting for a retake request with that number")
        q = qs[i]
        q["status"] = "retake"
        q["reason"] = str(reason or "Please send a clearer photo of the sample.")[:200]
        q["retake_requested_at"] = time.time()
        _set(o, quality=qs)
        sample = s.get(db.QualitySample, q.get("sample_id"))
        if sample:
            sample.status = "retake"
            sample.reason_text = q["reason"]
        _log(s, o, "quality.retake_requested", user, {"i": i, "member": q["member"]})
        member = s.get(db.User, q["member"])
        if member:
            notify.send(member.phone, i18n.t("q_retake", member.lang, o=oid))
        s.commit()
        return _view(s, o, user)

def photo(user, oid, i):
    with db.S() as s:
        o = _order(s, oid, user)
        if user["role"] != "leader": raise Err(403, "Only the group leader can see sample photos")
        q = (o.data.get("quality") or [])
        if not 0 <= i < len(q) or not q[i].get("photo"): raise Err(404, "No photo")
        return q[i]["photo"]

def reference_photo(user, oid):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user)
        image_id = o.data.get("quality_reference_image_id")
        image = s.get(db.QualityImage, image_id) if image_id else None
        if not image:
            raise Err(404, "No buyer reference photo")
        raw = QualityStorage().get(image.storage_key)
        if not raw:
            raise Err(404, "Reference photo is no longer available")
        return "data:" + image.mime + ";base64," + base64.b64encode(raw).decode()

def quality_metrics(user):
    """Small, transparent leader metrics. Percentages are suppressed below 20 samples."""
    _leader_only(user)
    with db.S() as s:
        order_ids = list(s.scalars(select(db.Order.id).where(db.Order.group_id == user["group_id"])))
        samples = list(s.scalars(select(db.QualitySample).where(db.QualitySample.order_id.in_(order_ids)))) if order_ids else []
        labels = list(s.scalars(select(db.QualityLabel).join(
            db.QualitySample, db.QualityLabel.sample_id == db.QualitySample.id
        ).where(db.QualitySample.order_id.in_(order_ids)))) if order_ids else []
        specs = list(s.scalars(select(db.QualitySpec).where(db.QualitySpec.order_id.in_(order_ids)))) if order_ids else []
    month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    first_samples = {}
    for sample in samples:
        if sample.attempt_no != 1:
            continue
        key = (sample.order_id, sample.member_id, sample.stage)
        first_samples[key] = sample
    first_decisions = [sample for sample in first_samples.values() if sample.decision in ("pass", "rework")]
    passed = sum(sample.decision == "pass" for sample in first_decisions)
    compared = [label for label in labels if label.ai_status in ("ok", "defect")]
    agreement_sample_size = len({label.sample_id for label in compared})
    matches = sum(label.ai_status == label.human_verdict for label in compared)
    retakes = sum(sample.status == "retake" for sample in samples)
    monthly_sample_ids = {label.sample_id for label in labels if label.created_at and label.created_at >= month_start}
    recent_labels = [label for label in labels if label.created_at and label.created_at >= month_start and label.human_verdict == "defect"]
    sample_by_id = {sample.id: sample for sample in samples}
    spec_by_order = {spec.order_id: spec for spec in specs}
    defect_counts = {}
    for label in recent_labels:
        sample = sample_by_id.get(label.sample_id)
        spec = spec_by_order.get(sample.order_id) if sample else None
        criterion = next((item for item in (spec.checklist or []) if item.get("id") == label.item), {}) if spec else {}
        name = criterion.get("text") or label.item
        defect_counts[name] = defect_counts.get(name, 0) + 1
    enough = len(samples) >= 20
    enough_agreement = agreement_sample_size >= 20
    enough_month = len(monthly_sample_ids) >= 20
    def metric(value, n, enough_data):
        return {"value": round(value, 1) if enough_data and value is not None else None,
                "sample_size": n, "display": f"{round(value, 1)}%" if enough_data and value is not None else "not enough data yet"}
    return {
        "first_pass_rate": metric(passed * 100 / len(first_decisions) if first_decisions else None, len(first_decisions), len(first_decisions) >= 20),
        "ai_leader_agreement": metric(matches * 100 / len(compared) if compared else None, agreement_sample_size, enough_agreement),
        "retake_rate": metric(retakes * 100 / len(samples) if samples else None, len(samples), enough),
        "top_defect_types": ([{"item": item, "count": count} for item, count in sorted(defect_counts.items(), key=lambda row: (-row[1], row[0]))[:3]]
                             if enough_month else []),
        "top_defect_sample_size": len(monthly_sample_ids),
        "sample_size": len(samples),
        "calibration": quality_learning.fit_calibration(labels),
        "threshold_proposals": [
            {"item": item, **proposal}
            for item, proposal in quality_learning.propose_thresholds(labels).items()
        ],
        "learning_metrics": quality_learning.compute_metrics(samples, labels),
        "notice": "AI suggestions can be wrong. You decide.",
    }


def quality_learning_status(user):
    """Calibrations and threshold proposals; proposals never change active behaviour."""
    _leader_only(user)
    with db.S() as s:
        order_ids = list(s.scalars(select(db.Order.id).where(db.Order.group_id == user["group_id"])))
        samples = list(s.scalars(select(db.QualitySample).where(db.QualitySample.order_id.in_(order_ids)))) if order_ids else []
        labels = list(s.scalars(select(db.QualityLabel).join(
            db.QualitySample, db.QualityLabel.sample_id == db.QualitySample.id
        ).where(db.QualitySample.order_id.in_(order_ids)))) if order_ids else []
        active = s.scalars(select(db.QualityModel).where(db.QualityModel.active == True).order_by(db.QualityModel.created_at.desc())).first()  # noqa: E712
    calibration = quality_learning.fit_calibration(labels)
    proposals = quality_learning.propose_thresholds(labels)
    for item, proposal in proposals.items():
        proposal["item"] = item
    raw_metrics = quality_learning.compute_metrics(samples, labels)
    return {
        "minimum_labels": int(os.getenv("QUALITY_MIN_LABELS", "50")),
        "label_sample_size": len(labels),
        "calibration": calibration,
        "threshold_proposals": list(proposals.values()),
        "active_thresholds": active.thresholds if active else {
            "default": float(os.getenv("QUALITY_ATTENTION_THRESHOLD", "0.6"))
        },
        "active_model_version": active.version if active else None,
        "metrics": raw_metrics,
        "notice": "AI suggestions can be wrong. You decide.",
    }


def quality_create_shadow(user, candidate_thresholds=None):
    _leader_only(user)
    status = quality_learning_status(user)
    thresholds = candidate_thresholds or status["active_thresholds"]
    with db.S() as s:
        version = f"shadow-{int(time.time())}"
        model = db.QualityModel(
            version=version,
            created_at=time.time(),
            thresholds=dict(thresholds or {}),
            calibration={"mode": "shadow"},
            metrics=quality_learning.shadow_result(status["active_thresholds"], thresholds, []),
            active=False,
        )
        s.add(model); s.commit()
        LED.append("quality.shadow_created", {"version": version, "candidate": True},
                   f"{user['role']}:{user['id']}", s=s)
        s.commit()
    return {"ok": True, "version": version, "mode": "shadow", "affects_users": False}


def quality_approve_thresholds(user, item=None):
    _leader_only(user)
    status = quality_learning_status(user)
    proposals = {p["item"]: p for p in status["threshold_proposals"] if p.get("threshold") is not None}
    selected = proposals if item is None else ({item: proposals[item]} if item in proposals else {})
    if not selected:
        raise Err(409, "There is not enough label data to approve a threshold proposal")
    thresholds = dict(status["active_thresholds"])
    thresholds.update({key: value["threshold"] for key, value in selected.items()})
    now = time.time()
    with db.S() as s:
        for model in s.scalars(select(db.QualityModel).where(db.QualityModel.active == True)):  # noqa: E712
            model.active = False
        version = f"approved-{int(now)}"
        model = db.QualityModel(
            version=version, created_at=now, thresholds=thresholds,
            calibration=status["calibration"], metrics=status["metrics"], active=True,
        )
        s.add(model)
        s.commit()
        LED.append("quality.thresholds_approved", {"version": version, "items": list(selected)},
                   f"{user['role']}:{user['id']}", s=s)
        s.commit()
    return {"ok": True, "version": version, "thresholds": thresholds, "approved_items": list(selected)}


def supplier_quality_profile(user, group_id=None):
    if user["role"] not in ("buyer", "leader", "officer"):
        raise Err(403, "Supplier quality profiles are for buyers, leaders and officers")
    with db.S() as s:
        if group_id is None:
            gid = user["group_id"]
        else:
            try:
                gid = int(group_id)
            except (TypeError, ValueError):
                raise Err(422, "Choose a valid group")
        if gid is None:
            raise Err(404, "Group not found")
        if user["role"] == "leader" and gid != user["group_id"]:
            raise Err(403, "You cannot view another group's quality profile")
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == gid)))
        delivered = [o for o in orders if o.status in ("settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed")]
        samples = list(s.scalars(select(db.QualitySample).where(
            db.QualitySample.order_id.in_([o.id for o in delivered])
        )) if delivered else [])
    return quality_learning.supplier_profile(delivered, samples)


def rework_avoided_estimate(user, oid=None):
    if oid is not None:
        with db.S() as s:
            if user["role"] == "leader":
                o = _order(s, oid, user)
            else:
                o = s.get(db.Order, oid)
                if not o:
                    raise Err(404, "Order not found")
            return quality_learning.rework_avoided(o.data)
    if user["role"] not in ("leader", "officer"):
        raise Err(403, "Rework estimates are for leaders and officers")
    with db.S() as s:
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"]))) if user["role"] == "leader" else list(s.scalars(select(db.Order)))
    return {
        "orders": [
            {"order_id": o.id, **quality_learning.rework_avoided(o.data)}
            for o in orders
        ]
    }


def member_quality(user):
    if user["role"] != "seller":
        raise Err(403, "Only a member can view her own quality trend")
    with db.S() as s:
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"])))
    return quality_learning.member_quality_view(user["id"], orders)


def quality_certificate(user, oid):
    if user["role"] not in ("leader", "buyer"):
        raise Err(403, "Quality certificates are for the order's leader or buyer")
    with db.S() as s:
        o = s.get(db.Order, oid)
        if not o:
            raise Err(404, "Order not found")
        if user["role"] == "leader" and o.group_id != user["group_id"]:
            raise Err(403, "You cannot view another group's order")
        if user["role"] == "buyer" and o.buyer_id != user["id"]:
            raise Err(403, "You cannot view another buyer's order")
        if o.status not in ("settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed"):
            raise Err(409, "Generate a certificate after dispatch")
        samples = list(s.scalars(select(db.QualitySample).where(db.QualitySample.order_id == oid)))
    data = quality_learning.certificate_data(o, samples)
    return data


def quality_certificate_pdf(user, oid):
    data = quality_certificate(user, oid)
    return quality_learning.certificate_pdf(data)


def quality_certificate_page(oid, base_url=""):
    with db.S() as s:
        o = s.get(db.Order, oid)
        if not o:
            raise Err(404, "Order not found")
        if o.status not in ("settled", "ready_for_delivery", "dispatched", "partially_delivered", "closed"):
            raise Err(409, "Generate a certificate after dispatch")
    data = quality_learning.certificate_data(o)
    url = str(base_url).rstrip("/") + f"/api/quality/certificates/{oid}"
    return quality_learning.certificate_page(data, url)

def _risk_calc(s, o, dl):
    a = (o.data.get("plan") or {}).get("assignments", [])
    cap = {m.id: (m.capacity or 1) for m in s.scalars(select(db.User).where(db.User.group_id == o.group_id))}
    per, nst = {}, {}
    for x in a: nst[x["member"]] = nst.get(x["member"], 0) + 1
    for x in a: per[x["stage"]] = per.get(x["stage"], 0) + max(cap.get(x["member"], 1) // nst[x["member"]], 1)   # a woman on two stages splits her day between them
    pg = _progress(o); slow = min(per, key=per.get)
    return {**E.rescue(pg["finished"], o.data["order"]["qty"], per[slow], dl), "done": pg["finished"], "needed": o.data["order"]["qty"], "per_day": per[slow],
            "days_left": dl, "slowest_stage": slow, "basis": "declared daily capacity of the slowest stage; a person on two stages splits her day; an estimate, not a prediction"}
def risk(user, oid, days_left=None):
    """Deadline check with transparent rules: pieces finished + (slowest stage's declared capacity x days left) vs pieces needed.
    Days left comes from the real delivery date set when work started. A typed value is only an override for what-if checks."""
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "in_production", "planned")
        if not (o.data.get("plan") or {}).get("assignments"): raise Err(409, "Build the plan first")
        try:
            if days_left not in (None, ""): dl, src = int(days_left), "typed by leader"; assert 0 <= dl <= 60
            elif o.data.get("due_at") is not None: dl, src = max(_days_left(o), 0), "from the delivery date"
            else: dl, src = int(o.data["order"]["deadline_days"]), "from the ordered deadline (work not started yet)"
        except Exception: raise Err(422, "Days left must be a number from 0 to 60")
        r = {**_risk_calc(s, o, dl), "days_left_source": src}
        _set(o, risk=r); _log(s, o, "risk.checked", user, {"shortfall": r["shortfall"], "days_left": dl, "source": src}); s.commit()
        return r

# ---- reminder engine: one entry point for a scheduler (like MaaSakhi's /cron/reminders) ----
TASK_LEAD_DAYS = int(os.getenv("TASK_REMIND_DAYS", "1"))          # remind members when this many days (or fewer) remain
SAMPLE_NUDGE_MIN = int(os.getenv("SAMPLE_NUDGE_MINUTES", "60"))    # nudge the leader before the officer escalation fires
PAYOUT_NUDGE_H = int(os.getenv("PAYOUT_NUDGE_HOURS", "24"))
COOLDOWN_H = int(os.getenv("REMINDER_COOLDOWN_HOURS", "24"))       # the same reminder is not repeated inside this window
BUYER_DELIVERY_REMINDER_H = int(os.getenv("BUYER_DELIVERY_REMINDER_HOURS", "24"))
def _once(o, key, now):
    rem = dict(o.data.get("reminders", {}))
    if now - rem.get(key, 0) < COOLDOWN_H * 3600: return False
    rem[key] = now; _set(o, reminders=rem); return True

def _buyer_delivery_reminder_key(order, now):
    if order.status == "ready_for_delivery":
        return "ready_for_delivery"
    if order.status == "dispatched":
        shipments = (order.data.get("delivery") or {}).get("shipments", [])
        if shipments and now - float(shipments[-1].get("ts") or now) >= 6 * 3600:
            return f"dispatched:{shipments[-1].get('i', len(shipments) - 1)}"
    if order.status == "partially_delivered":
        shipments = (order.data.get("delivery") or {}).get("shipments", [])
        signed = shipments[-1].get("signoff") if shipments else None
        if signed and now - float(signed.get("ts") or now) >= 6 * 3600:
            return f"partial:{shipments[-1].get('i', len(shipments) - 1)}"
    due = order.data.get("due_at")
    if order.status in ("in_production", "settled") and due is not None:
        if float(due) - now <= BUYER_DELIVERY_REMINDER_H * 3600:
            return "delivery_due"
    return None

def _claim_buyer_reminder(s, buyer_id, order_id, key, now):
    try:
        with s.begin_nested():
            s.add(db.BuyerReminder(
                buyer_id=buyer_id, order_id=order_id, reminder_key=key,
                attempted_at=now, sent=False,
            ))
            s.flush()
    except IntegrityError:
        return None
    return s.scalars(select(db.BuyerReminder).where(
        db.BuyerReminder.order_id == order_id,
        db.BuyerReminder.reminder_key == key,
    )).first()

def run_reminders(now=None):
    """Send every due reminder once per cooldown. Returns counts per type. Idempotent: safe to call every few minutes."""
    now = time.time() if now is None else now
    c = {"task_due": 0, "deadline_risk": 0, "sample_review": 0,
         "payout_approval": 0, "buyer_delivery": 0}
    buyer_jobs = []
    with db.S() as s:
        for o in s.scalars(select(db.Order).where(db.Order.status.in_(("in_production", "payout_pending")))):
            dl = _days_left(o, now)
            if o.status == "in_production":
                if dl is not None and dl <= TASK_LEAD_DAYS:
                    for r in _progress(o)["rows"]:
                        if r["done"] < r["units"] and _once(o, f"task:{r['member']}:{r['stage']}", now):
                            m = s.get(db.User, r["member"]); left = r["units"] - r["done"]
                            notify.send(m.phone, i18n.t("task_due" if dl > 0 else "task_due_now", m.lang, o=o.id, stage=i18n.stage(r["stage"], m.lang), left=left, d=dl)); c["task_due"] += 1
                if dl is not None and (o.data.get("plan") or {}).get("assignments"):
                    r = _risk_calc(s, o, max(dl, 0))
                    if r["shortfall"] > 0 and _once(o, "risk", now):
                        _set(o, risk={**r, "days_left_source": "from the delivery date"})
                        LED.append("risk.alert", {"shortfall": r["shortfall"], "days_left": r["days_left"]}, "system:reminders", o.id, s=s)
                        for leader in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True)):  # noqa: E712
                            _queue_action(s, leader, "leader_risk", o.id, "leader_risk_action", {
                                "order": o.id, "shortfall": r["shortfall"], "days": r["days_left"],
                            }, "action_title_risk", {"shortfall": r["shortfall"], "days": r["days_left"]}, remind=True)
                        c["deadline_risk"] += 1
                old = [i for i, q in enumerate(o.data.get("quality", [])) if q["status"] == "pending" and now - q.get("ts", 0) >= SAMPLE_NUDGE_MIN * 60 and _once(o, f"sample:{i}", now)]
                if old:
                    for leader in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True)):  # noqa: E712
                        _queue_action(s, leader, "leader_sample", o.id, "leader_sample_action", {
                            "order": o.id, "count": len(old),
                        }, "action_title_sample", {"count": len(old)}, remind=True)
                    c["sample_review"] += len(old)
            else:
                if now - (o.data.get("payout_at") or o.created or 0) < PAYOUT_NUDGE_H * 3600: continue
                ap = o.data.get("approvals") or {"leader": False, "members": []}
                if not ap["leader"] and _once(o, "payout:leader", now):
                    units = sum(int(line["accepted"]) + int(line.get("pending", 0)) for line in _lines(o))
                    for leader in s.scalars(select(db.User).where(db.User.group_id == o.group_id, db.User.role == "leader", db.User.active == True)):  # noqa: E712
                        _queue_action(s, leader, "leader_payout", o.id, "leader_payout_action", {
                            "order": o.id, "amount": o.data["payout"]["total"], "units": units,
                        }, "action_title_leader_payout", remind=True)
                    c["payout_approval"] += 1
                for mid in sorted({l["member"] for l in _lines(o)} - set(ap["members"])):
                    if _once(o, f"payout:{mid}", now):
                        m = s.get(db.User, mid)
                        lines = [line for line in _lines(o) if line["member"] == mid]
                        notify.send(m.phone, i18n.t("payout_action", m.lang or "en",
                            order=o.id, amount=str(sum((D(line["total_expected"]) for line in lines), D("0"))),
                            units=sum(int(line["accepted"]) + int(line.get("pending", 0)) for line in lines),
                            pending=sum(int(line.get("pending", 0)) for line in lines)))
                        c["payout_approval"] += 1
        buyer_orders_to_check = s.scalars(select(db.Order).where(
            db.Order.status.in_((
                "in_production", "settled", "ready_for_delivery",
                "dispatched", "partially_delivered",
            ))
        ))
        for order in buyer_orders_to_check:
            buyer = s.get(db.User, order.buyer_id)
            if not buyer or buyer.role != "buyer" or not buyer.active:
                continue
            if not buyer.buyer_reminders_enabled:
                continue
            key = _buyer_delivery_reminder_key(order, now)
            if not key:
                continue
            reminder = _claim_buyer_reminder(s, buyer.id, order.id, key, now)
            if reminder:
                buyer_jobs.append({
                    "reminder_id": reminder.id, "phone": buyer.phone,
                    "language": buyer.preferred_language or buyer.lang or "en",
                    "order": order.id, "product": (order.data.get("order") or {}).get("product", "Order"),
                    "ordered": int((order.data.get("order") or {}).get("qty") or 0),
                    "delivered": int((order.data.get("delivery") or {}).get("delivered") or 0),
                    "status": order.status,
                })
        s.commit()
    for job in buyer_jobs:
        language = "hi" if job["language"] == "hing" else job["language"]
        sid = os.getenv(f"TWILIO_BUYER_REMINDER_CONTENT_SID_{language.upper()}", "").strip()
        labels = i18n.LANGUAGE_CONFIG.get("buyer_status_labels", {})
        status = labels.get(language, labels.get("en", {})).get(
            job["status"], labels.get("en", {}).get(job["status"], job["status"])
        )
        try:
            preview = i18n.t(
                "buyer_delivery_reminder_preview", language,
                order=job["order"], product=job["product"], status=status,
                delivered=job["delivered"], ordered=job["ordered"],
            )
            if not pay_explainer.preserves_number_sequences(
                    f"{job['order']} {job['delivered']} {job['ordered']}", preview):
                raise ValueError("Localized reminder did not preserve its numbers")
            sent = bool(sid) and notify.send_template(job["phone"], sid, {
                "1": str(job["order"]), "2": str(job["product"]),
                "3": status, "4": str(job["delivered"]),
                "5": str(job["ordered"]),
            })
        except (KeyError, TypeError, ValueError):
            sent = False
            log.warning("Buyer delivery reminder could not be rendered")
        if not sid:
            log.warning("Buyer delivery reminder template SID is not configured")
        if not sent:
            log.warning("Buyer delivery reminder delivery failed")
        else:
            c["buyer_delivery"] += 1
        with db.S() as s:
            reminder = s.get(db.BuyerReminder, job["reminder_id"])
            if reminder:
                reminder.sent = sent
                s.commit()
    return {**c, "escalated": escalate_overdue()}

# ---- escalation (like MaaSakhi's unattended-alert escalation): leader does not act -> mission officer is told, with no names or pay ----
ESC_MIN = int(os.getenv("ESCALATION_MINUTES", "120"))
def escalate_overdue(minutes=None):
    """Anything waiting for the leader longer than ESCALATION_MINUTES is flagged to the mission officer(s)."""
    mins = ESC_MIN if minutes is None else int(minutes); label = mins; now, out = time.time(), []
    with db.S() as s:
        officers = list(s.scalars(select(db.User).where(db.User.role == "officer", db.User.active == True)))  # noqa: E712
        for g in s.scalars(select(db.Group)):
            nd = nq = 0
            for o in s.scalars(select(db.Order).where(db.Order.group_id == g.id)):
                ds, qs, ch = [dict(x) for x in o.data.get("disputes", [])], [dict(x) for x in o.data.get("quality", [])], False
                for x in ds:
                    if x["open"] and not x.get("escalated") and now - x.get("ts", o.created or 0) >= mins * 60: x["escalated"] = True; nd += 1; ch = True
                for x in qs:
                    if x["status"] == "pending" and not x.get("escalated") and now - x.get("ts", 0) >= mins * 60: x["escalated"] = True; nq += 1; ch = True
                if ch: _set(o, disputes=ds, quality=qs)
            if nd or nq:
                LED.append("escalation.raised", {"group": g.name, "disputes": nd, "sample_reviews": nq, "after_minutes": label}, "system:escalation", s=s)
                for u in officers: notify.send(u.phone, f"{g.name}: {nd} pay dispute(s) and {nq} sample review(s) have waited over {label} min for the group leader. Please call her. No member names or pay are shared in this message.")
                _tell(s, g.id, "leader", f"{nd + nq} item(s) waiting over {label} min were flagged to the mission officer. Please attend to them.")
                out.append({"group": g.name, "disputes": nd, "sample_reviews": nq})
        s.commit()
    return out

# ---- language, WhatsApp self-registration, owner role switch ----
def set_lang(user, lang):
    with db.S() as s:
        u = s.get(db.User, user["id"]); u.lang = lang; u.preferred_language = lang
        LED.append("user.language_changed", {"lang": lang}, f"{user['role']}:{user['id']}", s=s)
        s.commit()

def _buyer_payment_rows(s, oid):
    rows = list(s.scalars(select(db.BuyerPayment).where(db.BuyerPayment.order_id == oid).order_by(db.BuyerPayment.id)))
    return [{"status": x.status, "amount": x.amount, "paid_at": x.paid_at, "note": x.note} for x in rows]

def leader_buyer_contact(user, buyer_id):
    _leader_only(user)
    with db.S() as s:
        buyer = s.get(db.User, int(buyer_id))
        order = s.scalars(select(db.Order).where(
            db.Order.group_id == user["group_id"], db.Order.buyer_id == int(buyer_id)
        ).limit(1)).first()
        if not buyer or not order: raise Err(404, "Buyer not found in your group")
        s.add(db.AccessLog(actor_id=user["id"], action="buyer_contact_viewed",
                           target_id=buyer.id, created=time.time()))
        LED.append("buyer.contact_viewed", {"buyer_id": buyer.id}, f"leader:{user['id']}", order.id, s=s)
        s.commit()
        return {"name": buyer.name, "phone": buyer.phone}

def leader_buyers(user):
    _leader_only(user)
    with db.S() as s:
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"]).order_by(db.Order.id.desc())))
        by_buyer = {}
        for order in orders:
            buyer = s.get(db.User, order.buyer_id)
            if not buyer: continue
            row = by_buyer.setdefault(buyer.id, {"id": buyer.id, "name": buyer.name,
                "orders": 0, "closed": 0, "on_time": 0, "on_time_known": 0,
                "balance_due": 0.0, "ratings": []})
            row["orders"] += 1
            row["closed"] += int(order.status == "closed")
            if order.status == "closed":
                due_at = order.data.get("due_at")
                shipments = (order.data.get("delivery") or {}).get("shipments", [])
                signed_at = [shipment.get("signoff", {}).get("ts") for shipment in shipments
                             if shipment.get("signoff", {}).get("ts") is not None]
                if due_at is not None and signed_at:
                    row["on_time_known"] += 1
                    row["on_time"] += int(max(signed_at) <= due_at)
            payments = _buyer_payment_rows(s, order.id)
            if payments:
                latest = payments[-1]
                billed = float(order.data.get("quote") or order.data["order"].get("offered_price") or 0) * int(order.data["order"]["qty"])
                if latest["status"] == "unpaid": row["balance_due"] += float(latest["amount"] or billed)
                elif latest["status"] == "advance": row["balance_due"] += max(0, billed - float(latest["amount"] or 0))
            rating = s.scalars(select(db.BuyerRating).where(db.BuyerRating.order_id == order.id)).first()
            if rating: row["ratings"].append(rating.stars)
        return [{"id": row["id"], "name": row["name"], "orders": row["orders"],
                 "closed": row["closed"], "balance_due": round(row["balance_due"], 2),
                 "on_time_pct": round(row["on_time"] * 100 / row["on_time_known"]) if row["on_time_known"] else None,
                 "average_rating": round(sum(row["ratings"]) / len(row["ratings"]), 1) if row["ratings"] else None}
                for row in by_buyer.values()]

def leader_add_order_note(user, oid, note):
    _leader_only(user); note = str(note or "").strip()
    if not note: raise Err(422, "Write a note before saving")
    if len(note) > 500: raise Err(422, "Notes must be 500 characters or fewer")
    with db.S() as s:
        order = _order(s, oid, user)
        row = db.OrderNote(order_id=oid, leader_id=user["id"], note=note, created=time.time())
        s.add(row); s.flush()
        LED.append("order.note_added", {"note_id": row.id}, f"leader:{user['id']}", oid, s=s)
        s.commit()
        return {"id": row.id, "note": row.note, "created": row.created}

def leader_get_order_notes(user, oid):
    _leader_only(user)
    with db.S() as s:
        _order(s, oid, user)
        return [{"id": row.id, "note": row.note, "created": row.created}
                for row in s.scalars(select(db.OrderNote).where(db.OrderNote.order_id == oid)
                                     .order_by(db.OrderNote.created.desc()))]

def leader_record_buyer_payment(user, oid, status, amount, note=""):
    _leader_only(user)
    if status not in ("unpaid", "advance", "paid"): raise Err(422, "Status must be unpaid, advance or paid")
    try: amount = float(amount)
    except (TypeError, ValueError): raise Err(422, "Enter a valid payment amount")
    if not math.isfinite(amount) or amount < 0: raise Err(422, "Payment amount cannot be negative")
    note = str(note or "").strip()[:250]
    with db.S() as s:
        order = _order(s, oid, user)
        if order.status not in POST_PAY: raise Err(409, "Record buyer payment after the group has proposed a payout")
        row = db.BuyerPayment(order_id=oid, status=status, amount=amount,
                              paid_at=time.time() if status in ("advance", "paid") else None,
                              note=note, actor_id=user["id"])
        s.add(row); s.flush()
        LED.append("buyer.payment_recorded", {"payment_id": row.id, "status": status, "amount": amount},
                   f"leader:{user['id']}", oid, s=s)
        s.commit()
        buyer = s.get(db.User, order.buyer_id)
        if buyer:
            notify.send(buyer.phone, _payment_message(status, amount, oid, buyer.lang or "en"))
        return {"status": status, "amount": amount, "paid_at": row.paid_at, "note": note}

def _payment_message(status, amount, oid, lang):
    if lang == "hi":
        labels = {"unpaid": f"ऑर्डर #{oid}: भुगतान बाकी दर्ज किया गया (₹{amount:g})।", "advance": f"ऑर्डर #{oid}: ₹{amount:g} अग्रिम भुगतान दर्ज हुआ।", "paid": f"ऑर्डर #{oid}: ₹{amount:g} भुगतान दर्ज हुआ।"}
    elif lang == "hing":
        labels = {"unpaid": f"Order #{oid}: ₹{amount:g} payment baaki record hua.", "advance": f"Order #{oid}: ₹{amount:g} advance payment record hua.", "paid": f"Order #{oid}: ₹{amount:g} payment record hua."}
    else:
        labels = {"unpaid": f"Order #{oid}: unpaid balance of Rs {amount:g} recorded.", "advance": f"Order #{oid}: Rs {amount:g} advance recorded.", "paid": f"Order #{oid}: Rs {amount:g} payment recorded."}
    return labels[status]

def leader_alerts(user):
    _leader_only(user)
    overview = leader_overview(user)
    alerts = [{"kind": item["kind"], "order_id": item.get("order_id"), "label": item["label"],
               "action": item["action"], "age_minutes": None}
              for item in overview["decision_queue"]]
    with db.S() as s:
        issues = list(s.scalars(select(db.LedgerEvent).where(
            db.LedgerEvent.type == "member.issue").order_by(db.LedgerEvent.i.desc()).limit(100)))
        for event in issues:
            order = s.get(db.Order, event.order_id) if event.order_id else None
            if order and order.group_id == user["group_id"]:
                alerts.append({"kind": "member_issue", "order_id": order.id, "label": "Member reported an issue",
                               "action": "orders", "age_minutes": max(0, int((time.time() - (event.ts or time.time())) / 60))})
        leaves = list(s.scalars(select(db.LeaveRequest).where(
            db.LeaveRequest.group_id == user["group_id"], db.LeaveRequest.status == "pending")))
        alerts.extend({"kind": "leave", "order_id": None, "label": "Member leave request needs review",
                       "action": "team", "age_minutes": max(0, int((time.time() - item.created) / 60))}
                      for item in leaves)
    return alerts

def leader_broadcast(user, message, member_id=None):
    _leader_only(user); message = str(message or "").strip()
    if not message or len(message) > 500: raise Err(422, "Message must be 1 to 500 characters")
    if member_id is not None:
        try:
            member_id = int(member_id)
            if member_id < 1: raise ValueError()
        except (TypeError, ValueError): raise Err(422, "Choose a valid member")
    with db.S() as s:
        query = select(db.User).where(db.User.group_id == user["group_id"], db.User.role == "seller", db.User.active == True)  # noqa: E712
        if member_id is not None: query = query.where(db.User.id == int(member_id))
        recipients = list(s.scalars(query))
        if member_id is not None and not recipients: raise Err(404, "Active member not found in your group")
        now = time.time()
        for member in recipients:
            notice = db.Notice(group_id=user["group_id"], user_id=member.id, sender_id=user["id"],
                               message=message, created=now)
            s.add(notice); s.flush()
            LED.append("notice.created", {"notice_id": notice.id, "user_id": member.id},
                       f"leader:{user['id']}", s=s)
            notify.send(member.phone, _leader_notice_message(message, member.lang or "en"))
        s.commit()
        return {"sent": len(recipients)}

def leader_notices(user):
    _leader_only(user)
    with db.S() as s:
        rows = list(s.scalars(select(db.Notice).where(db.Notice.group_id == user["group_id"])
                              .order_by(db.Notice.created.desc()).limit(100)))
        return [{"id": row.id, "member_id": row.user_id,
                 "member": (s.get(db.User, row.user_id).name if s.get(db.User, row.user_id) else "Member"),
                 "message": row.message, "created": row.created, "seen": row.seen_at is not None}
                for row in rows]

def _leader_notice_message(message, lang):
    intro = {"hi": "आपकी समूह लीडर का संदेश: ", "hing": "Aapki group leader ka message: "}.get(lang, "Message from your group leader: ")
    return intro + message

def member_notices(user):
    if user["role"] != "seller": raise Err(403, "Only members can view these notices")
    with db.S() as s:
        notices = list(s.scalars(select(db.Notice).where(
            db.Notice.group_id == user["group_id"], db.Notice.user_id == user["id"]
        ).order_by(db.Notice.created.desc()).limit(100)))
        leave = list(s.scalars(select(db.LeaveRequest).where(
            db.LeaveRequest.user_id == user["id"]).order_by(db.LeaveRequest.created.desc()).limit(20)))
        orders = list(s.scalars(select(db.Order).where(db.Order.group_id == user["group_id"])))
        order_ids = [order.id for order in orders]
        rows = list(s.scalars(select(db.LedgerEvent).where(db.LedgerEvent.order_id.in_(order_ids))
                              .order_by(db.LedgerEvent.i.desc()).limit(100))) if order_ids else []
        by_order = {order.id: order for order in orders}
        import events as event_projection
        system = []
        for event in rows:
            item = event_projection.project(event, user, by_order.get(event.order_id))
            if item:
                system.append(item)
            if len(system) >= 20: break
        return {"messages": [{"id": n.id, "message": n.message, "created": n.created,
                              "seen": n.seen_at is not None} for n in notices],
                "system": system,
                "leave_requests": [{"id": x.id, "days": x.days, "reason": x.reason,
                                    "status": x.status, "resolution": x.resolution,
                                    "created": x.created} for x in leave]}

def member_ack_notice(user, notice_id):
    if user["role"] != "seller": raise Err(403, "Only members can acknowledge notices")
    with db.S() as s:
        row = s.get(db.Notice, int(notice_id))
        if not row or row.group_id != user["group_id"] or row.user_id != user["id"]:
            raise Err(404, "Notice not found")
        if row.seen_at is None:
            row.seen_at = time.time()
            LED.append("notice.seen", {"notice_id": row.id, "user_id": user["id"]},
                       f"seller:{user['id']}", s=s)
            s.commit()
        return {"ok": True, "seen": True}

def member_request_leave(user, days, reason=""):
    if user["role"] != "seller": raise Err(403, "Only members can request leave")
    from datetime import date
    if not isinstance(days, list) or not 1 <= len(days) <= 7: raise Err(422, "Choose one to seven days")
    try:
        parsed = sorted({date.fromisoformat(str(item)) for item in days})
    except (TypeError, ValueError): raise Err(422, "Choose valid calendar dates")
    if any((item - date.today()).days < 0 or (item - date.today()).days > 14 for item in parsed):
        raise Err(422, "Choose dates from today through the next 14 days")
    with db.S() as s:
        row = db.LeaveRequest(group_id=user["group_id"], user_id=user["id"], days=[x.isoformat() for x in parsed],
                              reason=str(reason or "").strip()[:250], status="pending",
                              created=time.time(), updated=time.time())
        s.add(row); s.flush()
        LED.append("leave.requested", {"leave_id": row.id, "user_id": user["id"]},
                   f"seller:{user['id']}", s=s)
        s.commit()
        _tell(s, user["group_id"], "leader",
              f"{user['name']} requested leave for {', '.join(row.days)}. Review in the dashboard or reply LEAVES.")
        return {"id": row.id, "status": row.status, "days": row.days}

def leader_leave_requests(user):
    _leader_only(user)
    with db.S() as s:
        rows = list(s.scalars(select(db.LeaveRequest).where(db.LeaveRequest.group_id == user["group_id"])
                              .order_by(db.LeaveRequest.created.desc()).limit(100)))
        return [{"id": row.id, "member_id": row.user_id,
                 "member": (s.get(db.User, row.user_id).name if s.get(db.User, row.user_id) else "Member"),
                 "days": row.days, "reason": row.reason, "status": row.status,
                 "resolution": row.resolution, "created": row.created} for row in rows]

def leader_resolve_leave(user, request_id, status, note=""):
    _leader_only(user)
    if status not in ("noted", "approved", "declined"): raise Err(422, "Choose noted, approved or declined")
    with db.S() as s:
        row = s.get(db.LeaveRequest, int(request_id))
        if not row or row.group_id != user["group_id"]: raise Err(404, "Leave request not found")
        if row.status != "pending": raise Err(409, "This leave request was already reviewed")
        row.status, row.resolution, row.updated = status, str(note or "").strip()[:250], time.time()
        LED.append("leave.resolved", {"leave_id": row.id, "user_id": row.user_id, "status": status},
                   f"leader:{user['id']}", s=s)
        s.commit()
        member = s.get(db.User, row.user_id)
        if member:
            notify.send(member.phone, _leave_resolution_message(status, row.days, member.lang or "en", row.resolution))
        return {"id": row.id, "status": row.status, "resolution": row.resolution}

def _leave_resolution_message(status, days, lang, note):
    dates = ", ".join(days)
    if lang == "hi":
        text = {"noted": f"आपकी छुट्टी की सूचना दर्ज हुई: {dates}.", "approved": f"आपकी छुट्टी मंज़ूर हुई: {dates}.", "declined": f"आपकी छुट्टी मंज़ूर नहीं हुई: {dates}."}[status]
        return text + (f" लीडर का संदेश: {note}" if note else "")
    if lang == "hing":
        text = {"noted": f"Leave note kar li: {dates}.", "approved": f"Leave approve hui: {dates}.", "declined": f"Leave approve nahi hui: {dates}."}[status]
        return text + (f" Leader ka note: {note}" if note else "")
    text = {"noted": f"Your leave was noted: {dates}.", "approved": f"Your leave was approved: {dates}.", "declined": f"Your leave was declined: {dates}."}[status]
    return text + (f" Leader's note: {note}" if note else "")

def issue_magic_link(phone):
    from auth import norm
    ttl = max(1, int(os.getenv("MAGIC_LINK_TTL_MIN", "10"))) * 60
    base = os.getenv("PUBLIC_URL", "").rstrip("/")
    if not base:
        if os.getenv("ENV", "prod") == "dev": base = "http://localhost:8000"
        else: raise Err(503, "Secure sign-in links are not configured")
    if os.getenv("ENV", "prod") != "dev" and not base.startswith("https://"):
        raise Err(503, "Secure sign-in links require an HTTPS public URL")
    with db.S() as s:
        user = s.scalars(select(db.User).where(db.User.phone == norm(phone), db.User.active == True)).first()  # noqa: E712
        if not user: return {"ok": True}
        recent = s.scalars(select(db.MagicLink).where(db.MagicLink.phone == user.phone)
                           .order_by(db.MagicLink.created.desc())).first()
        if recent and time.time() - recent.created < 60: raise Err(429, "Please wait before requesting another sign-in link")
        token = os.urandom(32).hex()
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        row = db.MagicLink(phone=user.phone, token_hash=token_hash, expires=time.time() + ttl, created=time.time())
        s.add(row); s.flush()
        LED.append("login.magic_link_issued", {"user_id": user.id}, f"{user.role}:{user.id}", s=s)
        s.commit()
        landing = {"leader": "overview", "seller": "home", "buyer": "home", "officer": "overview"}.get(user.role, "home")
        return {"ok": True, "url": f"{base}/app/go?t={token}#{landing}", "expires_in": ttl}

def consume_magic_link(token):
    from sqlalchemy import update
    token = str(token or "")
    if len(token) != 64: raise Err(401, "Invalid or expired sign-in link")
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db.S() as s:
        row = s.scalars(select(db.MagicLink).where(db.MagicLink.token_hash == token_hash)).first()
        if not row or row.used_at is not None or row.expires <= time.time():
            raise Err(401, "Invalid or expired sign-in link")
        user = s.scalars(select(db.User).where(db.User.phone == row.phone, db.User.active == True)).first()  # noqa: E712
        if not user: raise Err(401, "Invalid or expired sign-in link")
        now = time.time()
        consumed = s.execute(update(db.MagicLink).where(
            db.MagicLink.id == row.id, db.MagicLink.used_at.is_(None),
            db.MagicLink.expires > now).values(used_at=now))
        if consumed.rowcount != 1: raise Err(401, "Invalid or expired sign-in link")
        LED.append("login.magic_link_used", {"user_id": user.id}, f"{user.role}:{user.id}", s=s)
        s.commit()
        return {"id": user.id, "name": user.name, "role": user.role}

def leader_price_calculate(user, product, qty, offered):
    _leader_only(user)
    try:
        qty, offered = int(qty), float(offered)
        if qty < 1 or not math.isfinite(offered) or offered <= 0: raise ValueError()
    except (TypeError, ValueError): raise Err(422, "Enter a positive quantity and offer price")
    product_key = _product_key(product)
    if not product_key: raise Err(422, "Choose a product from the current rate cards")
    with db.S() as s:
        card = ratecards.active(s, user["group_id"], product_key)
        price = E.price_check(qty, **card["cost"], offered=offered)
        return {"product": card["product"], "version": card["version"], "price": price}

def leader_pricing_guardrails(user):
    _leader_only(user)
    with db.S() as s:
        orders = list(s.scalars(select(db.Order).where(
            db.Order.group_id == user["group_id"],
            db.Order.status.in_(("submitted", "quoted")),
        ).order_by(db.Order.id.desc())))
        flagged = []
        for order in orders:
            order_data = order.data or {}
            details = order_data.get("order") or {}
            card = order_data.get("rate_card") or ratecards.default_card(
                order_data.get("product_key") or defaults.DEFAULT_PRODUCT
            )
            quantity = int(details.get("qty") or 0)
            if quantity < 1:
                continue
            offered = E.price_check(
                quantity, **card["cost"], offered=details.get("offered_price")
            )
            quote = order_data.get("quote")
            quoted = E.price_check(quantity, **card["cost"], offered=quote) if quote else None
            if not offered["below_floor"] and not (quoted and quoted["below_floor"]):
                continue
            flagged.append({
                "order_id": order.id, "status": order.status,
                "product": card["product"], "quantity": quantity,
                "buyer_offer": offered, "quote": str(quote) if quote else None,
                "quote_analysis": quoted,
                "buyer_offer_below_floor": offered["below_floor"],
                "quote_below_floor": bool(quoted and quoted["below_floor"]),
                "override_reason": (order_data.get("guardrail_override") or {}).get("reason"),
            })
        return flagged

def member_raise_concern(user, message):
    if user["role"] != "seller": raise Err(403, "Only members can raise a concern")
    message = str(message or "").strip()
    if not message or len(message) > 500: raise Err(422, "Write a concern of 1 to 500 characters")
    with db.S() as s:
        officers = list(s.scalars(select(db.User).where(db.User.role == "officer", db.User.active == True)))  # noqa: E712
        concern = db.MemberConcern(group_id=user["group_id"], user_id=user["id"],
                                   message=message, created=time.time())
        s.add(concern); s.flush()
        LED.append("concern.raised", {"concern_id": concern.id, "group_id": user["group_id"]},
                   f"seller:{user['id']}", s=s)
        s.commit()
        for officer in officers:
            notify.send(officer.phone, f"Private member concern from {user['name']} in group {user['group_id']}: {message}. This is not shared with the group leader.")
        return {"ok": True}

def officer_member_concerns(user):
    if user["role"] != "officer": raise Err(403, "Only mission officers can view member concerns")
    with db.S() as s:
        rows = s.execute(select(db.MemberConcern, db.User, db.Group)
                         .join(db.User, db.User.id == db.MemberConcern.user_id)
                         .join(db.Group, db.Group.id == db.MemberConcern.group_id)
                         .order_by(db.MemberConcern.created.desc()).limit(100)).all()
        return [{"id": concern.id, "member": member.name, "group": group.name,
                 "message": concern.message, "created": concern.created,
                 "status": getattr(concern, "status", "open") or "open",
                 "resolution_note": getattr(concern, "resolution_note", None),
                 "resolved_at": getattr(concern, "resolved_at", None)}
                for concern, member, group in rows]

def officer_resolve_concern(user, concern_id, status="resolved", note=""):
    if user["role"] != "officer":
        raise Err(403, "Only mission officers can resolve member concerns")
    if status not in ("resolved", "open"):
        raise Err(422, "Concern status must be open or resolved")
    with db.S() as s:
        concern = s.get(db.MemberConcern, int(concern_id))
        if not concern:
            raise Err(404, "Concern not found")
        concern.status = status
        concern.resolution_note = str(note or "").strip()[:500] or None
        concern.resolved_at = time.time() if status == "resolved" else None
        LED.append("officer.concern_resolved" if status == "resolved" else "officer.concern_reopened",
                   {"concern_id": concern.id, "status": status},
                   f"officer:{user['id']}", s=s)
        s.commit()
        return {"ok": True, "id": concern.id, "status": concern.status}

def officer_dashboard(user):
    if user["role"] != "officer":
        raise Err(403, "Only mission officers can view this dashboard")
    summary = officer_summary()
    visible = [row for row in summary if isinstance(row.get("orders"), int)]
    concerns = officer_member_concerns(user)
    with db.S() as s:
        total_members = s.scalar(select(func.count(db.User.id)).where(
            db.User.role == "seller", db.User.active == True
        )) or 0
        active_members = s.scalar(select(func.count(db.User.id)).where(
            db.User.role == "seller", db.User.active == True,
            db.User.last_active_at.is_not(None)
        )) or 0
        payment_rows = list(s.scalars(select(db.BuyerPayment)).all())
        demo_payment_total = round(sum(float(p.amount or 0) for p in payment_rows), 2)
        recent = list(s.scalars(select(db.LedgerEvent).order_by(
            db.LedgerEvent.i.desc()
        ).limit(16)).all())

    def sum_field(field):
        return sum(int(row.get(field) or 0) for row in visible)

    open_concerns = sum(1 for c in concerns if c["status"] == "open")
    rework_samples = sum(int(row.get("quality_decision_sample_size") or 0) for row in visible)
    rework_weight = sum(
        float(row.get("quality_rework_rate") or 0) * int(row.get("quality_decision_sample_size") or 0)
        for row in visible
    )
    rework_rate = round(rework_weight / rework_samples, 1) if rework_samples else None
    alerts = []
    for row in visible:
        if int(row.get("blocked") or 0):
            alerts.append({"level": "danger", "title": "Delivery blockage",
                           "detail": f"{row['blocked']} blocked order(s)", "group": row["group"]})
        if int(row.get("open_disputes") or 0):
            alerts.append({"level": "warning", "title": "Open payout dispute",
                           "detail": f"{row['open_disputes']} open dispute(s)", "group": row["group"]})
        if int(row.get("underpriced_offers") or 0):
            alerts.append({"level": "info", "title": "Underpriced offer",
                           "detail": f"{row['underpriced_offers']} offer(s) need review", "group": row["group"]})

    status_counts = {
        "orders": sum_field("orders"),
        "settled": sum_field("settled"),
        "in_progress": sum_field("in_progress"),
        "in_delivery": sum_field("in_delivery"),
        "closed": sum_field("closed"),
        "blocked": sum_field("blocked"),
        "cancelled": sum_field("cancelled"),
    }
    return {
        "generated_at": time.time(),
        "kpis": {
            "groups": len(visible),
            "members": int(total_members),
            "active_members": int(active_members),
            "orders": status_counts["orders"],
            "closed_orders": status_counts["closed"],
            "in_progress": status_counts["in_progress"],
            "blocked_orders": status_counts["blocked"],
            "open_disputes": sum_field("open_disputes"),
            "open_concerns": open_concerns,
            "quality_rework_rate": rework_rate,
            "demo_payments": demo_payment_total,
        },
        "status_counts": status_counts,
        "groups": visible,
        "suppressed_groups": sum(1 for row in summary if not isinstance(row.get("orders"), int)),
        "alerts": alerts[:12],
        "concerns": concerns,
        "recent_activity": [
            {"id": event.i, "type": event.type, "order_id": event.order_id, "created": event.ts}
            for event in reversed(recent)
        ],
    }
def open_registration(): return os.getenv("OPEN_REGISTRATION", "0") == "1"
def register_self(phone, name, role, skill=None, lang="en"):
    """A new number registers itself over WhatsApp (language -> name -> role -> skill). Only when OPEN_REGISTRATION=1; otherwise the leader adds members."""
    from auth import norm
    if not open_registration(): raise Err(403, "Self-registration is switched off. Please ask your group leader to add you.")
    with db.S() as s:
        p = norm(phone)
        if s.scalars(select(db.User).where(db.User.phone == p)).first(): raise Err(409, "Phone already registered")
        g = s.scalars(select(db.Group)).first()
        if not g: raise Err(409, "No group exists yet")
        member = role == "seller"
        u = db.User(phone=p, name=(str(name).strip()[:40] or "Guest"), role="seller" if member else "buyer", group_id=g.id if member else None,
                    skills=[skill] if (member and skill) else [], capacity=30 if member else 0, consent_at=time.time(),
                    lang=lang, preferred_language=lang)
        s.add(u); s.flush(); LED.append("consent.recorded", {"purpose": "order processing and earnings records", "via": "whatsapp"}, f"{u.role}:{u.id}", s=s); s.commit()
        return {"id": u.id, "name": u.name, "role": u.role}

def submit_join_request(phone, name, skill, lang, code, consent=False):
    """Create a pending member request only after consent and valid invite-code checks."""
    from auth import norm
    phone = norm(phone)
    code = str(code or "").strip()
    if not consent: raise Err(422, "Consent is required before requesting group membership")
    with db.S() as s:
        invite = s.scalars(select(db.GroupInvite).where(db.GroupInvite.code == code, db.GroupInvite.active == True)).first()  # noqa: E712
        if not invite: raise Err(422, "That group code was not recognized. Ask your leader for the current code.")
        if s.scalars(select(db.User).where(db.User.phone == phone)).first():
            raise Err(409, "This number is already registered. Please contact your group leader.")
        pending = s.scalars(select(db.JoinRequest).where(db.JoinRequest.phone == phone, db.JoinRequest.status == "pending")).first()
        if pending: raise Err(409, "Your request is already waiting for a leader.")
        request = db.JoinRequest(phone=phone, name=str(name).strip()[:40] or "Member", group_id=invite.group_id,
                                 skill=str(skill or "")[:40], lang=lang, status="pending",
                                 created=time.time(), consent_at=time.time())
        s.add(request); s.flush()
        LED.append("consent.recorded", {"purpose": "work and pay visibility", "via": "whatsapp",
                                        "request_id": request.id},
                   f"join_request:{request.id}", s=s)
        leaders = list(s.scalars(select(db.User).where(db.User.group_id == invite.group_id, db.User.role == "leader", db.User.active == True)))  # noqa: E712
        for leader in leaders:
            _queue_action(s, leader, "join_request", request.id, "leader_join_request", {
                "name": request.name,
                "skill": request.skill,
            }, "action_title_join")
        s.commit()
        return {"ok": True, "request_id": request.id, "group_id": invite.group_id}

def pending_join_request(phone):
    from auth import norm
    with db.S() as s:
        return bool(s.scalars(select(db.JoinRequest).where(db.JoinRequest.phone == norm(phone),
                                                           db.JoinRequest.status == "pending")).first())

def resolve_join_request(user, request_id, approve):
    """A group's leader alone can approve or reject its pending member requests."""
    if user["role"] != "leader": raise Err(403, "Only the group leader can review join requests")
    with db.S() as s:
        request = s.get(db.JoinRequest, int(request_id))
        if not request or request.group_id != user["group_id"] or request.status != "pending":
            raise Err(404, "Join request not found")
        existing = s.scalars(select(db.User).where(db.User.phone == request.phone)).first()
        if existing: raise Err(409, "That phone number is already registered")
        if approve:
            member = db.User(phone=request.phone, name=request.name, role="seller", group_id=request.group_id,
                             skills=[request.skill] if request.skill else [], capacity=30, active=True, lang=request.lang,
                             preferred_language=request.lang)
            s.add(member); s.flush()
            member_state = s.get(db.ChatState, request.phone) or db.ChatState(
                phone=request.phone, updated_at=time.time()
            )
            member_state.step, member_state.data = "menu", {}
            member_state.lang, member_state.updated_at = request.lang, time.time()
            s.merge(member_state)
            LED.append("member.join_approved", {"request_id": request.id, "skill": request.skill}, f"leader:{user['id']}", s=s)
            request.status = "approved"
            notify.send(request.phone, i18n.t("join_approved", request.lang, name=request.name))
        else:
            request.status = "rejected"
            LED.append("member.join_rejected", {"request_id": request.id}, f"leader:{user['id']}", s=s)
            notify.send(request.phone, i18n.t("join_rejected", request.lang))
        leader = s.get(db.User, user["id"])
        if leader:
            _remove_action(s, leader, "join_request", request.id)
        s.commit()
        return {"ok": True, "status": request.status, "name": request.name}

ROLES = ("buyer", "leader", "seller", "officer")
def switch_owner_role(user, role):
    """Programme owner only (OWNER_PHONE): lets one phone act as each role in turn, so one person can test the whole flow."""
    role = {"member": "seller", "admin": "officer"}.get(role, role)
    if role not in ROLES: raise Err(422, "Send ROLE buyer, ROLE leader, ROLE member or ROLE officer")
    with db.S() as s:
        u = s.get(db.User, user["id"]); g = s.scalars(select(db.Group)).first()
        u.role = role; u.group_id = g.id if (role in ("leader", "seller") and g) else None
        if role == "seller":
            u.skills = list(u.skills or []) or list(ALL_STAGES); u.capacity = u.capacity or 30
        LED.append("role.switched", {"to": role}, f"owner:{u.id}", s=s); s.commit()
    return role


# ---- products and group rate cards ----
def products():
    return [{"key": k, "label": t["label"], "unit": t["unit"], "stages": t["stages"], "cost": t["cost"]} for k, t in defaults.TEMPLATES.items()]
def ratecards_list(user):
    """Leader and members of a group see its cards: the active version per product (or the default) plus anything awaiting approval."""
    if user["role"] not in ("leader", "seller"): raise Err(403, "Not allowed")
    with db.S() as s:
        rows = list(s.scalars(select(db.RateCard).where(db.RateCard.group_id == user["group_id"]).order_by(db.RateCard.product, db.RateCard.version.desc())))
        act = {k: ratecards.active(s, user["group_id"], k) for k in defaults.TEMPLATES}
        return {"active": [{**c, "label": defaults.TEMPLATES[k]["label"]} for k, c in act.items()], "history": [ratecards.view(r, user["id"]) for r in rows]}
def propose_ratecard(user, product, stages, cost, note=""):
    _leader_only(user)
    try: st, c = ratecards.validate(product, stages, cost)
    except ratecards.Bad as e: raise Err(422, str(e))
    with db.S() as s:
        if s.scalars(select(db.RateCard).where(db.RateCard.group_id == user["group_id"], db.RateCard.product == product, db.RateCard.status == "proposed")).first():
            raise Err(409, "A proposed rate card for this product is already waiting for approval")
        last = s.scalars(select(db.RateCard).where(db.RateCard.group_id == user["group_id"], db.RateCard.product == product).order_by(db.RateCard.version.desc())).first()
        r = db.RateCard(group_id=user["group_id"], product=product, version=(last.version if last else 0) + 1, status="proposed", stages=st, cost=c,
                        note=str(note)[:200], leader_ok=True, member_ok=[], created=time.time())
        s.add(r); s.flush(); LED.append("ratecard.proposed", {"product": product, "version": r.version, "stages": st, "cost": c}, f"leader:{user['id']}", s=s)
        _ratecard_settle(s, user, r); s.commit()
        _tell(s, user["group_id"], "seller", f"New {defaults.TEMPLATES[product]['label']} rate card v{r.version} proposed. Please review it and approve in the dashboard.")
        return ratecards.view(r, user["id"])
def _ratecard_settle(s, user, r):
    n_members = len(list(s.scalars(select(db.User).where(db.User.group_id == r.group_id, db.User.role == "seller", db.User.active == True))))  # noqa: E712
    if r.status == "proposed" and r.leader_ok and len(r.member_ok or []) >= min(ratecards.QUORUM, n_members):
        for o in s.scalars(select(db.RateCard).where(db.RateCard.group_id == r.group_id, db.RateCard.product == r.product, db.RateCard.status == "active")): o.status = "superseded"
        r.status, r.approved_at = "active", time.time()
        LED.append("ratecard.activated", {"product": r.product, "version": r.version, "members": r.member_ok}, f"group:{r.group_id}", s=s)
def approve_ratecard(user, cid):
    if user["role"] not in ("leader", "seller"): raise Err(403, "Not allowed")
    with db.S() as s:
        r = s.get(db.RateCard, cid)
        if not r or r.group_id != user["group_id"]: raise Err(404, "Rate card not found")
        if r.status != "proposed": raise Err(409, f"This rate card is '{r.status}', not waiting for approval")
        if user["role"] == "seller":
            if user["id"] in (r.member_ok or []): raise Err(409, "You already approved this rate card")
            r.member_ok = list(r.member_ok or []) + [user["id"]]
        LED.append("ratecard.approval", {"product": r.product, "version": r.version}, f"{user['role']}:{user['id']}", s=s)
        _ratecard_settle(s, user, r); s.commit(); return ratecards.view(r, user["id"])
def reject_ratecard(user, cid):
    _leader_only(user)
    with db.S() as s:
        r = s.get(db.RateCard, cid)
        if not r or r.group_id != user["group_id"]: raise Err(404, "Rate card not found")
        if r.status != "proposed": raise Err(409, "Only a proposed rate card can be withdrawn")
        r.status = "rejected"; LED.append("ratecard.rejected", {"product": r.product, "version": r.version}, f"leader:{user['id']}", s=s); s.commit()
        return ratecards.view(r, user["id"])


# ---- delivery and acceptance: settled -> ready_for_delivery -> dispatched -> (partially_delivered ->)* closed; blocked and cancelled are side exits ----
def _img_ok(photo): return photo if isinstance(photo, str) and photo.split(";")[0] in ("data:image/jpeg", "data:image/png", "data:image/webp") and len(photo) <= 250_000 else None
def _ndv(o, **kw): d = {**(o.data.get("delivery") or {}), **kw}; _set(o, delivery=d); return d
def _int(v, lo, hi, msg):
    try: n = int(v); assert lo <= n <= hi; return n
    except Exception: raise Err(422, msg)

def mark_ready(user, oid, counted, note=""):
    """Quantity check before anything leaves the village: the leader counts the finished, packed pieces. Fewer than still owed = a partial delivery, said openly."""
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "settled", "partially_delivered"); d = _dv(o); rem = o.data["order"]["qty"] - d["delivered"]
        n = _int(counted, 1, rem, f"Count the packed pieces: a number from 1 to {rem} (still owed to the buyer)")
        qc = {"counted": n, "owed": rem, "match": n == rem, "note": str(note)[:200], "by": user["id"], "ts": time.time()}
        _ndv(o, qc=qc); _set(o, "ready_for_delivery"); _log(s, o, "delivery.qty_checked", user, {"counted": n, "owed": rem, "match": n == rem}); s.commit()
        if n < rem: _tell(s, o.group_id, "leader", f"Order #{o.id}: you packed {n} of {rem} owed pieces. This will go as a partial delivery.")
        return _view(s, o, user)

def dispatch(user, oid, courier, tracking="", date="", note=""):
    _leader_only(user)
    courier = str(courier or "").strip()[:60]
    if not courier: raise Err(422, "Say how it is being sent (courier, bus, own vehicle, hand delivery)")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "ready_for_delivery"); d = _dv(o); qc = d["qc"]
        if not qc:
            raise Err(409, "Complete the packed-pieces quantity check before dispatch")
        sh = {"i": len(d["shipments"]), "qty": qc["counted"], "courier": courier, "tracking": str(tracking or "")[:60], "date": str(date or "")[:30], "note": str(note)[:200], "photo": None, "received": None, "signoff": None, "ts": time.time()}
        _ndv(o, shipments=d["shipments"] + [sh]); _set(o, "dispatched"); _log(s, o, "delivery.dispatched", user, {"i": sh["i"], "qty": sh["qty"], "courier": courier, "tracking": sh["tracking"]}); s.commit()
        b = s.get(db.User, o.buyer_id)
        _queue_action(s, b, "delivery", o.id, "delivery_action", {
            "order": o.id, "units": sh["qty"], "courier": courier,
            "tracking": f" ({sh['tracking']})" if sh["tracking"] else "",
        }, "action_title_delivery")
        return _view(s, o, user)

def delivery_photo(user, oid, photo):
    """Proof of delivery: a photo of the packed or delivered goods, attached to the current shipment."""
    _leader_only(user)
    ph = _img_ok(photo)
    if not ph: raise Err(422, "Send a JPEG, PNG or WebP photo under about 180 KB")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "dispatched"); d = _dv(o); sh = [dict(x) for x in d["shipments"]]; sh[-1]["photo"] = ph
        _ndv(o, shipments=sh); _log(s, o, "delivery.photo_added", user, {"i": sh[-1]["i"]}); s.commit(); return _view(s, o, user)

def delivery_photo_get(user, oid, i):
    if user["role"] not in ("leader", "buyer"): raise Err(403, "Not allowed")
    with db.S() as s:
        o = _order(s, oid, user); sh = _dv(o)["shipments"]
        if not 0 <= i < len(sh) or not sh[i].get("photo"): raise Err(404, "No photo")
        return sh[i]["photo"]

def signoff(user, oid, received, note="", final=False, rating=None, rating_note=""):
    """Buyer sign-off: how many pieces actually arrived. Short = partially_delivered (the rest can be sent), or the buyer can accept the shortfall and close."""
    if user["role"] not in ("buyer", "leader"): raise Err(403, "Only the buyer can sign off a delivery")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "dispatched")
        if user["role"] == "leader" and not o.data.get("on_behalf"): raise Err(403, "Only the buyer can sign off this delivery")
        d = _dv(o); sh = [dict(x) for x in d["shipments"]]; cur = sh[-1]
        n = _int(received, 0, cur["qty"], f"Say how many pieces arrived: 0 to {cur['qty']}")
        cur.update(received=n, signoff={"by": user["id"], "note": str(note)[:200], "ts": time.time(), "short": cur["qty"] - n})
        tot = d["delivered"] + n; qty = o.data["order"]["qty"]
        _ndv(o, shipments=sh, delivered=tot)
        done = tot >= qty or bool(final)
        _set(o, "closed" if done else "partially_delivered")
        _log(s, o, "delivery.signed_off", user, {"i": cur["i"], "received": n, "sent": cur["qty"], "delivered": tot, "of": qty, "accepted_short": bool(final and tot < qty)}); s.commit()
        if done and rating is not None:
            rate_buyer_group(user, oid, rating, rating_note)
        _tell(s, o.group_id, "leader", f"Order #{o.id}: buyer received {n} of {cur['qty']} pieces ({tot}/{qty} in total). " + ("Order closed." if done else f"{qty - tot} still owed: pack them and send READY {o.id} <pieces>."))
        return _view(s, o, user)

def rate_buyer_group(user, oid, stars, comment=""):
    if user["role"] != "buyer": raise Err(403, "Only the buyer can rate this group")
    try: stars = int(stars)
    except (TypeError, ValueError): raise Err(422, "Choose a rating from 1 to 5")
    if stars < 1 or stars > 5: raise Err(422, "Choose a rating from 1 to 5")
    with db.S() as s:
        order = _order(s, oid, user)
        if order.status != "closed": raise Err(409, "Rate the group after the order is closed")
        row = s.scalars(select(db.BuyerRating).where(db.BuyerRating.order_id == oid)).first()
        if row and row.buyer_id != user["id"]: raise Err(404, "Order not found")
        now = time.time()
        if row:
            row.stars, row.comment, row.created = stars, str(comment or "").strip()[:300], now
        else:
            row = db.BuyerRating(order_id=oid, buyer_id=user["id"], group_id=order.group_id,
                                 stars=stars, comment=str(comment or "").strip()[:300], created=now)
            s.add(row)
        s.flush()
        _log(s, order, "buyer.rating_submitted", user, {"stars": stars})
        s.commit()
        return {"ok": True, "stars": stars}

def block(user, oid, reason):
    """Delivery cannot go ahead (road closed, buyer unreachable, goods held up). Remembers the state to come back to."""
    _leader_only(user); reason = str(reason or "").strip()[:200]
    if not reason: raise Err(422, "Say why the delivery is blocked")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, *DELIVERY_OPEN)
        _set(o, "blocked", blocked={"reason": reason, "prev": o.status, "ts": time.time()}); _log(s, o, "order.blocked", user, {"reason": reason, "prev": o.data["blocked"]["prev"]}); s.commit()
        b = s.get(db.User, o.buyer_id); notify.send(b.phone, f"Order #{o.id} is on hold: {reason}. The group will update you.")
        return _view(s, o, user)

def unblock(user, oid, note=""):
    _leader_only(user)
    with db.S() as s:
        o = _order(s, oid, user); _need(o, "blocked"); prev = o.data["blocked"]["prev"]
        _set(o, prev, blocked=None); _log(s, o, "order.unblocked", user, {"back_to": prev, "note": str(note)[:200]}); s.commit(); return _view(s, o, user)

def cancel(user, oid, reason=""):
    """Before production starts the buyer or the leader can cancel with no money owed. After that the group and buyer must settle it (blocked + leader), not a silent cancel."""
    if user["role"] not in ("buyer", "leader"): raise Err(403, "Not allowed")
    with db.S() as s:
        o = _order(s, oid, user); _need(o, *CANCELLABLE)
        prev = o.status; _set(o, "cancelled", cancelled={"by": user["role"], "reason": str(reason or "")[:200], "ts": time.time()}); _log(s, o, "order.cancelled", user, {"reason": str(reason or "")[:200], "from": prev}); s.commit()
        if user["role"] == "buyer": _tell(s, o.group_id, "leader", f"Buyer cancelled order #{o.id}. No work had started.")
        else:
            b = s.get(db.User, o.buyer_id); notify.send(b.phone, f"Order #{o.id} was cancelled by the group. Reason: {str(reason or 'not given')[:100]}")
        return _view(s, o, user)
