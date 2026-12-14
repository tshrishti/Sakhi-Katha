import os
import time
from decimal import Decimal

import pytest
from sqlalchemy import select

import bot
import db
import i18n
import language_service
import pay_explainer
import svc
import voice


def _order(member_id, oid=1, status="payout_pending", accepted=2, pending=1,
           rate=10, payout_at=None, reason="seam loose", decided_by=None):
    now = time.time() if payout_at is None else payout_at
    data = {
        "order": {"qty": accepted + pending, "product": "Cloth bag"},
        "payout_at": now,
        "plan": {"assignments": [{"member": member_id, "stage": "stitching",
                                   "units": accepted + pending, "rate": rate}]},
        "payout": {"lines": [{
            "member": member_id, "name": "Member", "stage": "stitching",
            "accepted": accepted, "pending": pending, "rate": rate,
        }]},
        "quality": ([{
            "member": member_id, "stage": "stitching", "status": "rework",
            "rework": pending, "reason": reason, "decided_by": decided_by,
        }] if pending else []),
        "approvals": {"leader": False, "members": []},
    }
    return db.Order(id=oid, group_id=1, buyer_id=2, status=status, created=now, data=data)


def test_explainer_handles_zero_pieces_and_no_division_by_zero():
    result = pay_explainer.build_order_breakdown(
        {"id": 1, "status": "payout_pending", "payout_at": 1,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 0, "pending": 0,
                                          "rate": 12, "stage": "cutting"}]},
                  "approvals": {}, "quality": []}},
        7,
    )
    assert result["gross"] == Decimal("0.00")
    assert result["pending"] == Decimal("0.00")
    assert result["net"] == Decimal("0.00")
    assert result["tasks"][0]["pieces"] == 0


def test_explainer_shows_all_pieces_rejected_as_rework():
    result = pay_explainer.build_order_breakdown(
        {"id": 1, "status": "payout_pending", "payout_at": 1,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 0, "pending": 3,
                                          "rate": 12, "stage": "cutting"}]},
                  "approvals": {}, "quality": [{"member": 7, "stage": "cutting",
                      "status": "rework", "rework": 3, "reason": "stitching open"}]}},
        7,
    )
    assert result["gross"] == Decimal("0.00")
    assert result["pending"] == Decimal("36.00")
    assert result["quality_rejections"][0]["reason"] == "stitching open"


def test_deductions_larger_than_earnings_are_not_clamped():
    result = pay_explainer.build_order_breakdown(
        {"id": 1, "status": "settled", "payout_at": 1,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 2, "pending": 0,
                                          "rate": 10, "stage": "cutting"}]},
                  "approvals": {"leader": True, "members": []}, "quality": []}},
        7, [{"kind": "deduction", "amount": "35.00", "reason": "material advance"}],
    )
    assert result["gross"] == Decimal("20.00")
    assert result["deductions"] == Decimal("35.00")
    assert result["net"] == Decimal("-15.00")


def test_pending_payout_records_status_and_approver_names():
    result = pay_explainer.build_order_breakdown(
        {"id": 1, "status": "payout_pending", "payout_at": 1,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 2, "pending": 0,
                                          "rate": 10, "stage": "cutting"}]},
                  "approvals": {"leader": True, "members": []}, "quality": []}},
        7, approvers=[{"id": 11, "name": "Leader A", "actor_role": "leader"}],
    )
    assert result["approval_status"] == "pending"
    assert result["approved_by"] == ["Leader A"]


def test_no_payout_is_reported_without_inventing_a_zero_payment():
    assert pay_explainer.build_order_breakdown(
        {"id": 1, "status": "in_production", "data": {}}, 7
    ) is None


def test_period_aggregation_combines_multiple_orders():
    first = pay_explainer.build_order_breakdown(
        {"id": 1, "status": "settled", "payout_at": 1,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 2, "pending": 0,
                                          "rate": 10, "stage": "cutting"}]},
                  "approvals": {"leader": True, "members": []}, "quality": []}}, 7,
    )
    second = pay_explainer.build_order_breakdown(
        {"id": 2, "status": "settled", "payout_at": 2,
         "data": {"payout": {"lines": [{"member": 7, "accepted": 3, "pending": 0,
                                          "rate": 10, "stage": "packing"}]},
                  "approvals": {"leader": True, "members": []}, "quality": []}}, 7,
    )
    result = pay_explainer.build_period_breakdown("2026-12", [first, second])
    assert result["orders"] == [1, 2]
    assert len(result["tasks"]) == 2
    assert result["gross"] == Decimal("50.00")


@pytest.mark.parametrize("language,question", [
    ("en", "Why was I paid this?"),
    ("hi", "मुझे इतना कम पैसा क्यों मिला?"),
    ("hing", "mujhe itna kam paisa kyun mila?"),
    ("mr", "मला इतके कमी पैसे का मिळाले?"),
    ("bn", "আমি এত কম টাকা পেলাম কেন?"),
    ("ta", "எனக்கு ஏன் இவ்வளவு குறைவான பணம் கிடைத்தது?"),
])
def test_pay_explainer_intent_is_detected_in_supported_languages(language, question):
    assert language in i18n.LANGUAGE_CODES + ["hing"]
    assert pay_explainer.detect_intent(question)


def test_hinglish_input_uses_hindi_pay_templates():
    assert i18n.t("pay_no_payout", "hing") == i18n.t("pay_no_payout", "hi")


def test_expired_pay_audio_is_purged_from_tts_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_TTS_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("VOICE_TTS_CACHE_TTL_SECONDS", "60")
    expired = tmp_path / "expired.ogg"
    fresh = tmp_path / "fresh.ogg"
    expired.touch()
    fresh.touch()
    old_time = time.time() - 61
    os.utime(expired, (old_time, old_time))

    voice.purge_tts_cache()

    assert not expired.exists()
    assert fresh.exists()


def test_number_sequences_are_preserved_exactly():
    assert pay_explainer.preserves_number_sequences("Order 12: ₹450.50", "অর্ডার 12: ₹450.50")
    assert not pay_explainer.preserves_number_sequences("Order 12: ₹450", "অর্ডার 12: ₹400")


@pytest.mark.parametrize("translated", ["काम 45 पीस", "काम 4 पीस"])
def test_translation_that_drops_or_changes_a_number_falls_back_to_original(monkeypatch, translated):
    async def fake_translate(text, source, target):
        return translated

    monkeypatch.setattr(language_service.service, "translate", fake_translate)
    original = "Order 45 has 4 rejected pieces"
    assert pay_explainer.translate_reason(original, "en", "hi") == original


def test_successful_translation_changes_only_free_text_and_keeps_numbers(monkeypatch):
    async def fake_translate(text, source, target):
        return "ऑर्डर 45 में 4 पीस दोबारा करें"

    monkeypatch.setattr(language_service.service, "translate", fake_translate)
    assert pay_explainer.translate_reason("Order 45: 4 pieces", "en", "hi") == (
        "ऑर्डर 45 में 4 पीस दोबारा करें"
    )


def _golden_breakdown():
    return {
        "period": "2026-12", "orders": [12],
        "tasks": [{"stage": "stitching", "pieces": 2, "accepted": 1,
                   "rework": 1, "rate": Decimal("10.00"), "earned": Decimal("10.00"),
                   "pending_amount": Decimal("10.00")}],
        "quality_rejections": [{"stage": "stitching", "pieces": 1, "reason": "loose seam"}],
        "adjustments": [{"kind": "deduction", "amount": Decimal("2.00"), "reason": "thread"}],
        "gross": Decimal("10.00"), "pending": Decimal("10.00"),
        "deductions": Decimal("2.00"), "advances": Decimal("0.00"),
        "net": Decimal("8.00"), "approval_status": "pending", "approved_by": [],
        "other_periods": "-",
    }


@pytest.mark.parametrize("language", ["en", "hi", "mr", "bn", "ta"])
def test_pay_breakdown_template_golden_for_each_language(language):
    result, voice = pay_explainer.render_breakdown(
        _golden_breakdown(), language,
        {("quality", 0): "loose seam", ("adjustment", 0): "thread"},
    )
    assert "2026-12" in result and "₹10.00" in result and "₹8.00" in result
    assert "1." in result and "2." in result
    assert voice and "₹8.00" in voice and "₹2.00" in voice
    if language == "en":
        assert "Accepted pay: ₹10.00" in result
        assert "stitching: 1/2 accepted" in result
        assert "Reason: loose seam" in result and "Deduction: ₹2.00. Reason: thread" in result
        assert "Approval is still pending" in result
        assert "Your net pay is ₹8.00" in voice
    elif language == "hi":
        assert "स्वीकृत काम का भुगतान: ₹10.00" in result
        assert "सिलाई" in result and "भुगतान की मंज़ूरी बाकी" in result
        assert "कारण: loose seam" in result and "कटौती: ₹2.00। कारण: thread" in result
        assert "आपका बाकी भुगतान ₹8.00 है" in voice
    elif language == "mr":
        assert "मान्य कामाचे पैसे: ₹10.00" in result
        assert "शिवणकाम" in result and "वेतनाची मंजुरी बाकी" in result
        assert "कारण: loose seam" in result and "कपात: ₹2.00. कारण: thread" in result
        assert "तुमची बाकी रक्कम ₹8.00 आहे" in voice
    elif language == "bn":
        assert "গৃহীত কাজের টাকা: ₹10.00" in result
        assert "সেলাই" in result and "অনুমোদন এখনও বাকি" in result
        assert "কারণ: loose seam" in result and "কর্তন: ₹2.00। কারণ: thread" in result
        assert "আপনার বাকি টাকা ₹8.00" in voice
    else:
        assert "ஏற்றுக்கொண்ட வேலைக்கான தொகை: ₹10.00" in result
        assert "தையல்" in result and "ஒப்புதல் இன்னும் நிலுவையில்" in result
        assert "காரணம்: loose seam" in result and "கழிவு: ₹2.00. காரணம்: thread" in result
        assert "உங்கள் மீதித் தொகை ₹8.00" in voice


def _add_db_order(group_id, buyer_id, member_id, order_id, status, timestamp,
                  accepted=2, pending=0, rate=10, approved=False, reason=""):
    order = _order(member_id, oid=order_id, status=status, accepted=accepted,
                   pending=pending, rate=rate, payout_at=timestamp,
                   reason=reason)
    order.group_id, order.buyer_id, order.created = group_id, buyer_id, timestamp
    if approved:
        order.data["approvals"] = {"leader": True, "members": [member_id]}
    with db.S() as session:
        session.add(order)
        session.flush()
        order_id = order.id
        session.commit()
        return order_id


def _user_by_phone(phone):
    with db.S() as session:
        user = session.scalars(select(db.User).where(db.User.phone == phone)).one()
        return {"id": user.id, "role": user.role, "group_id": user.group_id,
                "phone": user.phone, "name": user.name,
                "lang": user.preferred_language or user.lang or "en"}


def test_member_and_leader_scope_and_buyer_denial(world):
    member = _user_by_phone("+919000000100")
    other_member = _user_by_phone("+919000000101")
    leader = _user_by_phone("+919000000001")
    buyer = _user_by_phone("+919000000002")
    _add_db_order(member["group_id"], buyer["id"], member["id"], 51, "settled",
                  time.time(), approved=True)
    _add_db_order(other_member["group_id"], buyer["id"], other_member["id"], 52,
                  "settled", time.time(), accepted=1, rate=3, approved=True)

    assert svc.member_pay_explanation(member)["status"] == "ok"
    with pytest.raises(svc.Err) as err:
        svc.member_pay_explanation(member, member_id=other_member["id"])
    assert err.value.code == 403
    assert svc.member_pay_explanation(leader, member_id=member["id"])["status"] == "ok"
    leader_client = world.login(leader["phone"])
    assert leader_client.get(
        f"/api/leader/members/{member['id']}/pay-explanation"
    ).status_code == 200
    with pytest.raises(svc.Err) as err:
        svc.member_pay_explanation(buyer, member_id=member["id"])
    assert err.value.code == 403
    reply = bot.handle("whatsapp:" + other_member["phone"], "Why was I paid this?")
    assert "₹3.00" in reply and "₹20.00" not in reply

    with db.S() as session:
        outside = db.Group(name="Outside")
        session.add(outside); session.flush()
        outsider = db.User(phone="+919999999999", name="Outside member", role="seller",
                           group_id=outside.id)
        session.add(outsider); session.flush()
        outsider_id = outsider.id
        outside_id = outside.id
        outsider_group = db.Group(name="Second SHG")
        session.add(outsider_group); session.flush()
        foreign_member = db.User(phone="+919999999998", name="Foreign member",
                                 role="seller", group_id=outsider_group.id)
        session.add(foreign_member); session.commit()
        foreign_id = foreign_member.id
    with pytest.raises(svc.Err) as err:
        svc.member_pay_explanation(leader, member_id=foreign_id)
    assert err.value.code == 404
    assert leader_client.get(
        f"/api/leader/members/{foreign_id}/pay-explanation"
    ).status_code == 404


def test_buyer_phone_cannot_use_seller_endpoint(world):
    client = world.login("+919000000002")
    assert client.get("/api/seller/pay-explanation").status_code == 403


def test_latest_month_includes_multiple_orders_and_lists_other_periods(world):
    member = _user_by_phone("+919000000100")
    buyer = _user_by_phone("+919000000002")
    base = time.time()
    _add_db_order(member["group_id"], buyer["id"], member["id"], 61, "settled",
                  base - 86400, accepted=2, rate=10, approved=True)
    _add_db_order(member["group_id"], buyer["id"], member["id"], 62, "settled",
                  base - 3600, accepted=3, rate=10, approved=True)
    result = svc.member_pay_explanation(member)
    assert len(result["breakdown"]["orders"]) == 2
    assert result["breakdown"]["gross"] == Decimal("50.00")
    assert "Order #61" in result["message"] or "#61" in result["message"]


def test_period_adjustment_is_counted_once_across_multiple_orders(world):
    member = _user_by_phone("+919000000100")
    leader = _user_by_phone("+919000000001")
    buyer = _user_by_phone("+919000000002")
    base = time.time()
    _add_db_order(member["group_id"], buyer["id"], member["id"], 63, "settled",
                  base - 86400, accepted=2, rate=10, approved=True)
    _add_db_order(member["group_id"], buyer["id"], member["id"], 64, "settled",
                  base - 3600, accepted=3, rate=10, approved=True)
    period = svc._period_for_timestamp(base)
    svc.record_member_pay_adjustment(
        leader, member["id"], "deduction", "5.00", "Shared supplies", period=period
    )

    result = svc.member_pay_explanation(member, period=period)
    assert result["breakdown"]["gross"] == Decimal("50.00")
    assert result["breakdown"]["deductions"] == Decimal("5.00")
    assert result["breakdown"]["net"] == Decimal("45.00")
    assert len(result["breakdown"]["adjustments"]) == 1


def test_leader_adjustments_are_audited_and_included_in_breakdown(world):
    member = _user_by_phone("+919000000100")
    leader = _user_by_phone("+919000000001")
    buyer = _user_by_phone("+919000000002")
    now = time.time()
    oid = _add_db_order(member["group_id"], buyer["id"], member["id"], 71,
                        "payout_pending", now, accepted=2, rate=10)
    result = world.login(leader["phone"]).post(
        f"/api/leader/members/{member['id']}/pay-adjustments",
        json={"kind": "deduction", "amount": "25.00",
              "reason": "Shared material cost", "order_id": oid},
    )
    assert result.status_code == 200 and result.json()["amount"] == "25.00"
    breakdown = svc.member_pay_explanation(member, order_id=oid)["breakdown"]
    assert breakdown["gross"] == Decimal("20.00")
    assert breakdown["deductions"] == Decimal("25.00")
    assert breakdown["net"] == Decimal("-5.00")
    assert svc.LED.verify()["valid"]


@pytest.mark.parametrize("language,question", [
    ("en", "why was I paid this?"),
    ("hi", "मुझे इतना कम पैसा क्यों मिला?"),
    ("mr", "मला इतके कमी पैसे का मिळाले?"),
    ("bn", "আমি এত কম টাকা পেলাম কেন?"),
    ("ta", "எனக்கு ஏன் இவ்வளவு குறைவான பணம் கிடைத்தது?"),
])
def test_whatsapp_intent_routes_member_to_own_explainer(world, language, question):
    member = _user_by_phone("+919000000100")
    svc.set_lang(member, language)
    reply = bot.handle("whatsapp:" + member["phone"], question)
    assert i18n.t("pay_no_payout", language) in reply
