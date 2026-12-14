import json, logging, os, httpx

log = logging.getLogger("sakhi")

def send(phone, text):
    """Outbound WhatsApp via Twilio REST. Best effort: never breaks a business action. Recipient must have opted in (sandbox: joined)."""
    sid, tok = os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")
    if not (sid and tok):
        log.error("WhatsApp delivery is not configured: TWILIO_ACCOUNT_SID or TWILIO_AUTH_TOKEN is missing")
        return False
    sender = os.getenv("TWILIO_WHATSAPP_NUMBER", "whatsapp:+14155238886").strip()
    if not sender.startswith("whatsapp:"):
        sender = "whatsapp:" + sender
    try:
        r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", auth=(sid, tok), timeout=15,
                       data={"From": sender, "To": "whatsapp:" + phone, "Body": text})
        if r.status_code < 300:
            return True
        try:
            details = r.json()
            log.error("Twilio WhatsApp delivery failed: status=%s code=%s message=%s",
                      r.status_code, details.get("code"), details.get("message"))
        except Exception:
            log.error("Twilio WhatsApp delivery failed: status=%s response=%s", r.status_code, r.text[:500])
        return False
    except Exception as exc:
        log.error("Twilio WhatsApp delivery request failed: %s", exc)
        return False


def send_template(phone, content_sid, variables):
    """Send an approved WhatsApp Content template; never fall back to free-form text."""
    sid, tok = os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")
    if not (sid and tok and content_sid):
        return False
    try:
        response = httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            auth=(sid, tok), timeout=15,
            data={
                "From": os.getenv("TWILIO_WHATSAPP_NUMBER", "whatsapp:+14155238886"),
                "To": "whatsapp:" + phone,
                "ContentSid": content_sid,
                "ContentVariables": json.dumps(variables, ensure_ascii=False),
            },
        )
        if response.status_code >= 300:
            log.warning("Approved WhatsApp template delivery failed (status=%s)",
                        response.status_code)
            return False
        return True
    except httpx.HTTPError as error:
        log.warning("Approved WhatsApp template delivery failed (%s)",
                    type(error).__name__)
        return False
