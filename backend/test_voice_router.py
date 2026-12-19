import os

import convo
import voice_router


def test_query_phrase_matcher_covers_supported_languages():
    cases = {
        "what are my pending tasks": "pending_work",
        "मेरे कितने काम बाकी हैं": "pending_work",
        "mera pending task kitna hai": "pending_work",
        "माझी कामे बाकी": "pending_work",
        "আমার কাজ বাকি": "pending_work",
        "என் வேலைகள்": "pending_work",
        "how many pending orders": "pending_orders",
        "मेरी कमाई कितनी": "earnings",
        "maine kitne paise kamaye": "earnings",
        "माझी कमाई किती": "earnings",
        "আমার আয়": "earnings",
        "என் வருமானம்": "earnings",
        "payout status": "payment_status",
    }
    for phrase, intent in cases.items():
        matched, _ = voice_router.deterministic_intent(phrase)
        assert matched == intent, (phrase, matched)


def test_rule_based_pending_tasks_need_no_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setattr(voice_router.svc, "tasks", lambda u: [
        {"order_id": 1, "status": "in_production", "done": 1, "units": 4},
        {"order_id": 1, "status": "in_production", "done": 2, "units": 2},
        {"order_id": 2, "status": "closed", "done": 5, "units": 5},
    ])
    seller = {"id": 1, "role": "seller", "group_id": 1, "phone": "whatsapp:+100", "lang": "en"}

    result = voice_router.route(seller, "what are my pending tasks", "en")

    assert result is not None
    assert "1" in result.text
    assert result.intent == "pending_work"


def test_hindi_order_summary_has_short_voice_options():
    u = {"lang": "hi", "role": "buyer"}
    d = {
        "buyer_name": "Test Buyer",
        "order": {
            "product": "Cloth bag",
            "qty": 60,
            "offered_price": 70,
            "deadline_days": 20,
        },
        "unclear": [],
        "evidence": {"source": "voice", "transcript": "60 bags"},
    }

    result = convo._summary(u, d)

    assert "यह ऑर्डर मैंने समझा" in str(result)
    assert "पुष्टि" in result.voice_text
    assert "बदलें" in result.voice_text
    assert "नहीं" in result.voice_text
    assert len(result.voice_text) <= 250
