"""Provider-backed ASR, translation, and TTS with live ULCA capability checks."""
import asyncio
import base64
import logging
import os
import time
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx

import i18n

log = logging.getLogger("sakhi.language")
DEFAULT_CONFIG_URL = "https://meity-auth.ulcacontrib.org/ulca/apis/v0/model/getModelsPipeline"


@dataclass(frozen=True)
class ASRResult:
    text: str
    confidence: float | None = None
    language: str | None = None
    language_raw: str | None = None


@dataclass(frozen=True)
class TTSResult:
    audio: bytes
    content_type: str


class LanguageProvider(Protocol):
    async def asr(self, audio: bytes, language: str, audio_format: str) -> ASRResult | None: ...
    async def translate(self, text: str, source_language: str, target_language: str) -> str | None: ...
    async def tts(self, text: str, language: str) -> TTSResult | None: ...


class ProviderError(RuntimeError):
    pass


def _bhashini_code(language: str) -> str:
    code = "hi" if language == "hing" else language
    entry = next((item for item in i18n.LANGUAGE_CONFIG["languages"] if item["code"] == code), None)
    if not entry:
        raise ProviderError("Unsupported language")
    return entry["bhashini_code"]


def _first_output(response: dict) -> dict:
    rows = response.get("pipelineResponse") or []
    if not rows or not isinstance(rows[0], dict):
        raise ProviderError("Provider response did not contain a result")
    output = rows[0].get("output") or []
    if not output or not isinstance(output[0], dict):
        raise ProviderError("Provider response did not contain an output")
    return output[0]


class BhashiniProvider:
    def __init__(self):
        self._config_cache: dict[tuple[str, str, str | None], tuple[float, dict]] = {}

    def _headers(self) -> dict[str, str]:
        user_id, api_key = os.getenv("ULCA_USER_ID", "").strip(), os.getenv("ULCA_API_KEY", "").strip()
        if not user_id or not api_key:
            raise ProviderError("ULCA credentials are not configured")
        return {"userID": user_id, "ulcaApiKey": api_key, "Content-Type": "application/json"}

    async def _pipeline(self, task: str, source: str, target: str | None = None) -> dict:
        key = (task, source, target)
        cached = self._config_cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]

        language = {"sourceLanguage": _bhashini_code(source)}
        if target:
            language["targetLanguage"] = _bhashini_code(target)
        task_config = {"language": language}
        if task == "asr":
            task_config.update({"audioFormat": "wav", "samplingRate": 16000})
        body = {"pipelineTasks": [{"taskType": task, "config": task_config}]}
        pipeline_id = os.getenv("ULCA_PIPELINE_ID", "").strip()
        if pipeline_id:
            body["pipelineRequestConfig"] = {"pipelineId": pipeline_id}

        timeout = float(os.getenv("LANGUAGE_EXTERNAL_TIMEOUT_SECONDS", "20"))
        url = os.getenv("ULCA_PIPELINE_CONFIG_URL", DEFAULT_CONFIG_URL).strip()
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
            response = await client.post(url, headers=self._headers(), json=body)
        if response.status_code >= 400:
            raise ProviderError(f"Pipeline config request failed ({response.status_code})")
        config = response.json()
        if not isinstance(config, dict):
            raise ProviderError("Pipeline config returned an invalid response")
        tasks = config.get("pipelineResponseConfig") or []
        if not any(row.get("taskType") == task for row in tasks if isinstance(row, dict)):
            raise ProviderError("Requested task and language are not available")
        endpoint = config.get("pipelineInferenceAPIEndPoint")
        if not isinstance(endpoint, dict) or not endpoint.get("callbackUrl"):
            raise ProviderError("Pipeline config has no inference endpoint")
        if urlsplit(endpoint["callbackUrl"]).scheme != "https":
            raise ProviderError("Pipeline inference endpoint must use HTTPS")
        result = {"tasks": tasks, "endpoint": endpoint}
        self._config_cache[key] = (time.monotonic() + 300, result)
        return result

    async def supports(self, task: str, source_language: str, target_language: str | None = None) -> bool:
        try:
            await self._pipeline(task, source_language, target_language)
            return True
        except (ProviderError, httpx.HTTPError, ValueError):
            return False

    async def _compute(self, task: str, source_language: str, target_language: str | None,
                       input_data: dict) -> dict:
        pipeline = await self._pipeline(task, source_language, target_language)
        endpoint = pipeline["endpoint"]
        headers = {"Content-Type": "application/json"}
        inference_key = endpoint.get("inferenceApiKey") or {}
        if inference_key.get("name") and inference_key.get("value"):
            headers[inference_key["name"]] = inference_key["value"]
        body = {"pipelineTasks": pipeline["tasks"], "inputData": input_data}
        timeout = float(os.getenv("LANGUAGE_EXTERNAL_TIMEOUT_SECONDS", "20"))
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
            response = await client.post(endpoint["callbackUrl"], headers=headers, json=body)
        if response.status_code >= 400:
            raise ProviderError(f"Pipeline inference failed ({response.status_code})")
        result = response.json()
        if not isinstance(result, dict):
            raise ProviderError("Provider returned an invalid response")
        return result

    async def asr(self, audio: bytes, language: str, audio_format: str) -> ASRResult | None:
        result = await self._compute(
            "asr", language, None,
            {"audio": [{"audioContent": base64.b64encode(audio).decode("ascii"),
                        "audioFormat": audio_format}]},
        )
        output = _first_output(result)
        text = str(output.get("source") or output.get("text") or "").strip()
        confidence = output.get("confidence", result.get("confidence"))
        try:
            confidence = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            confidence = None
        return ASRResult(text, confidence)

    async def translate(self, text: str, source_language: str, target_language: str) -> str | None:
        result = await self._compute(
            "translation", source_language, target_language,
            {"input": [{"source": text}]},
        )
        output = _first_output(result)
        translated = output.get("target") or output.get("translation")
        return str(translated).strip() if translated else None

    async def tts(self, text: str, language: str) -> TTSResult | None:
        result = await self._compute("tts", language, None, {"input": [{"source": text}]})
        output = _first_output(result)
        audio_rows = output.get("audio") or []
        if not audio_rows or not audio_rows[0].get("audioContent"):
            return None
        try:
            audio = base64.b64decode(audio_rows[0]["audioContent"], validate=True)
        except (ValueError, TypeError):
            raise ProviderError("Provider returned invalid audio")
        content_type = str(audio_rows[0].get("audioFormat") or "audio/wav")
        if "/" not in content_type:
            content_type = "audio/" + content_type
        return TTSResult(audio, content_type)


class GroqFallbackProvider:
    """Groq Whisper ASR with automatic language detection."""

    async def asr(self, audio: bytes, language: str, audio_format: str) -> ASRResult | None:
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            return None
        data = {
            "model": os.getenv("GROQ_STT_MODEL", "whisper-large-v3"),
            "response_format": "verbose_json",
            "temperature": "0",
            "prompt": (
                "Sakhi Khata women's SHG: pending orders, pending tasks, work left, earnings, "
                "payment status, payout, order status, dashboard, group leader. "
                "Words in Hindi, Marathi, Bengali, Tamil and Hinglish: pending काम, ऑर्डर, "
                "कितने काम बाकी, मेरी कमाई, पैसे कब मिलेंगे; बाकी काम, माझी कमाई, "
                "পেন্ডিং কাজ, আমার আয়, என் வேலைகள், வருமானம்."
            ),
        }
        if language and language not in ("auto", "hing"):
            code = i18n.language_provider_code(language)
            if code and code in i18n.LANGUAGE_CODES:
                data["language"] = code
        elif language == "hing":
            data["language"] = "hi"
            data["prompt"] = "Hinglish or Roman Hindi speech. " + data["prompt"]
        timeout = float(os.getenv("LANGUAGE_EXTERNAL_TIMEOUT_SECONDS", "20"))
        last_status = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
            for attempt in range(2):
                try:
                    response = await client.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {key}"},
                        data=data,
                        files={"file": (f"voice.{audio_format}", audio, f"audio/{audio_format}")},
                    )
                    last_status = response.status_code
                    if response.status_code >= 400:
                        if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                            await asyncio.sleep(0.25)
                            continue
                        log.warning("Groq ASR failed (status=%s)", response.status_code)
                        raise ProviderError(f"Groq ASR failed ({response.status_code})")
                    break
                except httpx.HTTPError as error:
                    if attempt == 0:
                        await asyncio.sleep(0.25)
                        continue
                    log.warning("Groq ASR failed (%s)", type(error).__name__)
                    raise
        payload = response.json()
        text = str(payload.get("text") or "").strip()
        if not text:
            segments = payload.get("segments") or []
            text = " ".join(
                str(segment.get("text") or "").strip()
                for segment in segments
                if isinstance(segment, dict)
            ).strip()
        segments = payload.get("segments") or []
        probabilities = []
        no_speech = False
        import math
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            try:
                probabilities.append(math.exp(float(segment.get("avg_logprob") or 0)))
            except (TypeError, ValueError):
                pass
            if float(segment.get("no_speech_prob") or 0) > 0.6:
                no_speech = True
        confidence = sum(probabilities) / len(probabilities) if probabilities else None
        if no_speech:
            text = ""
        raw = str(payload.get("language") or "").strip().lower()
        names = {
            "hindi": "hi", "marathi": "mr", "tamil": "ta", "bengali": "bn",
            "english": "en", "gujarati": "gu", "telugu": "te", "kannada": "kn",
            "punjabi": "pa", "urdu": "ur",
        }
        raw_code = names.get(raw, raw)
        detected = i18n.LANGUAGE_ALIASES.get(raw, raw_code if raw_code in i18n.LANGUAGE_CODES else None)
        if language == "hing" and raw_code == "hi" and text and text.isascii():
            detected = "hing"
        return ASRResult(text, confidence, detected, raw_code)

    async def translate(self, text: str, source_language: str, target_language: str) -> str | None:
        return None

    async def tts(self, text: str, language: str) -> TTSResult | None:
        return None


class NoFallbackProvider:
    async def asr(self, audio: bytes, language: str, audio_format: str) -> ASRResult | None:
        return None

    async def translate(self, text: str, source_language: str, target_language: str) -> str | None:
        return None

    async def tts(self, text: str, language: str) -> TTSResult | None:
        return None


class LanguageService:
    def __init__(self, primary: LanguageProvider | None = None,
                 fallback: LanguageProvider | None = None):
        self.primary = primary or BhashiniProvider()
        fallback_name = os.getenv("LANGUAGE_FALLBACK_PROVIDER", "groq").strip().lower()
        if fallback is None and fallback_name not in ("", "none", "off", "groq"):
            raise ValueError("LANGUAGE_FALLBACK_PROVIDER must be 'groq' or 'none'")
        self.fallback = fallback or (
            NoFallbackProvider() if fallback_name in ("", "none", "off")
            else GroqFallbackProvider() if fallback_name == "groq"
            else NoFallbackProvider()
        )

    async def asr(self, audio: bytes, language: str, audio_format: str = "wav") -> ASRResult | None:
        provider_name = os.getenv("ASR_PROVIDER", "groq").strip().lower()
        if provider_name == "groq":
            try:
                groq_provider = (
                    GroqFallbackProvider()
                    if isinstance(self.fallback, NoFallbackProvider)
                    else self.fallback
                )
                result = await groq_provider.asr(audio, language, audio_format)
                if result and result.text:
                    return result
            except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("Groq ASR unavailable (%s)", type(error).__name__)
            try:
                result = await self.primary.asr(audio, language if language != "auto" else "en", audio_format)
                return result if result and result.text else None
            except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("Bhashini ASR unavailable (%s)", type(error).__name__)
            return None
        if language == "auto":
            try:
                result = await self.fallback.asr(audio, "auto", audio_format)
                if result and result.text:
                    return result
            except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("fallback ASR unavailable (%s)", type(error).__name__)
            for supported in i18n.LANGUAGE_CODES:
                try:
                    result = await self.primary.asr(audio, supported, audio_format)
                    if result and result.text:
                        return ASRResult(result.text, result.confidence, supported)
                except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
                    log.warning("primary ASR unavailable for %s (%s)", supported, type(error).__name__)
            return None
        try:
            result = await self.primary.asr(audio, language, audio_format)
            if result and result.text:
                return result
        except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("primary ASR unavailable (%s)", type(error).__name__)
        try:
            result = await self.fallback.asr(audio, language, audio_format)
            return result if result and result.text else None
        except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("fallback ASR unavailable (%s)", type(error).__name__)
            return None

    async def translate(self, text: str, source_language: str, target_language: str) -> str | None:
        try:
            return await self.primary.translate(text, source_language, target_language)
        except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("translation unavailable (%s)", type(error).__name__)
            return None

    async def tts(self, text: str, language: str) -> TTSResult | None:
        try:
            result = await self.primary.tts(text, language)
            if not result or not result.audio:
                log.warning("TTS unavailable for language=%s", language)
                result = None
            if result:
                return result
        except (ProviderError, httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("TTS unavailable for language=%s (%s)", language, type(error).__name__)
        try:
            from gtts import gTTS
            from io import BytesIO

            code = "hi" if language == "hing" else language
            buffer = BytesIO()
            await asyncio.to_thread(
                lambda: gTTS(text=text, lang=code, lang_check=False).write_to_fp(buffer)
            )
            audio = buffer.getvalue()
            if audio:
                return TTSResult(audio, "audio/mpeg")
        except (ImportError, ValueError, RuntimeError) as error:
            log.warning("TTS fallback unavailable for language=%s (%s)", language, type(error).__name__)
        return None


service = LanguageService()
