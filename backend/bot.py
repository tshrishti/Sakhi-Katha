"""WhatsApp commands for buyers, leaders and members. Same service layer and permissions as the dashboards.
Like MaaSakhi: short messages, the number identifies the user, language is chosen on first contact, photos and voice notes work.
Unknown numbers get nothing unless OPEN_REGISTRATION=1 (then they register themselves like in MaaSakhi); otherwise the leader adds members."""
import logging, time
from sqlalchemy import select
import auth, bootstrap, convo, db, i18n, llm, svc, voice, voice_router
import pay_explainer

SEEN, PREF, ONB = set(), {}, {}
SKILLS = {"1": "cutting", "2": "stitching", "3": "finishing", "4": "packing"}
log = logging.getLogger("sakhi.bot")

class BotMessage(str):
    def __new__(cls, text, voice_text=None, voice_replay=False):
        result = super().__new__(cls, text)
        result.voice_text = voice_text
        result.voice_replay = voice_replay
        return result


def _pay_flow(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        history = state.history if state and isinstance(state.history, list) else []
        rows = [item for item in history if isinstance(item, dict)
                and item.get("kind") == "pay_explainer"
                and item.get("expires", 0) > time.time()]
        return dict(rows[-1]) if rows else None


def _save_pay_flow(phone, step, period=None, order_id=None):
    with db.S() as s:
        state = s.get(db.ChatState, phone) or db.ChatState(
            phone=phone, step=None, data={}, history=[], lang="en", updated_at=time.time()
        )
        history = state.history if isinstance(state.history, list) else []
        history = [item for item in history if not (
            isinstance(item, dict) and item.get("kind") == "pay_explainer"
        )]
        history.append({
            "kind": "pay_explainer", "step": step, "period": period,
            "order_id": order_id, "expires": time.time() + convo.TTL,
        })
        state.history, state.updated_at = history[-20:], time.time()
        s.merge(state); s.commit()


def _clear_pay_flow(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        if not state or not isinstance(state.history, list):
            return
        state.history = [item for item in state.history if not (
            isinstance(item, dict) and item.get("kind") == "pay_explainer"
        )]
        state.updated_at = time.time()
        s.commit()


def _voice_history(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        history = state.history if state and isinstance(state.history, list) else []
        return [dict(item) for item in history if isinstance(item, dict)]


def _save_voice_history(phone, item):
    with db.S() as s:
        state = s.get(db.ChatState, phone) or db.ChatState(
            phone=phone, step=None, data={}, history=[], lang="en", updated_at=time.time()
        )
        history = [entry for entry in (state.history or [])
                   if not (isinstance(entry, dict) and entry.get("kind") == item["kind"])]
        history.append(item)
        state.history, state.updated_at = history[-20:], time.time()
        s.merge(state)
        s.commit()


def _repeat_voice_reply(phone, language):
    now = time.time()
    rows = [item for item in _voice_history(phone)
            if item.get("kind") == "voice_last_reply" and item.get("expires", 0) > now]
    if not rows:
        return BotMessage(i18n.t("voice_replay_empty", language))
    last = rows[-1]
    if last.get("replayed"):
        return BotMessage(i18n.t("voice_replay_used", language))
    return BotMessage(last["text"], voice_text=last["text"], voice_replay=True)


def record_voice_reply(sender, text, replay=False):
    if not text:
        return
    phone = auth.norm(sender)
    if replay:
        now = time.time()
        rows = [item for item in _voice_history(phone)
                if item.get("kind") == "voice_last_reply"
                and item.get("expires", 0) > now]
        if rows and rows[-1].get("text") == str(text) and not rows[-1].get("replayed"):
            last = rows[-1]
            last["replayed"] = True
            _save_voice_history(phone, last)
        return
    _save_voice_history(auth.norm(sender), {
        "kind": "voice_last_reply", "text": str(text),
        "expires": time.time() + 300, "replayed": False,
    })


def flag_voice_tts_unavailable(sender, language):
    phone = auth.norm(sender)
    now = time.time()
    if any(item.get("kind") == "voice_tts_alert" and item.get("expires", 0) > now
           for item in _voice_history(phone)):
        return
    _save_voice_history(phone, {
        "kind": "voice_tts_alert", "expires": now + 86400,
    })
    with db.S() as s:
        member = s.scalars(select(db.User).where(
            db.User.phone == phone, db.User.active == True
        )).first()  # noqa: E712
        user = {"role": member.role, "group_id": member.group_id} if member else {}
    svc.handoff(
        user, user.get("group_id"),
        f"Voice-first replies are unavailable for language {language}. "
        "Please help the member choose a supported language or contact them.",
    )


def voice_first_for_sender(sender):
    phone = auth.norm(sender)
    with db.S() as s:
        user = s.scalars(select(db.User).where(
            db.User.phone == phone, db.User.active == True
        )).first()  # noqa: E712
        if user:
            return bool(user.voice_first)
        state = s.get(db.ChatState, phone)
        return bool(
            state and (state.step or "").startswith("onboard_")
            and (state.data or {}).get("voice_first")
        )


def _pay_explanation_reply(user, period=None, order_id=None):
    result = svc.member_pay_explanation(
        user, order_id=order_id, period=period
    )
    if result["status"] != "ok":
        _clear_pay_flow(auth.norm(user["phone"]))
        return i18n.t("pay_no_payout", user["lang"])
    _save_pay_flow(auth.norm(user["phone"]), "options",
                   result.get("period"), order_id)
    return BotMessage(result["message"], result["voice_summary"])


def _pay_explainer_message(user, phone, text):
    flow = _pay_flow(phone)
    if pay_explainer.detect_intent(text):
        return _pay_explanation_reply(
            user, period=pay_explainer.requested_period(text),
            order_id=pay_explainer.requested_order_id(text),
        )
    if not flow:
        return None
    normalized = " ".join((text or "").strip().lower().split())
    if flow.get("step") == "concern":
        if not normalized:
            return i18n.t("pay_concern_prompt", user["lang"])
        svc.member_raise_concern(user, text)
        _clear_pay_flow(phone)
        return i18n.t("pay_concern_sent", user["lang"])
    if normalized in ("1", "concern", "wrong", "raise a concern", "चिंता",
                      "चिंता दर्ज करें", "तक्रार", "উদ্বেগ", "கவலை"):
        _save_pay_flow(phone, "concern", flow.get("period"), flow.get("order_id"))
        return i18n.t("pay_concern_prompt", user["lang"])
    if normalized in ("2", "hear", "again", "hear this again", "पुन्हा ऐका",
                      "আবার শুনুন", "மீண்டும் கேளுங்கள்", "फिर से सुनें"):
        return _pay_explanation_reply(
            user, period=flow.get("period"), order_id=flow.get("order_id")
        )
    selected_order = pay_explainer.requested_order_id(text)
    selected_period = pay_explainer.requested_period(text)
    if selected_order or selected_period:
        return _pay_explanation_reply(user, period=selected_period, order_id=selected_order)
    if flow.get("step") == "options" and convo._is_command("seller", normalized.split()):
        _clear_pay_flow(phone)
        return None
    return i18n.t("pay_choice_prompt", user["lang"])


def _id(w):
    try: return int(w[1])
    except Exception: raise svc.Err(422, "Please send the order number, e.g. ACCEPT 12")
def _st(v): return v["status"].replace("_", " ")
def _fmt(v):
    extra = f" {v['progress_pct']}% of work done" if v.get("progress_pct") and v["status"] == "in_production" else ""
    return f"#{v['id']} {v['order']['qty']} pcs Rs {v['order']['offered_price']} [{_st(v)}]" + (f" quote Rs {v['quote']}" if v.get("quote") else "") + extra
def _mine(u, oid): return next((x for x in svc.my_orders(u) if x["id"] == oid), None)


def _pending_orders_request(text):
    normalized = " ".join((text or "").casefold().split())
    routed_intent, _ = voice_router.deterministic_intent(text)
    if routed_intent == "pending_orders":
        return True
    return (
        "pending" in normalized
        and ("order" in normalized or "orders" in normalized)
        and any(word in normalized for word in (
            "how many", "count", "pending", "left", "remaining",
        ))
    ) or any(phrase in normalized for phrase in (
        "कितने ऑर्डर पेंडिंग", "कितने ऑर्डर बाकी",
        "कितने ऑर्डर लंबित", "pending orders kitne",
        "kitne orders pending", "kitne order pending",
    ))


def _pending_orders_reply(u):
    if u["role"] == "buyer":
        rows = svc.buyer_orders(u)
        terminal = {"closed", "cancelled"}
        count = sum(1 for row in rows if row.get("status") not in terminal)
    elif u["role"] == "seller":
        tasks = svc.tasks(u)
        terminal = {"settled", "closed", "cancelled"}
        count = len({
            task.get("order_id")
            for task in tasks
            if task.get("order_id") is not None and task.get("status") not in terminal
        })
    else:
        rows = svc.my_orders(u)
        terminal = {"closed", "cancelled"}
        count = sum(1 for row in rows if row.get("status") not in terminal)

    language = u.get("lang") or "en"
    if language == "hi":
        text = f"आपके {count} ऑर्डर पेंडिंग हैं।" if count else "अभी कोई पेंडिंग ऑर्डर नहीं है।"
        return BotMessage(text, voice_text=text)
    if language == "hing":
        text = f"Aapke {count} orders pending hain." if count else "Abhi koi pending order nahi hai."
        return BotMessage(text, voice_text=text)
    if language == "mr":
        text = f"आपले {count} ऑर्डर प्रलंबित आहेत." if count else "सध्या कोणतेही प्रलंबित ऑर्डर नाही."
        return BotMessage(text, voice_text=text)
    if language == "bn":
        text = f"আপনার {count}টি অর্ডার বাকি আছে।" if count else "এখন কোনো পেন্ডিং অর্ডার নেই।"
        return BotMessage(text, voice_text=text)
    if language == "ta":
        text = f"உங்களிடம் {count} ஆர்டர்கள் நிலுவையில் உள்ளன." if count else "நிலுவையில் எந்த ஆர்டரும் இல்லை."
        return BotMessage(text, voice_text=text)
    text = f"You have {count} pending orders." if count else "You have no pending orders."
    return BotMessage(text, voice_text=text)


def _question_request(text):
    normalized = " ".join((text or "").casefold().split())
    if "?" in str(text or ""):
        return True
    return any(normalized.startswith(prefix) for prefix in (
        "how ", "what ", "which ", "where ", "when ", "why ", "who ", "can ",
        "could ", "do ", "does ", "is ", "are ",
        "क्या ", "कितना ", "कितने ", "कौन ", "कहां ", "कहाँ ", "कब ", "क्यों ",
        "मेरा ", "मेरी ", "मेरे ", "my ", "tell me ", "show me ",
    ))


def _grounded_question_context(u):
    if u["role"] == "buyer":
        rows = svc.buyer_orders(u)
        return {"orders": [
            {
                "id": row["id"],
                "status": row["status"],
                "product": (row.get("order") or {}).get("product"),
                "quantity": (row.get("order") or {}).get("qty"),
                "quote": row.get("quote"),
                "delivery": row.get("delivery") or {},
            }
            for row in rows[:30]
        ]}
    if u["role"] == "seller":
        tasks = svc.tasks(u)
        earnings = svc.earnings(u)
        return {
            "tasks": [
                {
                    "order_id": row.get("order_id"),
                    "stage": row.get("stage"),
                    "status": row.get("status"),
                    "units": row.get("units"),
                    "done": row.get("done"),
                }
                for row in tasks[:30]
            ],
            "earnings": [
                {
                    "order_id": row.get("order_id"),
                    "explain": row.get("explain"),
                    "status": row.get("status"),
                }
                for row in earnings[:30]
            ],
        }
    rows = svc.my_orders(u)
    return {"orders": [
        {
            "id": row["id"],
            "status": row["status"],
            "product": (row.get("order") or {}).get("product"),
            "quantity": (row.get("order") or {}).get("qty"),
            "quote": row.get("quote"),
            "delivery": row.get("delivery") or {},
            "progress_pct": row.get("progress_pct"),
        }
        for row in rows[:30]
    ]}


def _pay_slip_request(text):
    normalized = " ".join((text or "").lower().split())
    return pay_explainer.detect_intent(text) or any(term in normalized for term in (
        "earnings", "kitna", "kamaya", "kamai", "paise", "earned", "कमाई", "कमाया", "कितनी",
        "hear this again", "फिर से सुनें", "पुन्हा ऐका", "আবার শুনুন", "மீண்டும் கேளுங்கள்",
    ))


def _buyer(u, t, w, media):
    c = w[0] if w else ""
    if c == "status": return convo._buyer_status(u, t)
    if c == "accept": v = svc.accept_quote(u, _id(w)); return f"Order #{v['id']} confirmed at Rs {v['quote']}. The group will start soon."
    if c == "received":
        if len(w) < 3 or not w[2].isdigit(): raise svc.Err(422, "Send RECEIVED <order> <pieces that arrived>, e.g. RECEIVED 12 190")
        v = svc.signoff(u, _id(w), w[2], " ".join(t.split()[3:]), "final" in w[3:]); d = v["delivery"]
        return f"Thank you. Order #{v['id']}: {d['delivered']} of {d['ordered']} pieces received. Status: {_st(v)}."
    if c == "cancel":
        return convo._begin_buyer_request(
            u, auth.norm(u["phone"]), t, "cancel"
        )
    if c == "rate":
        if len(w) < 3: raise svc.Err(422, "Send RATE <order> <1-5> [comment]")
        result = svc.rate_buyer_group(u, _id(w), w[2], " ".join(t.split()[3:]))
        return f"Thank you for rating the group {result['stars']}/5."
    if c == "group":
        if len(w) < 2: return convo.change_group(u, auth.norm(u["phone"]))
        svc.set_preferred_group(u, _id(w)); return "Group selected."
    if (len(w) == 1 and c in ("help", "hi", "hello", "namaste")) or not t: return convo.role_menu(u)
    groups = svc.groups()
    group_id = u.get("preferred_group_id") or svc.preferred_group(u)
    if not group_id and len(groups) == 1: group_id = groups[0]["id"]
    if not group_id:
        return "Choose a group first. Send CHANGE GROUP to see the available groups."
    v = svc.submit_order(u, group_id, t)
    return f"Order #{v['id']} sent to {v['group']}. You will get a quote here." + (f"\nPlease clarify: {'; '.join(v['unclear'])}" if v["unclear"] else "")

def _checklist(u, w, t):
    """CHECKLIST <order> shows the buyer-specification checklist. Leader only: CHECKLIST <order> SET item 1; item 2 replaces it."""
    oid = _id(w); rest = t.split(None, 2)[2] if len(t.split(None, 2)) > 2 else ""
    if rest.lower().startswith("set ") and u["role"] == "leader": svc.set_checklist(u, oid, rest[4:].split(";"))
    return f"Quality checklist for order #{oid}:\n" + "\n".join(f"{i}. {c['text']}" for i, c in enumerate(svc.get_checklist(u, oid), 1)) + ("\n(Leader: CHECKLIST %d SET first point; second point  replaces this list.)" % oid if u["role"] == "leader" else "")

def _leader(u, t, w, media):
    c = w[0] if w else ""
    if c == "buyerrequests":
        rows = svc.leader_buyer_requests(u)
        if not rows:
            return i18n.t("buyer_requests_empty", u["lang"])
        lines = []
        for request in rows:
            details = request["details"] or {}
            if request["kind"] == "quote_review":
                reason = i18n.t(
                    "buyer_quote_review_reason_" +
                    details.get("review_reason", "cannot_evaluate"),
                    u["lang"],
                )
                summary = i18n.t(
                    "buyer_request_quote_summary", u["lang"],
                    product=details.get("product") or "-",
                    quantity=details.get("qty") or "-",
                    days=details.get("deadline_days") or "-",
                    reason=reason,
                )
            else:
                summary = details.get("message") or i18n.t(
                    "buyer_request_no_details", u["lang"]
                )
            lines.append(i18n.t(
                "buyer_request_queue_line", u["lang"],
                request=request["id"],
                buyer=request.get("buyer_name") or "Buyer",
                request_type=i18n.t("buyer_request_" + request["kind"], u["lang"]),
                order=request["order_id"] or "-",
                summary=summary,
            ))
        return i18n.t("buyer_requests_header", u["lang"]) + "\n" + "\n".join(lines)
    if c == "join":
        if len(w) != 3 or not w[1].isdigit() or w[2] not in ("1", "2"):
            raise svc.Err(422, "Send JOIN <request number> 1 to approve or 2 to reject")
        result = svc.resolve_join_request(u, int(w[1]), w[2] == "1")
        key = "join_request_approved" if result["status"] == "approved" else "join_request_rejected"
        return i18n.t(key, u["lang"], order=w[1])
    if c == "accept": v = svc.accept_quote(u, _id(w)); return f"Recorded: the buyer accepted order #{v['id']} at Rs {v['quote']}. Send PLAN {v['id']}."
    if c == "orders": return "\n".join(_fmt(v) for v in svc.my_orders(u)[:8]) or "No orders."
    if c == "checklist": return _checklist(u, w, t)
    if c == "quote":
        reason = " ".join(w[4:]) if len(w) > 4 and w[3].lower() == "reason" else None
        v = svc.quote(u, _id(w), w[2] if len(w) > 2 else None, reason)
        return (f"Quote Rs {v['quote']} sent. Floor price is Rs {v['price']['per_unit']['floor']}. "
                f"Estimated average effective hourly earning at the buyer's offer: "
                f"Rs {v['price']['effective_hourly_at_offer']}/hr.")
    if c == "plan":
        v = svc.plan(u, _id(w)); a = v["plan"]
        return "\n".join(f"{x['name']}: {x['stage']} x{x['units']}" for x in a["assignments"]) + ("\nRISK: " + "; ".join(a["issues"]) if a["issues"] else "") + f"\nSend START {v['id']} to approve."
    if c == "start": svc.start(u, _id(w)); return "Production started. Members have been told."
    if c == "pass":
        if len(w) < 3: raise svc.Err(422, "Send PASS <order> <name>, e.g. PASS 1 lakshmi")
        svc.review_sample(u, _id(w), w[2], "pass"); return f"{w[2].title()}'s sample passed. She has been told."
    if c == "rework":
        if len(w) < 4: raise svc.Err(422, "Send REWORK <order> <name> <pieces> <reason>, e.g. REWORK 1 lakshmi 4 stitching loose")
        v = svc.review_sample(u, _id(w), w[2], "rework", w[3], " ".join(t.split()[4:])); return f"Noted: {w[3]} of {w[2].title()}'s pieces need rework. They are paid once they pass. The payout proposal will use this number."
    if c == "risk":
        oid = _id(w); r = svc.risk(u, oid, w[2] if len(w) > 2 else None)
        head = f"Order #{oid}: {r['done']} of {r['needed']} pieces finished through every stage, {r['days_left']} day(s) left. Slowest stage: {r['slowest_stage']} ({r['per_day']} pieces/day). Projected {r['projected']}."
        return head + ("\nOn time." if not r["shortfall"] else f"\nShort by {r['shortfall']} pieces. Options (you and the group decide):\n- " + "\n- ".join(r["options"]))
    if c == "progress":
        o = _mine(u, _id(w))
        if not o: raise svc.Err(404, "Order not found")
        return "\n".join(f"{r['name']}: {r['stage']} {r['done']}/{r['units']}" for r in o["progress"]["rows"]) or "No plan yet."
    if c == "payout":
        oid, res = _id(w), {}
        o = _mine(u, oid)
        for name, n in zip(w[2::2], w[3::2]):                      # PAYOUT 1 lakshmi 4  -> 4 of Lakshmi's pieces need rework (overrides the sample review)
            for a in ((o or {}).get("plan") or {}).get("assignments", []):
                if a["name"].lower() == name and n.isdigit(): res[f"{a['member']}:{a['stage']}"] = {"accepted": max(a["units"] - int(n), 0), "pending": int(n)}
        v = svc.propose_payout(u, oid, res); return f"Payout proposed, total Rs {v['payout']['total']}. Members will review. Send APPROVE {v['id']}."
    if c == "approve": v = svc.approve_payout(u, _id(w)); return f"Order status: {_st(v)}."
    if c == "ready":
        if len(w) < 3 or not w[2].isdigit(): raise svc.Err(422, "Send READY <order> <pieces packed>, e.g. READY 12 200")
        v = svc.mark_ready(u, _id(w), w[2]); q = v["delivery"]["qc"]
        return f"Count recorded: {q['counted']} of {q['owed']} owed pieces." + ("" if q["match"] else " This will be a partial delivery.") + f" Send DISPATCH {v['id']} <courier> [tracking]."
    if c == "dispatch":
        if len(w) < 3: raise svc.Err(422, "Send DISPATCH <order> <courier> [tracking], e.g. DISPATCH 12 bus AB123")
        v = svc.dispatch(u, _id(w), w[2], w[3] if len(w) > 3 else ""); return f"Dispatched. The buyer has been told. Status: {_st(v)}."
    if c == "block": v = svc.block(u, _id(w), " ".join(t.split()[2:])); return f"Order #{v['id']} is blocked. The buyer has been told."
    if c == "unblock": v = svc.unblock(u, _id(w)); return f"Order #{v['id']} is back to: {_st(v)}."
    if c == "cancel": v = svc.cancel(u, _id(w), " ".join(t.split()[2:])); return f"Order #{v['id']} cancelled. The buyer has been told."
    if c == "resolve":
        oid = _id(w); o = _mine(u, oid)
        i = next((k for k, d in enumerate((o or {}).get("disputes", [])) if d["open"]), None)
        if i is None: return "No open dispute on that order."
        v = svc.resolve_dispute(u, oid, i, " ".join(t.split()[2:]) or "resolved by leader"); return f"Dispute resolved. Order status: {_st(v)}."
    return convo.role_menu(u)

def _seller(u, t, w, media):
    c, L = (w[0] if w else ""), u["lang"]
    if media and media.get("kind") == "image":                         # a photo = a first sample for the order she is working on
        cur = next((x for x in svc.tasks(u) if x["status"] == "in_production"), None)
        if not cur: raise svc.Err(409, "You have no task in production right now")
        result = svc.submit_sample(u, cur["order_id"], t, media.get("photo"))
        message = i18n.t("sample_ok", L, o=cur["order_id"], photo=" (photo)")
        if result.get("measuring_card_tip"):
            message += "\n" + i18n.t("measuring_card_tip", L, url=result["measuring_card_url"])
        return message
    explanation = _pay_explainer_message(u, auth.norm(u["phone"]), t)
    if explanation is not None:
        return explanation
    if c == "tasks": return "\n".join(i18n.t("task_line", L, o=x["order_id"], stage=i18n.stage(x["stage"], L), n=x["units"], pay=x["expected_pay"], done=x["done"], st=x["status"].replace("_", " ")) for x in svc.tasks(u)) or i18n.t("no_tasks", L)
    if c in ("earnings", "kitna", "kamaya", "paise") or (c not in ("dispute", "approve", "accept", "decline", "tasks", "done", "sample") and any(x in w for x in ("kitna", "kamaya", "earnings", "paise", "earned", "कमाई", "कमाया"))):
        return "\n".join(f"Order #{e['order_id']}: {e['explain']}" for e in svc.earnings(u)) or i18n.t("no_earn", L)
    if c == "done":
        nums = [x for x in w[1:] if x.isdigit()]
        if not nums: raise svc.Err(422, "Send DONE <order> <pieces>, e.g. DONE 1 20")
        oid, n = (int(nums[0]), nums[1]) if len(nums) > 1 else (next((x["order_id"] for x in svc.tasks(u) if x["status"] == "in_production"), 0), nums[0])
        r = svc.report_done(u, oid, n); return i18n.t("done_ok", L, n=r["done"], tot=r["units"], stage=i18n.stage(r["stage"], L), o=r["order_id"])
    if c == "sample":
        oid = int(w[1]) if len(w) > 1 and w[1].isdigit() else next((x["order_id"] for x in svc.tasks(u) if x["status"] == "in_production"), 0)
        result = svc.submit_sample(u, oid, " ".join(t.split()[2:]) if len(w) > 1 and w[1].isdigit() else " ".join(t.split()[1:]))
        message = i18n.t("sample_ok", L, o=oid, photo="")
        if result.get("measuring_card_tip"):
            message += "\n" + i18n.t("measuring_card_tip", L, url=result["measuring_card_url"])
        return message
    if c == "checklist": return _checklist(u, w, t)
    if c == "accept": r = svc.accept_task(u, _id(w)); return i18n.t("task_accepted", L, o=_id(w))
    if c == "decline": svc.decline(u, _id(w)); return i18n.t("declined", L)
    if c == "approve": v = svc.approve_payout(u, _id(w)); return i18n.t("thanks", L, st=_st(v))
    if c == "dispute": svc.dispute(u, _id(w), " ".join(w[2:]) or "no reason given"); return i18n.t("disputed", L)
    if c == "notices":
        result = svc.member_notices(u)
        lines = [f"#{x['id']} {'Seen' if x['seen'] else 'New'}: {x['message']}" for x in result["messages"][:8]]
        lines.extend(f"Leave #{x['id']}: {x['status']} ({', '.join(x['days'])})" for x in result["leave_requests"][:4])
        return "\n".join(lines) or "No notices yet."
    if c == "seen":
        if len(w) < 2 or not w[1].isdigit(): raise svc.Err(422, "Send SEEN <message number>")
        svc.member_ack_notice(u, int(w[1])); return "Message marked as seen."
    if c == "leave":
        if len(w) < 2: raise svc.Err(422, "Send LEAVE yyyy-mm-dd [yyyy-mm-dd] [reason]")
        days = [word.strip(",") for word in w[1:] if len(word.strip(",")) == 10 and word.strip(",")[4:5] == "-"]
        day_set = set(days)
        reason = " ".join(word for word in w[1:] if word.strip(",") not in day_set)
        result = svc.member_request_leave(u, days, reason)
        return f"Leave request #{result['id']} sent to your leader."
    return convo.role_menu(u)

def _onboard_state(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        if not state or not (state.step or "").startswith("onboard_"):
            return None
        if time.time() - (state.updated_at or 0) > convo.TTL:
            lang = state.lang or "en"
            voice_first = bool((state.data or {}).get("voice_first"))
            state.step, state.data, state.updated_at = "onboard_lang", {
                "voice_first": voice_first,
            }, time.time()
            s.commit()
            return {"step": "onboard_lang", "data": {"voice_first": voice_first},
                    "expired": True, "lang": lang}
        return {"step": state.step, "data": dict(state.data or {}), "expired": False,
                "lang": state.lang or "en"}

def _onboard_save(phone, step, data=None, lang="en"):
    with db.S() as s:
        state = s.get(db.ChatState, phone) or db.ChatState(
            phone=phone, step=step, data=data or {}, lang=lang, updated_at=time.time()
        )
        state.step, state.data, state.lang, state.updated_at = step, data or {}, lang, time.time()
        s.merge(state)
        s.commit()

def _onboard_clear(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        if state:
            state.step, state.data, state.updated_at = None, {}, time.time()
            s.commit()


def _onboard_unclear(phone, step, data, lang):
    tries = int(data.get("voice_unclear", 0)) + 1
    if tries == 1:
        data["voice_unclear"] = tries
        _onboard_save(phone, step, data, lang)
        return i18n.t("voice_registration_unclear", lang)
    _onboard_clear(phone)
    return i18n.t("voice_registration_escalated", lang)


def _onboard_prompt(key, language, voice_first):
    if voice_first:
        return i18n.t(key, language)
    return i18n.legacy_t(key, language)


def _onboard(phone, t, msg_id, voice_first=False):
    """Persist registration progress in ChatState; role and consent are explicit."""
    state = _onboard_state(phone)
    if not state:
        _onboard_save(phone, "onboard_lang", {"voice_first": bool(voice_first)})
        return _onboard_prompt("welcome_language", "en", voice_first)
    data, step, lang = state["data"], state["step"], state["lang"]
    voice_first = bool(data.get("voice_first") or voice_first)
    text = (t or "").strip()
    word = " ".join(text.lower().split())
    if step == "onboard_lang" and voice_first:
        spoken_code = voice.spoken_language_code(text)
        if spoken_code:
            text = word = spoken_code
    if state["expired"]:
        return _onboard_prompt("session_expired", lang, voice_first) + "\n" + _onboard_prompt(
            "welcome_language", lang, voice_first
        )
    if word in i18n.LANGUAGE_ALIASES:
        lang = i18n.LANGUAGE_ALIASES[word]
        if step == "onboard_lang":
            _onboard_save(phone, "onboard_name", {
                "lang": lang, "voice_first": voice_first,
            }, lang)
            return _onboard_prompt("ask_name", lang, voice_first)
        _onboard_save(phone, step, data, lang)
        prompt = {
            "onboard_lang": "welcome_language",
            "onboard_name": "ask_name",
            "onboard_role": "ask_role",
            "onboard_consent": "consent_buyer" if data.get("role") == "buyer" else "consent_member",
            "onboard_skill": "ask_skill",
            "onboard_group_code": "ask_group_code",
        }[step]
        return _onboard_prompt(prompt, lang, voice_first)
    if word in ("cancel", "stop", "exit"):
        _onboard_clear(phone)
        return i18n.t("cancelled", lang)
    if word in ("9", "menu", "help"):
        _onboard_save(phone, "onboard_lang", {"voice_first": voice_first}, lang)
        return _onboard_prompt("welcome_language", lang, voice_first)
    if word in ("0", "back"):
        previous = {
            "onboard_name": "onboard_lang",
            "onboard_role": "onboard_name",
            "onboard_consent": "onboard_role",
            "onboard_skill": "onboard_consent",
            "onboard_group_code": "onboard_skill",
        }.get(step, "onboard_lang")
        keep = {
            "onboard_lang": set(), "onboard_name": {"lang"},
            "onboard_role": {"lang", "name"}, "onboard_consent": {"lang", "name", "role"},
            "onboard_skill": {"lang", "name", "role", "consent"},
            "onboard_group_code": {"lang", "name", "role", "consent", "skill"},
        }[previous]
        data = {k: v for k, v in data.items() if k in keep}
        data["voice_first"] = voice_first
        _onboard_save(phone, previous, data, lang)
        return _onboard_prompt(
            {
                "onboard_lang": "welcome_language",
                "onboard_name": "ask_name",
                "onboard_role": "ask_role",
                "onboard_consent": "consent_buyer" if data.get("role") == "buyer" else "consent_member",
                "onboard_skill": "ask_skill",
            }[previous],
            lang, voice_first,
        )
    if step == "onboard_lang":
        code = None
        if word.isdigit():
            index = int(word) - 1
            code = i18n.LANGUAGE_CODES[index] if 0 <= index < len(i18n.LANGUAGE_CODES) else None
        else:
            code = i18n.LANGS.get(word)
        if code not in i18n.LANGUAGE_CODES:
            if data.get("voice_first"):
                return _onboard_unclear(phone, step, data, lang)
            return i18n.legacy_t("invalid_choice", "en") + "\n" + _onboard_prompt(
                "welcome_language", "en", voice_first
            )
        _onboard_save(phone, "onboard_name", {
            "lang": code, "voice_first": bool(data.get("voice_first")),
        }, code)
        return _onboard_prompt("ask_name", code, voice_first)
    if step == "onboard_name":
        if not text:
            return i18n.legacy_t("invalid_choice", lang) + "\n" + _onboard_prompt(
                "ask_name", lang, voice_first
            )
        data["name"] = text[:40]
        _onboard_save(phone, "onboard_role", data, lang)
        return _onboard_prompt("ask_role", lang, voice_first)
    if step == "onboard_role":
        member_words = {"1", "member", "seller", "worker", "सदस्य", "कामगार", "सदस्य", "সদস্য", "உறுப்பினர்"}
        buyer_words = {"2", "buyer", "खरीदार", "खरेदीदार", "ক্রেতা", "வாங்குபவர்"}
        if word in member_words:
            data["role"] = "seller"
        elif word in buyer_words:
            data["role"] = "buyer"
        else:
            if data.get("voice_first"):
                return _onboard_unclear(phone, step, data, lang)
            return i18n.legacy_t("invalid_choice", lang) + "\n" + _onboard_prompt(
                "ask_role", lang, voice_first
            )
        _onboard_save(phone, "onboard_consent", data, lang)
        return _onboard_prompt(
            "consent_member" if data["role"] == "seller" else "consent_buyer",
            lang, voice_first,
        )
    if step == "onboard_consent":
        consent_intent = voice.detect_intent(word, lang) if data.get("voice_first") else None
        if word in ("2", "no", "nahi", "nahin", "नहीं", "नही", "ಇಲ್ಲ") or consent_intent == "no":
            _onboard_clear(phone)
            return i18n.t("declined_consent", lang)
        if word not in ("1", "yes", "haan", "ha", "हाँ", "हां", "ಹೌದು") and consent_intent != "yes":
            key = "consent_buyer" if data.get("role") == "buyer" else "consent_member"
            if data.get("voice_first"):
                return _onboard_unclear(phone, step, data, lang)
            return i18n.legacy_t("invalid_choice", lang) + "\n" + _onboard_prompt(
                key, lang, voice_first
            )
        data["consent"] = True
        if data.get("role") == "buyer":
            try:
                svc.register_self(phone, data["name"], "buyer", lang=lang)
            except svc.Err as e:
                _onboard_clear(phone)
                return i18n.t("already_registered", lang) if e.code == 409 else i18n.t("unregistered", lang)
            _onboard_clear(phone)
            convo._save(phone, "menu", {})
            return i18n.t("registered_buyer", lang, name=data["name"])
        _onboard_save(phone, "onboard_skill", data, lang)
        return _onboard_prompt("ask_skill", lang, voice_first)
    if step == "onboard_skill":
        spoken_skills = {
            "cutting": {"cutting", "कटाई", "कापणे", "কাটা", "வெட்டுதல்"},
            "stitching": {"stitching", "सिलाई", "शिवणकाम", "সেলাই", "தைத்தல்"},
            "finishing": {"finishing", "फिनिशिंग", "समाप्ती", "ফিনিশিং", "முடித்தல்"},
            "packing": {"packing", "पैकिंग", "पॅकिंग", "প্যাকিং", "பொதி செய்தல்"},
        }
        skill = next((name for name, phrases in spoken_skills.items()
                      if word in phrases), SKILLS.get(word))
        if not skill:
            if data.get("voice_first"):
                return _onboard_unclear(phone, step, data, lang)
            return i18n.legacy_t("invalid_choice", lang) + "\n" + _onboard_prompt(
                "ask_skill", lang, voice_first
            )
        data["skill"] = skill
        _onboard_save(phone, "onboard_group_code", data, lang)
        return i18n.t("ask_group_code", lang)
    if step == "onboard_group_code":
        if not text:
            return i18n.legacy_t("invalid_choice", lang) + "\n" + _onboard_prompt(
                "ask_group_code", lang, voice_first
            )
        try:
            svc.submit_join_request(phone, data["name"], data["skill"], lang, text, consent=True)
        except svc.Err as e:
            if e.code == 409:
                _onboard_clear(phone)
                return i18n.t("already_registered", lang)
            return i18n.t("group_code_invalid", lang)
        _onboard_clear(phone)
        return i18n.t("join_waiting", lang)

def _pending_state(phone):
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        return dict(state.pending_action or {}) if state else {}

def _save_pending(phone, pending):
    with db.S() as s:
        state = s.get(db.ChatState, phone) or db.ChatState(
            phone=phone, history=[], lang="en", updated_at=time.time()
        )
        state.pending_action = pending or None
        state.updated_at = time.time()
        s.merge(state)
        s.commit()

def _pending_prompt(user, items):
    lang = user["lang"]
    lines = [f"{i}. {i18n.t(item['title_key'], lang, **item.get('title_args', {}))}"
             for i, item in enumerate(items, 1)]
    return i18n.t("multiple_actions", lang, items="\n".join(lines))

def _pending_remove(user, phone, item):
    pending = _pending_state(phone)
    items = [entry for entry in pending.get("items", [])
             if not (entry.get("kind") == item.get("kind") and entry.get("id") == item.get("id"))]
    _save_pending(phone, {"type": "actions", "items": items, "selected": None} if items else None)
    return _pending_prompt(user, items) if items else ""

def _pending_action(user, phone, text):
    """Resolve persisted WhatsApp choices before routing a numeric reply to a menu."""
    state = convo._load(phone)
    if state and state.get("step") not in (None, "menu"):
        return None
    pending = _pending_state(phone)
    items = pending.get("items", [])
    if not items:
        return None
    word = (text or "").strip().lower()
    if word in ("9", "menu", "help", "0", "back"):
        return None
    selected = pending.get("selected")
    if selected and selected.get("awaiting") == "reason":
        if not word:
            return i18n.t("ask_pay_problem", user["lang"], order=selected["id"])
        svc.dispute(user, selected["id"], text)
        extra = _pending_remove(user, phone, selected)
        return i18n.t("disputed", user["lang"]) + (("\n" + extra) if extra else "")
    if selected and selected.get("awaiting") == "pieces":
        if not word.isdigit():
            return i18n.t("invalid_choice", user["lang"]) + "\n" + i18n.t("ask_received", user["lang"], order=selected["id"])
        result = svc.signoff(user, selected["id"], int(word))
        delivery = result["delivery"]
        extra = _pending_remove(user, phone, selected)
        return i18n.t("delivery_received", user["lang"], order=selected["id"],
                       received=delivery["delivered"], ordered=delivery["ordered"],
                       status=i18n.status_label(result["status"], user["lang"])) + (("\n" + extra) if extra else "")
    if not word.isdigit():
        return None
    if selected is None and len(items) > 1:
        index = int(word) - 1
        if not 0 <= index < len(items):
            return i18n.t("invalid_choice", user["lang"]) + "\n" + _pending_prompt(user, items)
        selected = dict(items[index])
        pending["selected"] = selected
        _save_pending(phone, pending)
        return i18n.action_text(selected, user["lang"])
    if selected is None:
        selected = items[0]
    choice = int(word)
    kind, oid = selected["kind"], int(selected["id"])
    if kind == "quote":
        if choice == 1:
            svc.accept_quote(user, oid)
            extra = _pending_remove(user, phone, selected)
            return i18n.t("quote_accepted", user["lang"]) + (("\n" + extra) if extra else "")
        if choice == 2:
            group_id = user.get("preferred_group_id") or svc.preferred_group(user)
            delivered = svc.handoff(user, group_id, "The buyer asked to discuss the quote.")
            extra = _pending_remove(user, phone, selected)
            response = i18n.t("talk_requested" if delivered else "talk_unavailable", user["lang"])
            return response + (("\n" + extra) if extra else "")
        if choice == 3:
            response = convo._begin_buyer_request(
                user, phone, str(oid), "cancel"
            )
            extra = _pending_remove(user, phone, selected)
            return response + (("\n" + extra) if extra else "")
        return i18n.t("invalid_choice", user["lang"]) + "\n" + i18n.action_text(selected, user["lang"])
    if kind == "task":
        if choice == 1:
            svc.accept_task(user, oid)
            response = i18n.t("task_accepted", user["lang"], o=oid)
        elif choice == 2:
            svc.decline(user, oid)
            response = i18n.t("declined", user["lang"])
        else:
            return i18n.t("invalid_choice", user["lang"]) + "\n" + i18n.action_text(selected, user["lang"])
        extra = _pending_remove(user, phone, selected)
        return response + (("\n" + extra) if extra else "")
    if kind == "payout":
        if choice == 1:
            result = svc.approve_payout(user, oid)
            extra = _pending_remove(user, phone, selected)
            response = i18n.t("thanks", user["lang"], st=i18n.status_label(result["status"], user["lang"]))
            return response + (("\n" + extra) if extra else "")
        if choice == 2:
            selected["awaiting"] = "reason"
            pending["selected"] = selected
            _save_pending(phone, pending)
            return i18n.t("ask_pay_problem", user["lang"], order=oid)
        return i18n.t("invalid_choice", user["lang"]) + "\n" + i18n.action_text(selected, user["lang"])
    if kind == "delivery":
        if choice == 1:
            selected["awaiting"] = "pieces"
            pending["selected"] = selected
            _save_pending(phone, pending)
            return i18n.t("ask_received", user["lang"], order=oid)
        if choice == 2:
            extra = _pending_remove(user, phone, selected)
            return i18n.t("action_cancelled", user["lang"]) + (("\n" + extra) if extra else "")
    if kind == "join_request":
        if choice in (1, 2):
            result = svc.resolve_join_request(user, oid, choice == 1)
            extra = _pending_remove(user, phone, selected)
            key = "join_request_approved" if result["status"] == "approved" else "join_request_rejected"
            return i18n.t(key, user["lang"], order=oid) + (("\n" + extra) if extra else "")
    if kind in ("leader_order", "leader_risk", "leader_sample"):
        if choice == 1:
            _pending_remove(user, phone, selected)
            return convo._open(user, phone, oid)
        if choice == 2:
            extra = _pending_remove(user, phone, selected)
            return i18n.t("action_cancelled", user["lang"]) + (("\n" + extra) if extra else "")
    if kind == "leader_payout":
        if choice == 1:
            result = svc.approve_payout(user, oid)
            extra = _pending_remove(user, phone, selected)
            return i18n.t("thanks", user["lang"], st=i18n.status_label(result["status"], user["lang"])) + (("\n" + extra) if extra else "")
        if choice == 2:
            extra = _pending_remove(user, phone, selected)
            return i18n.t("action_cancelled", user["lang"]) + (("\n" + extra) if extra else "")
    return None

def handle(sender, text, msg_id=None, media=None):
    media = media or {}
    if msg_id:
        if msg_id in SEEN: return None                       # WhatsApp may redeliver: act once
        SEEN.add(msg_id)
    phone = auth.norm(sender)
    with db.S() as s:
        x = s.scalars(select(db.User).where(db.User.phone == phone, db.User.active == True)).first()  # noqa: E712
        if x:
            x.last_active_at = time.time()
            s.commit()
        u = {"id": x.id, "name": x.name, "role": x.role, "group_id": x.group_id, "preferred_group_id": x.preferred_group_id,
             "phone": x.phone, "lang": x.preferred_language or x.lang or "en",
             "voice_first": bool(x.voice_first)} if x else None
    t = (text or "").strip()
    if not u:
        if svc.pending_join_request(phone):
            with db.S() as s:
                pending = s.scalars(select(db.JoinRequest).where(
                    db.JoinRequest.phone == phone, db.JoinRequest.status == "pending"
                )).first()
            return i18n.t("join_waiting", pending.lang if pending else "en")
        if svc.open_registration():
            try: return _onboard(phone, t, msg_id, media.get("kind") == "voice" or voice_first_for_sender(phone))
            except svc.Err:
                return i18n.t("unregistered", "en")
        return i18n.t("unregistered", "en")
    w = t.lower().split()
    voice_first = bool(u["voice_first"] or media.get("kind") == "voice")
    media["voice_first"] = voice_first
    if _pending_orders_request(t):
        return _pending_orders_reply(u)
    intent = voice.detect_intent(t, u["lang"]) if voice_first else None
    if intent == "again":
        return _repeat_voice_reply(phone, u["lang"])
    if intent == "change_language":
        return i18n.t("welcome_language", u["lang"])
    language_word = " ".join(t.lower().split())
    if voice_first and language_word in i18n.LANGS:
        code = i18n.LANGS[language_word]
        if code in i18n.LANGUAGE_CODES:
            svc.set_lang(u, code)
            return i18n.t("lang_set", code, language=i18n.language_name(code))
    if voice_first:
        digit = voice.spoken_digit(t, u["lang"])
        if digit is not None:
            t, w = digit, [digit]
    st = convo._load(phone)
    idle = (not st) or st.get("step") in (None, "menu")
    can_route_voice = (
        media.get("kind") == "voice"
        and (u["voice_first"] or media.get("voice_confirmed"))
    )
    if (can_route_voice or (voice_first and media.get("kind") != "voice")) and idle and t:
        first_word = w[0] if w else ""
        is_language_command = first_word in ("lang", "language", "bhasha") or language_word in i18n.LANGS
        if not is_language_command and not voice.spoken_digit(t, u["lang"]):
            routed = voice_router.route(
                u, t, media.get("detected_language") or u["lang"]
            )
            if routed:
                return BotMessage(routed.text, voice_text=routed.voice_text)
    if _question_request(t):
        answer = llm.answer_question(
            t,
            u["lang"],
            u["role"],
            _grounded_question_context(u),
        )
        if answer:
            return BotMessage(answer, voice_text=answer)
    if (media.get("kind") == "voice" and not u["voice_first"]
            and not media.get("voice_confirmed")):
        try:
            media["voice_first"] = True
            voice_reply = convo.handle(u, phone, t, w, media)
            if isinstance(voice_reply, convo.VoiceReplay):
                return handle(sender, voice_reply.text, None,
                              {"kind": "voice", "voice_confirmed": True})
            if voice_reply is not None:
                return voice_reply
        except svc.Err as e:
            return f"Not done: {e.msg}"
        except Exception:
            log.exception("voice conversation step failed")
            convo._clear(phone)
            return i18n.t("try_again", u["lang"])
    if u["role"] == "seller":
        pay_reply = _pay_explainer_message(u, phone, t)
        if pay_reply is not None:
            return pay_reply
    if u["role"] == "leader" and w:
        with db.S() as s:
            state = s.get(db.ChatState, phone)
            pending = dict(state.pending_action or {}) if state else {}
        ids = pending.get("ids", []) if pending.get("type") == "join_request" else []
        if ids and w[0] in ("1", "2", "yes", "no", "haan", "हाँ", "हां", "ಹೌದು", "ಸರಿ", "ಇಲ್ಲ"):
            approved = w[0] in ("1", "yes", "haan", "हाँ", "हां", "ಹೌದು", "ಸರಿ")
            result = svc.resolve_join_request(u, ids[0], approved)
            key = "join_request_approved" if result["status"] == "approved" else "join_request_rejected"
            return i18n.t(key, u["lang"], order=ids[0])
    if w and w[0] == "role" and bootstrap.owner_phone() == auth.norm(sender):         # owner only: act as each role from one phone
        try:
            r = svc.switch_owner_role(u, w[1] if len(w) > 1 else "")
            return i18n.t("owner_role_changed", u["lang"], role=r)
        except svc.Err as e: return f"Not done: {e.msg}"
    if (w and w[0] in ("lang", "language", "bhasha", "भाषा")) or (
            len(w) == 1 and w[0] in i18n.LANGUAGE_ALIASES):
        code = i18n.LANGS.get(w[-1]) if len(w) > 0 and w[-1] in i18n.LANGS else None
        if not code: return i18n.t("welcome_language", u["lang"])
        svc.set_lang(u, code)
        return i18n.t("lang_set", code, language=i18n.language_name(code))
    if w and w[0] in ("web", "link", "login"):
        link = svc.issue_magic_link(phone)
        return (f"Your secure sign-in link (valid for {max(1, link['expires_in'] // 60)} minutes):\n{link['url']}"
                if link.get("url") else "If this number is registered, a sign-in link will be sent.")
    if u["role"] == "leader" and w and w[0] == "message":
        if len(w) < 3 or w[1] != "all": return "Send MESSAGE ALL <message>."
        result = svc.leader_broadcast(u, " ".join(t.split()[2:]))
        return f"Message sent to {result['sent']} member(s)."
    if u["role"] == "leader" and w and w[0] == "leaves":
        rows = svc.leader_leave_requests(u)
        return "\n".join(f"#{x['id']} {x['member']}: {', '.join(x['days'])} [{x['status']}]" for x in rows[:8]) or "No leave requests."
    if u["role"] == "leader" and w and w[0] == "leaveapprove":
        if len(w) < 2 or not w[1].isdigit(): raise svc.Err(422, "Send LEAVEAPPROVE <request> [note]")
        result = svc.leader_resolve_leave(u, int(w[1]), "approved", " ".join(t.split()[2:]))
        return f"Leave request #{result['id']} approved."
    try:
        try:
            pending_reply = _pending_action(u, phone, t)
        except svc.Err as e:
            log.warning("pending WhatsApp action failed (code=%s): %s", e.code, e.msg, exc_info=True)
            return i18n.t("try_again", u["lang"])
        if pending_reply is not None: return pending_reply
        r = convo.handle(u, phone, t, w, media)                                   # guided conversation first; typed commands remain the fallback
        if isinstance(r, convo.VoiceReplay):
            return handle(sender, r.text, None, {"kind": "voice", "voice_confirmed": True})
        if r is not None: return r
    except svc.Err as e:
        return f"Not done: {e.msg}"
    except Exception:
        log.exception("guided chatbot step failed")
        convo._clear(phone); return i18n.t("try_again", u["lang"])
    try:
        out = {"buyer": _buyer, "leader": _leader, "seller": _seller}.get(u["role"], lambda *_: "Please use the web dashboard.")(u, t, w, media)
        return out
    except svc.Err as e:
        return f"Not done: {e.msg}"


def language_for_sender(sender):
    phone = auth.norm(sender)
    with db.S() as s:
        user = s.scalars(select(db.User).where(
            db.User.phone == phone, db.User.active == True
        )).first()  # noqa: E712
        if user:
            return user.preferred_language or user.lang or "en"
        state = s.get(db.ChatState, phone)
        if state and (state.step or "").startswith("onboard_"):
            return state.lang or "en"
        return None


def language_choice_pending(sender):
    phone = auth.norm(sender)
    with db.S() as s:
        state = s.get(db.ChatState, phone)
        return bool(
            state and state.step == "onboard_lang"
            and (state.data or {}).get("voice_first")
        )
