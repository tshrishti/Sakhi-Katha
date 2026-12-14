import json, logging, os, httpx

log = logging.getLogger("sakhi.notify")


async def send_voice_reply(phone, media_url):
    sid, token = os.getenv("TWILIO_ACCOUNT_SID", "").strip(), os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    if not sid or not token:
        log.warning("Voice reply media send unavailable (Twilio credentials missing)")
        return False
    recipient = str(phone).replace("whatsapp:", "")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                auth=(sid, token),
                data={
                    "From": os.getenv("TWILIO_WHATSAPP_NUMBER", "whatsapp:+14155238886"),
                    "To": "whatsapp:" + recipient,
                    "MediaUrl": media_url,
                },
            )
        if response.status_code >= 300:
            log.warning("Voice reply media send failed (status=%s)", response.status_code)
            return False
        return True
    except httpx.HTTPError as error:
        log.warning("Voice reply media send failed (%s)", type(error).__name__)
        return False


def send(phone, text):
    """Outbound WhatsApp via Twilio REST. Best effort: never breaks a business action. Recipient must have opted in (sandbox: joined)."""
    sid, tok = os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN")
    if not (sid and tok): return False
    try:
        r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", auth=(sid, tok), timeout=15,
                       data={"From": os.getenv("TWILIO_WHATSAPP_NUMBER", "whatsapp:+14155238886"), "To": "whatsapp:" + phone, "Body": text})
        return r.status_code < 300
    except Exception:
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
