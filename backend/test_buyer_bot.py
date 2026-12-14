import time

import pytest

import bot
import buyer_bot
import convo
import db
import engine
import i18n
import llm
import notify
import ratecards
import svc
import voice


BUYER = "+919000000002"
LEADER = "+919000000001"
MEMBER = "+919000000100"
LANGUAGES = ("en", "hi", "mr", "bn", "ta")
ORDER_TEXT = "Namaste didi, 200 bags chahiye, blue colour, Rs 60 each, 20 din mein de dena."


def say(who, text, media=None):
    phone = {"buyer": BUYER, "leader": LEADER, "member": MEMBER}.get(who, who)
    return bot.handle("whatsapp:" + phone, text, None, media)


def create_order(world, phone=BUYER):
    client = world.login(phone)
    group_id = client.get("/api/buyer/groups").json()[0]["id"]
    response = client.post(
        "/api/buyer/orders", json={"group_id": group_id, "text": ORDER_TEXT}
    )
    assert response.status_code == 200
    return response.json()["id"]


def test_buyer_intents_cover_five_languages_and_local_digits():
    phrases = {
        "status": {
            "en": "track my order", "hi": "मेरा ऑर्डर कहाँ",
            "mr": "माझी ऑर्डर कुठे", "bn": "আমার অর্ডার কোথায়",
            "ta": "என் ஆர்டர் எங்கே",
        },
        "quote": {
            "en": "instant quote", "hi": "कीमत बताएं",
            "mr": "किंमत सांगा", "bn": "দাম বলুন",
            "ta": "விலை சொல்லுங்கள்",
        },
        "reorder": {
            "en": "repeat order", "hi": "फिर से ऑर्डर",
            "mr": "पुन्हा ऑर्डर", "bn": "আবার অর্ডার",
            "ta": "மீண்டும் ஆர்டர்",
        },
        "cancel_request": {
            "en": "cancel my order", "hi": "ऑर्डर रद्द करें",
            "mr": "ऑर्डर रद्द करा", "bn": "অর্ডার বাতিল করুন",
            "ta": "ஆர்டரை ரத்து செய்யவும்",
        },
        "change_request": {
            "en": "change my order", "hi": "ऑर्डर में बदलाव",
            "mr": "ऑर्डरमध्ये बदल", "bn": "অর্ডার পরিবর্তন",
            "ta": "ஆர்டரில் மாற்றம்",
        },
        "reminders_off": {
            "en": "stop reminders", "hi": "रिमाइंडर बंद",
            "mr": "स्मरणपत्रे बंद", "bn": "রিমাইন্ডার বন্ধ",
            "ta": "நினைவூட்டலை நிறுத்து",
        },
        "reminders_on": {
            "en": "start reminders", "hi": "रिमाइंडर चालू",
            "mr": "स्मरणपत्रे सुरू", "bn": "রিমাইন্ডার চালু",
            "ta": "நினைவூட்டலை இயக்கு",
        },
    }
    for intent, localized_phrases in phrases.items():
        for language, phrase in localized_phrases.items():
            assert buyer_bot.detect_intent(phrase) == intent, language
    assert buyer_bot.normalize_digits("অর্ডার ১২") == "অর্ডার 12"
    assert buyer_bot.order_number("ஆர்டர் #௧") == 1


def test_spoken_yes_no_again_and_language_change_intents_cover_all_languages():
    phrases = {
        "en": ("yes", "no", "again", "change language"),
        "hi": ("हाँ", "नहीं", "फिर से", "भाषा बदलें"),
        "mr": ("होय", "नाही", "पुन्हा सांगा", "भाषा बदला"),
        "bn": ("হ্যাঁ", "না", "আবার বলুন", "ভাষা বদলান"),
        "ta": ("ஆம்", "இல்லை", "மீண்டும் சொல்லுங்கள்", "மொழியை மாற்று"),
    }
    for language, utterances in phrases.items():
        assert voice.detect_intent(utterances[0], language) == "yes"
        assert voice.detect_intent(utterances[1], language) == "no"
        assert voice.detect_intent(utterances[2], language) == "again"
        assert voice.detect_intent(utterances[3], language) == "change_language"
        assert voice.spoken_digit(voice.number_to_words(2, language), language) == "2"
    assert voice.spoken_language_code("two") == "hi"
    assert voice.spoken_language_code("दोन") == "hi"
    assert voice.spoken_language_code("দুই") == "hi"
    assert voice.spoken_language_code("இரண்டு") == "hi"


def test_spoken_confirmations_and_replay_work_in_all_languages(world):
    phrases = {
        "en": ("yes", "no", "again"),
        "hi": ("हाँ", "नहीं", "फिर से"),
        "mr": ("होय", "नाही", "पुन्हा सांगा"),
        "bn": ("হ্যাঁ", "না", "আবার বলুন"),
        "ta": ("ஆம்", "இல்லை", "மீண்டும் சொல்லுங்கள்"),
    }
    order_id = create_order(world)
    for language, (yes, no, again) in phrases.items():
        with db.S() as session:
            buyer = session.query(db.User).filter_by(phone=BUYER).one()
            buyer.voice_first = True
            buyer.lang = buyer.preferred_language = language
            state = session.get(db.ChatState, BUYER)
            if not state:
                state = db.ChatState(
                    phone=BUYER, history=[], lang=language, updated_at=time.time(),
                )
                session.add(state)
            state.step = "buyer_request_confirm"
            state.data = {"order_id": order_id, "kind": "cancel", "message": ""}
            state.lang = language
            state.updated_at = time.time()
            session.commit()

        with db.S() as session:
            before = session.query(db.BuyerRequest).count()
        denied = bot.handle("whatsapp:" + BUYER, no, None, {"kind": "voice"})
        assert denied
        with db.S() as session:
            assert session.query(db.BuyerRequest).count() == before

        with db.S() as session:
            state = session.get(db.ChatState, BUYER)
            state.step = "buyer_request_confirm"
            state.data = {"order_id": order_id, "kind": "cancel", "message": ""}
            state.updated_at = time.time()
            session.commit()
        bot.handle("whatsapp:" + BUYER, yes, None, {"kind": "voice"})
        with db.S() as session:
            assert session.query(db.BuyerRequest).count() == before + 1

        bot.record_voice_reply(BUYER, "The last spoken reply.")
        replay = bot.handle("whatsapp:" + BUYER, again, None, {"kind": "voice"})
        assert replay == "The last spoken reply."
        assert replay.voice_replay is True
        bot.record_voice_reply(BUYER, replay.voice_text, replay=True)
        assert bot.handle("whatsapp:" + BUYER, again, None, {"kind": "voice"}) == i18n.t(
            "voice_replay_used", language
        )


def test_voice_note_can_answer_an_active_confirmation_without_stored_opt_in(world):
    order_id = create_order(world)
    with db.S() as session:
        buyer = session.query(db.User).filter_by(phone=BUYER).one()
        buyer.voice_first = False
        state = session.get(db.ChatState, BUYER) or db.ChatState(
            phone=BUYER, history=[], lang="en", updated_at=time.time(),
        )
        state.step = "buyer_request_confirm"
        state.data = {"order_id": order_id, "kind": "cancel", "message": ""}
        state.updated_at = time.time()
        session.add(state)
        session.commit()
        before = session.query(db.BuyerRequest).count()

    bot.handle("whatsapp:" + BUYER, "yes", None, {"kind": "voice"})
    with db.S() as session:
        assert session.query(db.BuyerRequest).count() == before + 1


def test_unclear_spoken_confirmation_never_writes_or_defaults_to_yes(
        world, monkeypatch):
    order_id = create_order(world)
    with db.S() as session:
        group_id = session.get(db.Order, order_id).group_id
    handoffs = []
    monkeypatch.setattr(
        svc, "handoff",
        lambda user, target_group, message: handoffs.append(target_group) or 1,
    )
    with db.S() as session:
        buyer = session.query(db.User).filter_by(phone=BUYER).one()
        buyer.voice_first = True
        state = session.get(db.ChatState, BUYER) or db.ChatState(
            phone=BUYER, history=[], lang="en", updated_at=time.time(),
        )
        state.step = "buyer_request_confirm"
        state.data = {"order_id": order_id, "kind": "cancel", "message": ""}
        state.updated_at = time.time()
        session.add(state)
        session.commit()
    with db.S() as session:
        before = session.query(db.BuyerRequest).count()

    first = bot.handle("whatsapp:" + BUYER, "maybe", None, {"kind": "voice"})
    assert first == i18n.t("voice_unclear_once", "en")
    with db.S() as session:
        assert session.query(db.BuyerRequest).count() == before
    second = bot.handle("whatsapp:" + BUYER, "still unclear", None, {"kind": "voice"})
    assert second == i18n.t("voice_escalated", "en")
    assert handoffs == [group_id]
    with db.S() as session:
        assert session.query(db.BuyerRequest).count() == before


def test_buyer_templates_cover_every_locale_and_quote_goldens():
    messages = i18n.LANGUAGE_CONFIG["messages"]
    for key, translations in messages.items():
        if key.startswith("buyer_"):
            assert set(LANGUAGES).issubset(translations), key

    goldens = {
        "en": "Estimated quote for cloth bags: ₹85 per piece, ₹17000 total for 200 pieces. Delivery requested in 20 days. This is an estimate; the group confirms before an order is placed.",
        "hi": "cloth bags की अनुमानित कीमत: ₹85 प्रति पीस, 200 पीस के कुल ₹17000। माँगी गई डिलीवरी 20 दिनों में है। यह अनुमान है; ऑर्डर से पहले समूह पुष्टि करेगा।",
        "mr": "cloth bags ची अंदाजे किंमत: ₹85 प्रति नग, 200 नगांसाठी एकूण ₹17000. मागितलेली डिलिव्हरी 20 दिवसांत. हा अंदाज आहे; ऑर्डरपूर्वी गट पुष्टी करेल.",
        "bn": "cloth bags-এর আনুমানিক দাম: প্রতি পিস ₹85, 200টির মোট ₹17000। ডেলিভারি 20 দিনের মধ্যে চাওয়া হয়েছে। এটি অনুমান; অর্ডারের আগে দল নিশ্চিত করবে।",
        "ta": "cloth bags-க்கான மதிப்பீட்டு விலை: ஒரு பொருளுக்கு ₹85, 200 பொருட்களுக்கு மொத்தம் ₹17000. 20 நாட்களில் டெலிவரி கோரப்பட்டுள்ளது. இது மதிப்பீடு; ஆர்டருக்கு முன் குழு உறுதிப்படுத்தும்.",
    }
    for language, expected in goldens.items():
        actual = buyer_bot.render(
            "buyer_quote_ready", language,
            number_values=["85", "17000", "200", "20"],
            product="cloth bags", quote="85", total="17000",
            quantity=200, days=20,
        )
        assert actual == expected


def test_buyer_template_number_failure_uses_safe_fallback(monkeypatch):
    original = i18n.t

    def translate(key, language, **values):
        if key == "buyer_quote_ready":
            return "Incorrect quote: 99"
        return original(key, language, **values)

    monkeypatch.setattr(buyer_bot.i18n, "t", translate)
    result = buyer_bot.render(
        "buyer_quote_ready", "en", number_values=["85", "17000"],
        product="cloth bags", quote="85", total="17000",
        quantity=200, days=20,
    )
    assert "Numbers: 85 17000" in result


def test_buyer_status_is_own_orders_only_and_other_roles_are_denied(world):
    order_id = create_order(world)
    other_phone = "+919999000001"
    with db.S() as session:
        session.add(db.User(phone=other_phone, name="Other Buyer", role="buyer"))
        session.commit()

    other_status = say(other_phone, f"status #{order_id}")
    assert f"Order #{order_id}" not in other_status
    assert f"Order #{order_id}" in say("buyer", f"status #{order_id}")
    assert f"Order #{order_id}" not in say("leader", f"status #{order_id}")
    assert f"Order #{order_id}" not in say("member", f"status #{order_id}")

    with db.S() as session:
        other = session.query(db.User).filter_by(phone=other_phone).one()
        other_user = {"id": other.id, "role": other.role, "phone": other.phone}
    assert svc.buyer_orders(other_user) == []
    with pytest.raises(svc.Err) as error:
        svc.buyer_reorder_data(other_user, order_id)
    assert error.value.code == 404
    with pytest.raises(svc.Err) as error:
        svc.buyer_orders({"id": 1, "role": "seller"})
    assert error.value.code == 403


def test_reorder_shows_details_and_requires_confirmation(world):
    order_id = create_order(world)
    prompt = say("buyer", f"reorder #{order_id}")
    assert f"#{order_id}" in prompt and "200 pieces" in prompt
    with db.S() as session:
        assert session.query(db.Order).count() == 1

    result = say("buyer", "১")
    assert "Order #2 sent" in result
    with db.S() as session:
        rows = list(session.query(db.Order).order_by(db.Order.id))
        assert len(rows) == 2
        assert rows[1].data["order"]["qty"] == rows[0].data["order"]["qty"]
        assert rows[1].data["order"]["product"] == rows[0].data["order"]["product"]


def test_cancel_is_a_confirmed_leader_request_and_leader_queue_is_group_scoped(world):
    order_id = create_order(world)
    assert "reason" in say("buyer", f"cancel order #{order_id}").lower()
    confirm = say("buyer", "we no longer need it")
    assert "nothing changes" in confirm.lower()
    with db.S() as session:
        assert session.get(db.Order, order_id).status == "submitted"
        assert session.query(db.BuyerRequest).count() == 0

    sent = say("buyer", "1")
    assert "not been applied" in sent.lower()
    with db.S() as session:
        assert session.get(db.Order, order_id).status == "submitted"
        request = session.query(db.BuyerRequest).one()
        assert request.kind == "cancel" and request.status == "pending"

    queue = say("leader", "BUYERREQUESTS")
    assert f"Request #{request.id}" in queue and f"order #{order_id}" in queue
    assert "we no longer need it" in queue

    with db.S() as session:
        group = db.Group(name="Other group")
        session.add(group); session.flush()
        session.add(db.User(
            phone="+919999000002", name="Other Leader", role="leader",
            group_id=group.id,
        ))
        session.commit()
        other_leader = {
            "id": session.query(db.User).filter_by(
                phone="+919999000002"
            ).one().id,
            "role": "leader", "group_id": group.id,
        }
    assert svc.leader_buyer_requests(other_leader) == []


def test_change_request_is_confirmed_and_never_applied_directly(world):
    order_id = create_order(world)
    assert "change" in say("buyer", f"change order #{order_id}").lower()
    confirm = say("buyer", "change delivery date to 25 days")
    assert "nothing changes" in confirm.lower()
    with db.S() as session:
        assert session.get(db.Order, order_id).status == "submitted"
        assert session.query(db.BuyerRequest).count() == 0
    result = say("buyer", "1")
    assert "not been applied" in result.lower()
    with db.S() as session:
        assert session.get(db.Order, order_id).status == "submitted"
        request = session.query(db.BuyerRequest).one()
        assert request.kind == "change"


@pytest.mark.parametrize("reason", ["below_floor", "infeasible", "cannot_evaluate"])
def test_unsafe_or_unknown_quotes_are_sent_for_leader_review(
        world, monkeypatch, reason):
    def extraction(parts, today=None):
        return {
            "order": {"product": "cloth bags", "qty": 200,
                      "deadline_days": 20},
            "unclear": [], "source": "test",
        }

    monkeypatch.setattr(llm, "extract_details", extraction)
    if reason == "below_floor":
        monkeypatch.setattr(engine, "price_check", lambda *args, **kwargs: {
            "suggested_counter": "1", "below_floor": True,
        })
    elif reason == "infeasible":
        monkeypatch.setattr(engine, "allocate", lambda *args, **kwargs: {
            "feasible": False, "issues": ["not enough capacity"],
        })
    else:
        monkeypatch.setattr(
            ratecards, "active",
            lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("unavailable")),
        )

    prompt = say("buyer", "instant quote for 200 cloth bags in 20 days")
    assert "Reply 1" in prompt
    reply = say("buyer", "1")
    assert "group will confirm" in reply.lower()
    assert "₹" not in reply and "floor" not in reply.lower()
    queue = say("leader", "BUYERREQUESTS")
    assert "quote review" in queue.lower()


def test_successful_quote_is_localized_and_does_not_create_an_order(world, monkeypatch):
    monkeypatch.setattr(llm, "extract_details", lambda parts: {
        "order": {"product": "cloth bags", "qty": 200,
                  "deadline_days": 20},
        "unclear": [], "source": "test",
    })
    prompt = say("buyer", "instant quote for 200 cloth bags in 20 days")
    assert "Reply 1" in prompt
    reply = say("buyer", "1")
    assert "Estimated quote" in reply or "अनुमानित कीमत" in reply
    assert "85" in reply and "17000" in reply
    with db.S() as session:
        assert session.query(db.Order).count() == 0
        assert session.query(db.BuyerRequest).count() == 0


def test_quote_voice_input_is_transcript_confirmed_before_processing(world, monkeypatch):
    monkeypatch.setattr(llm, "extract_details", lambda parts: {
        "order": {"product": "cloth bags", "qty": 200,
                  "deadline_days": 20},
        "unclear": [], "source": "test",
    })
    transcript = "instant quote for 200 cloth bags in 20 days"
    first = bot.handle(
        "whatsapp:" + BUYER, transcript, None,
        {"kind": "voice", "voice_confirmed": False},
    )
    assert "I heard" in first
    confirmed = say("buyer", "yes")
    assert "Reply 1" in confirmed
    with db.S() as session:
        assert session.query(db.Order).count() == 0


def test_reminders_are_template_only_deduplicated_and_opt_out(world, monkeypatch):
    order_id = create_order(world)
    monkeypatch.setenv("TWILIO_BUYER_REMINDER_CONTENT_SID_EN", "HX-approved")
    sent = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, sid, variables: sent.append((phone, sid, variables)) or True,
    )
    with db.S() as session:
        order = session.get(db.Order, order_id)
        order.status = "ready_for_delivery"
        order.data = {
            **order.data,
            "delivery": {"ordered": 200, "delivered": 50},
        }
        session.commit()

    svc.run_reminders(now=1_900_000_000)
    svc.run_reminders(now=1_900_000_000)
    assert len(sent) == 1
    assert sent[0][1] == "HX-approved"
    assert sent[0][2]["1"] == str(order_id)
    assert sent[0][2]["4"] == "50" and sent[0][2]["5"] == "200"

    assert "confirm" in say("buyer", "stop reminders").lower()
    assert "off" in say("buyer", "1").lower()
    svc.run_reminders(now=1_900_100_000)
    assert len(sent) == 1
    assert not svc.buyer_reminder_preference({
        "id": world.login(BUYER).get("/api/me").json()["id"],
        "role": "buyer",
    })
