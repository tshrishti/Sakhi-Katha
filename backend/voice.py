"""Short-lived Twilio voice processing and signed WhatsApp TTS media."""
import asyncio
import hashlib
import hmac
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx

import auth
import i18n
import language_service

log = logging.getLogger("sakhi.voice")
MAX_AUDIO_BYTES = int(os.getenv("VOICE_MAX_UPLOAD_BYTES", "12000000"))
MAX_TTS_CHARS = 350
ALLOWED_MEDIA_HOSTS = {"api.twilio.com", "media.twiliocdn.com"}
_rate_lock = threading.Lock()
_voice_requests = defaultdict(deque)


def allow_voice_request(sender):
    now = time.monotonic()
    limit = max(1, int(os.getenv("VOICE_RATE_LIMIT_PER_MINUTE", "10")))
    key = hmac.new(auth.SECRET.encode(), auth.norm(sender).encode(), hashlib.sha256).hexdigest()
    with _rate_lock:
        timestamps = _voice_requests[key]
        while timestamps and now - timestamps[0] >= 60:
            timestamps.popleft()
        if len(timestamps) >= limit:
            return False
        timestamps.append(now)
        if len(_voice_requests) > 10000:
            for old_key in list(_voice_requests):
                if not _voice_requests[old_key] or now - _voice_requests[old_key][-1] >= 60:
                    _voice_requests.pop(old_key, None)
    return True


def _twilio_credentials():
    sid, token = os.getenv("TWILIO_ACCOUNT_SID", "").strip(), os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    return (sid, token) if sid and token else None


def _valid_twilio_url(url):
    parsed = urlsplit(str(url or ""))
    hostname = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (
        hostname in ALLOWED_MEDIA_HOSTS
        or hostname.endswith(".api.twilio.com")
        or hostname.endswith(".twiliocdn.com")
    )


async def _download_twilio_media(url, content_type):
    credentials = _twilio_credentials()
    if not credentials or not _valid_twilio_url(url):
        return None
    timeout = float(os.getenv("VOICE_EXTERNAL_TIMEOUT_SECONDS", "20"))
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), follow_redirects=True) as client:
            async with client.stream("GET", url, auth=credentials) as response:
                response.raise_for_status()
                if not _valid_twilio_url(str(response.url)):
                    return None
                size = int(response.headers.get("content-length", "0") or "0")
                if size > MAX_AUDIO_BYTES:
                    return None
                chunks, total = [], 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_AUDIO_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks), content_type
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Twilio voice download failed (%s)", type(error).__name__)
        return None


def _convert_to_wav(audio, content_type):
    mime = (content_type or "").lower()
    suffix = ".ogg" if "ogg" in mime else ".mp3" if "mpeg" in mime or "mp3" in mime else ".m4a" if "mp4" in mime or "m4a" in mime else ".audio"
    with tempfile.TemporaryDirectory(prefix="sakhi-voice-") as directory:
        source = Path(directory) / ("source" + suffix)
        target = Path(directory) / "asr.wav"
        source.write_bytes(audio)
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(source), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(target)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20,
        )
        return target.read_bytes()


async def transcribe_with_confidence(media_url, content_type, language="en"):
    downloaded = await _download_twilio_media(media_url, content_type)
    if not downloaded:
        return None
    try:
        wav = await asyncio.to_thread(_convert_to_wav, downloaded[0], downloaded[1])
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("Voice conversion failed (%s)", type(error).__name__)
        return None
    return await language_service.service.asr(wav, language, "wav")


async def transcribe(media_url, content_type, language="en"):
    """Compatibility wrapper used by callers that only need the recognized text."""
    result = await transcribe_with_confidence(media_url, content_type, language)
    return result.text if result else None


async def transcribe_language_choice(media_url, content_type):
    downloaded = await _download_twilio_media(media_url, content_type)
    if not downloaded:
        return None
    try:
        wav = await asyncio.to_thread(_convert_to_wav, downloaded[0], downloaded[1])
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("Voice conversion failed (%s)", type(error).__name__)
        return None

    best = None
    for language in i18n.LANGUAGE_CODES:
        result = await language_service.service.asr(wav, language, "wav")
        if not result or not result.text:
            continue
        if spoken_language_code(result.text):
            return result
        if best is None or (
                result.confidence is not None
                and (best.confidence is None or result.confidence > best.confidence)):
            best = result
    return best


async def delete_twilio_media(media_url):
    credentials = _twilio_credentials()
    if not credentials or not _valid_twilio_url(media_url):
        return False
    parsed = urlsplit(media_url)
    path = parsed.path if parsed.path.endswith(".json") else parsed.path + ".json"
    timeout = float(os.getenv("VOICE_EXTERNAL_TIMEOUT_SECONDS", "20"))
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
            response = await client.delete(
                f"https://api.twilio.com{path}", auth=credentials)
        if response.status_code in (200, 204, 404):
            return True
        log.warning("Twilio voice deletion failed (status=%s)", response.status_code)
    except httpx.HTTPError as error:
        log.warning("Twilio voice deletion failed (%s)", type(error).__name__)
    return False


def _under_hundred(number, words):
    if number < 20:
        return words["small"][number]
    tens, remainder = divmod(number, 10)
    return " ".join(part for part in (words["tens"][tens], words["small"][remainder] if remainder else "") if part)


def number_to_words(number, language):
    code = "hi" if language == "hing" else language
    entry = next((item for item in i18n.LANGUAGE_CONFIG["languages"] if item["code"] == code), None)
    if not entry:
        return str(number)
    words = entry["numbers"]
    number = int(number)
    if number < 0:
        return str(number)
    if number < 100:
        return _under_hundred(number, words)
    if number < 1000:
        hundreds, remainder = divmod(number, 100)
        prefix = f"{number_to_words(hundreds, code)} {words['hundred']}"
        return " ".join(part for part in (prefix, number_to_words(remainder, code) if remainder else "") if part)
    for divisor, key in ((10000000, "crore"), (100000, "lakh"), (1000, "thousand")):
        if number >= divisor:
            quotient, remainder = divmod(number, divisor)
            prefix = f"{number_to_words(quotient, code)} {words[key]}"
            return " ".join(part for part in (prefix, number_to_words(remainder, code) if remainder else "") if part)
    return str(number)


def _amount_words(raw, language):
    normalized_language = "hi" if language == "hing" else language
    negative = raw.startswith("-")
    try:
        amount = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return raw
    amount = abs(amount)
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    entry = next((item for item in i18n.LANGUAGE_CONFIG["languages"]
                  if item["code"] == ("hi" if language == "hing" else language)), None)
    if not entry:
        return raw
    words = entry["numbers"]
    spoken = f"{number_to_words(rupees, language)} {words['rupee']}"
    if paise:
        spoken += f" {number_to_words(paise, language)} {words['paise']}"
    if negative:
        negative_word = words.get("negative", "minus")
        spoken = f"{negative_word} {spoken}"
    return spoken


def normalize_tts_text(text, language):
    normalized_language = "hi" if language == "hing" else language
    normalized = re.sub(
        r"(?i)(?:₹|INR\s*|Rs\.?\s*)(-?\d[\d,]*(?:\.\d{1,2})?)",
        lambda match: _amount_words(match.group(1), normalized_language),
        str(text or ""),
    )
    abbreviations = i18n.LANGUAGE_CONFIG.get("tts_abbreviations", {}).get(normalized_language, {})
    if abbreviations:
        pattern = re.compile(r"\b(" + "|".join(re.escape(key) for key in abbreviations) + r")\b", re.I)
        normalized = pattern.sub(lambda match: abbreviations[match.group(1).lower()], normalized)
    return " ".join(normalized.split())


def detect_intent(text, language):
    normalized_language = "hi" if language == "hing" else language
    phrase_text = _normalize_intent_phrase(text)
    intents = i18n.LANGUAGE_CONFIG.get("voice_intents", {})
    for intent in ("change_language", "again", "yes", "no", "change"):
        phrases = intents.get(intent, {}).get(normalized_language, [])
        for phrase in phrases:
            candidate = _normalize_intent_phrase(phrase)
            if candidate and (phrase_text == candidate or f" {candidate} " in f" {phrase_text} "):
                return intent
    return None


def _normalize_intent_phrase(text):
    normalized = unicodedata.normalize("NFC", str(text or "").casefold())
    characters = []
    for character in normalized:
        category = unicodedata.category(character)[0]
        characters.append(character if category in ("L", "M", "N") or character.isspace() else " ")
    return " ".join("".join(characters).split())


def spoken_language_code(text):
    normalized = _normalize_intent_phrase(text)
    aliases = sorted(i18n.LANGS.items(), key=lambda item: len(item[0]), reverse=True)
    for alias, code in aliases:
        candidate = _normalize_intent_phrase(alias)
        if candidate and (
                normalized == candidate or f" {candidate} " in f" {normalized} "):
            if code in i18n.LANGUAGE_CODES:
                return code
    for language in i18n.LANGUAGE_CODES:
        digit = spoken_digit(normalized, language)
        if digit and 1 <= int(digit) <= len(i18n.LANGUAGE_CODES):
            return i18n.LANGUAGE_CODES[int(digit) - 1]
    return None


def spoken_digit(text, language):
    normalized = _normalize_intent_phrase(text)
    if normalized in {str(number) for number in range(10)}:
        return normalized
    code = "hi" if language == "hing" else language
    entry = next((item for item in i18n.LANGUAGE_CONFIG["languages"]
                  if item["code"] == code), None)
    if entry:
        for number, word in enumerate(entry["numbers"]["small"][:10]):
            if normalized == _normalize_intent_phrase(word):
                return str(number)
    return None


def speakable_text(text, language):
    """Turn text-only choices into concise prompts that work over audio."""
    lines = str(text or "").splitlines()
    options = []
    remaining = []
    for line in lines:
        match = re.match(r"^\s*\d+[.)]\s*(.+?)\s*$", line)
        if match:
            options.append(match.group(1))
        else:
            remaining.append(line.strip())
    if options:
        lead = " ".join(part for part in remaining if part)
        lead = re.sub(r"(?i)\bplease\s+reply\s+with\b:?", "", lead)
        choice_prompt = i18n.t("voice_choose", language)
        text = " ".join(part for part in (lead, choice_prompt, "; ".join(options)) if part)
    else:
        text = "\n".join(remaining)
    text = re.sub(r"(?i)\breply with\b", "say", text)
    text = re.sub(r"(?i)\breply\b|\btype\b|\bwrite\b|\bsend\b", "say", text)
    text = text.replace("लिखें", "बोलें").replace("लिखा", "बोलें")
    text = text.replace("लिहा", "बोला").replace("টাইপ করুন", "বলুন")
    text = text.replace("தட்டச்சு செய்யவும்", "சொல்லவும்")
    return " ".join(text.split())


def shorten_reply(text, limit=MAX_TTS_CHARS):
    normalized = " ".join(str(text or "").split())
    if len(normalized) <= limit:
        return normalized
    sentences = re.split(r"(?<=[.!?।])\s+", normalized)
    short = ""
    for sentence in sentences:
        candidate = " ".join(part for part in (short, sentence) if part)
        if len(candidate) > limit:
            break
        short = candidate
    if short:
        return short
    truncated = normalized[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return truncated


def _tts_cache_dir():
    return Path(os.getenv("VOICE_TTS_CACHE_DIR") or Path(tempfile.gettempdir()) / "sakhi-voice-cache")


def _tts_cache_key(text, language):
    return hashlib.sha256(f"{language}\0{text}".encode("utf-8")).hexdigest()


def _convert_to_ogg(audio):
    with tempfile.TemporaryDirectory(prefix="sakhi-tts-") as directory:
        source = Path(directory) / "source.audio"
        target = Path(directory) / "reply.ogg"
        source.write_bytes(audio)
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(source), "-vn", "-c:a", "libopus", "-b:a", "32k", str(target)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20,
        )
        return target.read_bytes()


def _cache_ttl():
    return min(300, max(60, int(os.getenv("VOICE_TTS_CACHE_TTL_SECONDS", "300"))))


def _purge_tts_cache(directory):
    ttl = _cache_ttl()
    cutoff = time.time() - ttl
    if not directory.exists():
        return
    for path in directory.glob("*.ogg"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError as error:
            log.warning("TTS cache cleanup failed (%s)", type(error).__name__)


def purge_tts_cache():
    _purge_tts_cache(_tts_cache_dir())


async def create_public_audio_url(text, language, public_url=None):
    base_url = (public_url or os.getenv("PUBLIC_URL", "")).rstrip("/")
    secret = os.getenv("SECRET_KEY", "")
    normalized = normalize_tts_text(text, language)
    if not base_url or not secret or not normalized or len(normalized) > MAX_TTS_CHARS:
        return None

    directory = _tts_cache_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        log.warning("TTS cache unavailable (%s)", type(error).__name__)
        return None
    _purge_tts_cache(directory)
    key = _tts_cache_key(normalized, language)
    path = directory / f"{key}.ogg"
    if not path.exists():
        result = await language_service.service.tts(normalized, language)
        if not result or not result.audio:
            return None
        try:
            ogg = await asyncio.to_thread(_convert_to_ogg, result.audio)
            fd, temporary_name = tempfile.mkstemp(prefix=f".{key}-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(fd, "wb") as target:
                    target.write(ogg)
                Path(temporary_name).replace(path)
            finally:
                Path(temporary_name).unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("TTS audio conversion failed (%s)", type(error).__name__)
            return None
    expires = int(time.time()) + 300
    signature = hmac.new(secret.encode(), f"{key}:{expires}".encode(), hashlib.sha256).hexdigest()
    query = urlencode({"expires": expires, "sig": signature})
    return f"{base_url}/whatsapp/voice/{key}?{query}"


def resolve_public_audio(key, expires, signature):
    if not re.fullmatch(r"[a-f0-9]{64}", str(key or "")):
        return None

    try:
        expires = int(expires)
    except (TypeError, ValueError):
        return None
    now = int(time.time())
    if expires < now or expires > now + 600:
        return None
    secret = os.getenv("SECRET_KEY", "")
    if not secret:
        return None
    expected = hmac.new(secret.encode(), f"{key}:{expires}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(signature or "")):
        return None
    directory = _tts_cache_dir()
    path = directory / f"{key}.ogg"
    try:
        if path.is_file() and path.stat().st_mtime >= now - max(
                60, _cache_ttl()):
            return path
        if path.exists():
            path.unlink()
    except OSError:
        return None
    return None
