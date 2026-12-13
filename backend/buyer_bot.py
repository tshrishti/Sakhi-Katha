"""Localized buyer WhatsApp intents and number-safe message rendering."""
import logging
import re
import unicodedata

import i18n
import pay_explainer

log = logging.getLogger("sakhi.buyer_bot")


def detect_intent(text):
    normalized = " ".join(str(text or "").casefold().split())
    catalog = i18n.LANGUAGE_CONFIG.get("buyer_intents", {})
    for intent, by_language in catalog.items():
        phrases = [
            phrase
            for language_phrases in by_language.values()
            for phrase in language_phrases
        ]
        for phrase in sorted(phrases, key=len, reverse=True):
            phrase = " ".join(str(phrase).casefold().split())
            if phrase and re.search(
                    r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", normalized):
                return intent
    return None


def normalize_digits(text):
    return "".join(
        str(unicodedata.decimal(character))
        if character.isdecimal() else character
        for character in str(text or "")
    )


def order_number(text):
    text = normalize_digits(text)
    match = re.search(r"#\s*(\d+)", str(text or ""))
    if not match:
        match = re.search(r"\b(?:order|ऑर्डर|आदेश|অর্ডার|ஆர்டர்)\s+(\d+)\b",
                          str(text or ""), re.IGNORECASE)
    if match:
        return int(match.group(1))
    numbers = re.findall(r"\b\d+\b", str(text or ""))
    return int(numbers[-1]) if numbers else None


def render(key, language, number_values=(), **values):
    message = i18n.t(key, language, **values)
    source_numbers = " ".join(str(value) for value in number_values)
    if source_numbers and not pay_explainer.preserves_number_sequences(
            source_numbers, message):
        log.warning("Buyer message template did not preserve numeric fields (%s)",
                    key)
        fallback_values = {
            "numbers": " ".join(str(value) for value in number_values),
        }
        fallback = i18n.t("buyer_number_fallback", language, **fallback_values)
        if pay_explainer.preserves_number_sequences(source_numbers, fallback):
            return fallback
        raise ValueError("Buyer fallback template did not preserve numeric fields")
    return message


def status_label(status, language):
    labels = i18n.LANGUAGE_CONFIG.get("buyer_status_labels", {})
    code = "hi" if language == "hing" else language
    return labels.get(code, labels.get("en", {})).get(
        status, labels.get("en", {}).get(status, str(status).replace("_", " "))
    )
