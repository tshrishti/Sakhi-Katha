"""Deterministic member-pay breakdowns and multilingual intent matching."""
import asyncio
import logging
import re
from decimal import Decimal, ROUND_HALF_UP

import i18n

log = logging.getLogger("sakhi.pay_explainer")
CENT = Decimal("0.01")
INTENT_PHRASES = {
    "en": ("why was i paid", "why did i get paid", "why is my pay", "explain my pay", "pay breakdown", "how much did i earn", "my earnings"),
    "hi": ("मुझे इतना कम पैसा क्यों मिला", "मुझे इतना पैसा क्यों मिला", "मेरा भुगतान क्यों", "मेरी कमाई क्यों", "मेरे पैसे का हिसाब", "मेरी कमाई कितनी", "मेरी कमाई", "कमाई कितनी", "मुझे कितनी कमाई"),
    "hing": ("mujhe itna kam paisa kyun mila", "mujhe itna paisa kyun mila", "mera payment kyun", "meri kamai kyun", "mere paise ka hisaab", "meri kamai kitni", "meri kamai", "kitni kamai"),
    "mr": ("मला इतके कमी पैसे का मिळाले", "मला एवढे पैसे का मिळाले", "माझे पैसे का कमी", "माझ्या पगाराचा हिशोब", "माझी कमाई किती", "माझी कमाई"),
    "bn": ("আমি এত কম টাকা পেলাম কেন", "আমাকে এত কম টাকা দেওয়া হলো কেন", "আমার পারিশ্রমিক কেন কম", "আমার টাকার হিসাব", "আমার কত টাকা আয়", "আমার আয়"),
    "ta": ("எனக்கு ஏன் இவ்வளவு குறைவான பணம் கிடைத்தது", "எனக்கு ஏன் குறைவாக பணம் கொடுத்தார்கள்", "என் சம்பளம் ஏன் குறைவு", "என் பணக் கணக்கு", "என் வருமானம் எவ்வளவு", "என் வருமானம்"),
}
ORDER_PATTERNS = (
    re.compile(r"(?:\border\b|ऑर्डर|ಆರ್ಡರ್|অর্ডার|ஆர்டர்)\s*#?\s*(\d+)", re.I),
    re.compile(r"#\s*(\d+)"),
)


def money(value):
    return Decimal(str(value or "0")).quantize(CENT, rounding=ROUND_HALF_UP)


def detect_intent(text):
    normalized = " ".join(str(text or "").strip().lower().split())
    if not normalized:
        return False
    return any(phrase in normalized for phrases in INTENT_PHRASES.values() for phrase in phrases)


def requested_order_id(text):
    normalized = str(text or "")
    for pattern in ORDER_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return int(match.group(1))
    return None


def requested_period(text):
    match = re.search(r"\b(20\d{2})[-/](0?[1-9]|1[0-2])\b", str(text or ""))
    if not match:
        return None
    return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"


def digit_sequences(text):
    return re.findall(r"\d+", str(text or ""))


def preserves_number_sequences(source, translated):
    remaining = digit_sequences(translated)
    for number in digit_sequences(source):
        if number not in remaining:
            return False
        remaining.remove(number)
    return True


def _text_for(line, lang, **values):
    return i18n.t(line, lang, **values)


def build_order_breakdown(order, member_id, adjustments=(), approvers=()):
    data = order["data"]
    payout = data.get("payout")
    if not payout:
        return None

    tasks, quality_rejections = [], []
    gross = Decimal("0")
    pending = Decimal("0")
    for line in payout.get("lines", []):
        if int(line.get("member", -1)) != int(member_id):
            continue
        accepted = max(0, int(line.get("accepted", 0)))
        rework = max(0, int(line.get("pending", 0)))
        rate = money(line.get("rate", 0))
        earned = money(Decimal(accepted) * rate)
        pending_amount = money(Decimal(rework) * rate)
        gross += earned
        pending += pending_amount
        tasks.append({
            "stage": str(line.get("stage") or "task"),
            "pieces": accepted + rework,
            "accepted": accepted,
            "rework": rework,
            "rate": rate,
            "earned": earned,
            "pending_amount": pending_amount,
        })

    if not tasks:
        return None
    for record in data.get("quality", []):
        if int(record.get("member", -1)) != int(member_id) or record.get("status") != "rework":
            continue
        quality_rejections.append({
            "stage": str(record.get("stage") or "task"),
            "pieces": max(0, int(record.get("rework", 0))),
            "reason": str(record.get("reason") or ""),
            "decided_by": record.get("decided_by"),
            "source_language": record.get("source_language"),
        })

    advance = Decimal("0")
    deductions = Decimal("0")
    adjustment_rows = []
    for adjustment in adjustments:
        amount = money(adjustment["amount"])
        kind = adjustment["kind"]
        if kind == "advance":
            advance += amount
        elif kind == "deduction":
            deductions += amount
        else:
            continue
        adjustment_rows.append({
            "kind": kind, "amount": amount, "reason": str(adjustment.get("reason") or ""),
            "source_language": adjustment.get("source_language"),
        })

    approval = data.get("approvals") or {}
    member_approvals = set(approval.get("members") or [])
    assigned_members = {
        int(line["member"]) for line in payout.get("lines", [])
        if line.get("member") is not None
    }
    approver_names = []
    for approver in approvers:
        if approver.get("actor_role") == "leader" and approval.get("leader"):
            approver_names.append(str(approver["name"]))
        elif approver.get("actor_role") == "seller" and int(approver["id"]) in member_approvals:
            approver_names.append(str(approver["name"]))

    if order["status"] == "payout_pending":
        approval_status = "pending"
    elif order["status"] in ("settled", "ready_for_delivery", "dispatched",
                              "partially_delivered", "closed"):
        approval_status = "approved"
    else:
        approval_status = "pending"
    if approval.get("leader") and len(member_approvals & assigned_members) >= len(assigned_members):
        approval_status = "approved"

    return {
        "order_id": int(order["id"]),
        "status": order["status"],
        "payout_at": order.get("payout_at"),
        "tasks": tasks,
        "quality_rejections": quality_rejections,
        "adjustments": adjustment_rows,
        "gross": money(gross),
        "pending": money(pending),
        "advances": money(advance),
        "deductions": money(deductions),
        "net": money(gross - advance - deductions),
        "approval_status": approval_status,
        "approved_by": list(dict.fromkeys(approver_names)),
    }


def build_period_breakdown(period, order_breakdowns):
    if not order_breakdowns:
        return None
    all_tasks = [task for order in order_breakdowns for task in order["tasks"]]
    all_rejections = [row for order in order_breakdowns for row in order["quality_rejections"]]
    all_adjustments = [row for order in order_breakdowns for row in order["adjustments"]]
    return {
        "period": period,
        "orders": [order["order_id"] for order in order_breakdowns],
        "tasks": all_tasks,
        "quality_rejections": all_rejections,
        "adjustments": all_adjustments,
        "gross": money(sum((order["gross"] for order in order_breakdowns), Decimal("0"))),
        "pending": money(sum((order["pending"] for order in order_breakdowns), Decimal("0"))),
        "advances": money(sum((order["advances"] for order in order_breakdowns), Decimal("0"))),
        "deductions": money(sum((order["deductions"] for order in order_breakdowns), Decimal("0"))),
        "net": money(sum((order["net"] for order in order_breakdowns), Decimal("0"))),
        "approval_status": "pending" if any(
            order["approval_status"] == "pending" for order in order_breakdowns
        ) else "approved",
        "approved_by": list(dict.fromkeys(
            name for order in order_breakdowns for name in order["approved_by"]
        )),
    }


def render_breakdown(breakdown, language, translated_reasons=None):
    translated_reasons = translated_reasons or {}
    tasks = [
        _text_for("pay_task_line", language, stage=i18n.stage(task["stage"], language),
                  accepted=task["accepted"], pieces=task["pieces"], rate=task["rate"],
                  earned=task["earned"], rework=task["rework"],
                  pending=task["pending_amount"])
        for task in breakdown["tasks"]
    ]
    rejections = [
        _text_for("pay_rejection_line", language, stage=i18n.stage(row["stage"], language),
                  pieces=row["pieces"],
                  reason=translated_reasons.get(("quality", index), row["reason"]) or "-")
        for index, row in enumerate(breakdown["quality_rejections"])
    ]
    adjustments = [
        _text_for("pay_adjustment_line", language,
                  kind=i18n.t("pay_advance" if row["kind"] == "advance" else "pay_deduction", language),
                  amount=row["amount"],
                  reason=translated_reasons.get(("adjustment", index), row["reason"]) or "-")
        for index, row in enumerate(breakdown["adjustments"])
    ]
    approvers = ", ".join(breakdown["approved_by"]) or i18n.t("pay_no_approver", language)
    approval = i18n.t(
        "pay_approval_pending" if breakdown["approval_status"] == "pending" else "pay_approval_approved",
        language, approvers=approvers,
    )
    reason = (
        i18n.t("pay_main_deduction", language,
               reason=adjustments[0] if adjustments else "")
        if adjustments else
        i18n.t("pay_main_rejection", language,
               reason=rejections[0] if rejections else "")
        if rejections else i18n.t("pay_main_none", language)
    )
    message = i18n.t(
        "pay_breakdown", language,
        period=breakdown["period"],
        orders=", ".join(f"#{oid}" for oid in breakdown["orders"]),
        tasks="\n".join(tasks) or i18n.t("pay_no_tasks", language),
        rejections="\n".join(rejections) or i18n.t("pay_no_rejections", language),
        adjustments="\n".join(adjustments) or i18n.t("pay_no_adjustments", language),
        gross=breakdown["gross"], pending=breakdown["pending"],
        deductions=breakdown["deductions"], advances=breakdown["advances"],
        net=breakdown["net"], approval=approval,
    )
    voice = i18n.t(
        "pay_voice_summary", language,
        net=breakdown["net"], reason=reason,
        deductions=breakdown["deductions"],
    )
    choices = i18n.t("pay_other_periods", language, choices=breakdown.get("other_periods") or "-")
    actions = i18n.t("pay_explainer_actions", language)
    return f"{message}\n{choices}\n{actions}", voice


def translate_reason(source, source_language, target_language):
    source = str(source or "")
    if not source or not source_language or source_language == target_language:
        return source
    import language_service

    try:
        translated = asyncio.run(
            language_service.service.translate(source, source_language, target_language)
        )
    except (RuntimeError, ValueError, TimeoutError) as error:
        log.warning("pay reason translation unavailable (%s)", type(error).__name__)
        return source
    if translated and preserves_number_sequences(source, translated):
        return translated
    if translated:
        log.warning("pay reason translation dropped a number; using original text")
    return source


def translated_reasons(breakdown, target_language):
    translated = {}
    for kind, key in (("quality", "quality_rejections"), ("adjustment", "adjustments")):
        for index, row in enumerate(breakdown[key]):
            translated[(kind, index)] = translate_reason(
                row.get("reason"), row.get("source_language"), target_language
            )
    return translated
