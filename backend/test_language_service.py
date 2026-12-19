import asyncio
import base64
import hashlib
import hmac
from urllib.parse import parse_qs, urlsplit

import language_service
import voice


def run(awaitable):
    return asyncio.run(awaitable)


def test_language_config_is_runtime_driven_and_hinglish_maps_to_hindi():
    import i18n

    assert i18n.LANGUAGE_CODES == ["en", "hi", "mr", "bn", "ta"]
    assert i18n.LANGS["hinglish"] == "hi"
    assert i18n.LANGS["3"] == "hing"
    assert i18n.language_provider_code("hing") == "hi"


def test_bhashini_checks_live_task_language_config_and_uses_inference_result(monkeypatch):
    config_url = "https://config.example/pipeline"
    inference_url = "https://provider.example/inference"
    requests = []

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, **kwargs):
            requests.append((url, kwargs))
            if url == config_url:
                return Response({
                    "pipelineResponseConfig": [
                        {"taskType": "asr", "config": {"serviceId": "asr-hi"}}
                    ],
                    "pipelineInferenceAPIEndPoint": {
                        "callbackUrl": inference_url,
                        "inferenceApiKey": {"name": "Authorization", "value": "provider-token"},
                    },
                })
            return Response({
                "pipelineResponse": [{"output": [{"source": "दो सौ पीस", "confidence": 0.91}]}]
            })

    monkeypatch.setenv("ULCA_USER_ID", "test-user")
    monkeypatch.setenv("ULCA_API_KEY", "test-key")
    monkeypatch.setenv("ULCA_PIPELINE_CONFIG_URL", config_url)
    monkeypatch.setattr(language_service.httpx, "AsyncClient", Client)
    provider = language_service.BhashiniProvider()

    assert run(provider.supports("asr", "hi")) is True
    result = run(provider.asr(b"wav-data", "hi", "wav"))

    assert result.text == "दो सौ पीस"
    assert result.confidence == 0.91
    config_body = requests[0][1]["json"]
    assert config_body["pipelineTasks"][0]["taskType"] == "asr"
    assert config_body["pipelineTasks"][0]["config"]["language"]["sourceLanguage"] == "hi"
    inference = requests[1][1]
    assert inference["headers"]["Authorization"] == "provider-token"
    audio = inference["json"]["inputData"]["audio"][0]["audioContent"]
    assert base64.b64decode(audio) == b"wav-data"


def test_bhashini_reports_task_language_as_unsupported(monkeypatch):
    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {
                "pipelineResponseConfig": [],
                "pipelineInferenceAPIEndPoint": {"callbackUrl": "https://provider.example/inference"},
            }

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setenv("ULCA_USER_ID", "test-user")
    monkeypatch.setenv("ULCA_API_KEY", "test-key")
    monkeypatch.setattr(language_service.httpx, "AsyncClient", Client)

    assert run(language_service.BhashiniProvider().supports("tts", "ta")) is False


def test_bhashini_translation_uses_live_source_and_target_configuration(monkeypatch):
    requests = []

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, **kwargs):
            requests.append((url, kwargs))
            if url.endswith("/config"):
                return Response({
                    "pipelineResponseConfig": [{"taskType": "translation", "config": {}}],
                    "pipelineInferenceAPIEndPoint": {
                        "callbackUrl": "https://provider.example/inference"
                    },
                })
            return Response({
                "pipelineResponse": [{"output": [{"target": "नमस्ते"}]}]
            })

    monkeypatch.setenv("ULCA_USER_ID", "test-user")
    monkeypatch.setenv("ULCA_API_KEY", "test-key")
    monkeypatch.setenv("ULCA_PIPELINE_CONFIG_URL", "https://config.example/config")
    monkeypatch.setattr(language_service.httpx, "AsyncClient", Client)

    provider = language_service.BhashiniProvider()
    translated = run(provider.translate("hello", "en", "hi"))

    assert translated == "नमस्ते"
    config = requests[0][1]["json"]["pipelineTasks"][0]
    assert config["taskType"] == "translation"
    assert config["config"]["language"] == {"sourceLanguage": "en", "targetLanguage": "hi"}
    assert requests[1][1]["json"]["inputData"]["input"] == [{"source": "hello"}]


def test_asr_provider_fallback_is_used_on_primary_failure():
    class Primary:
        async def asr(self, audio, language, audio_format):
            raise language_service.ProviderError("not configured")

        async def translate(self, text, source_language, target_language):
            return None

        async def tts(self, text, language):
            return None

    class Fallback:
        async def asr(self, audio, language, audio_format):
            return language_service.ASRResult("hello", 0.8)

        async def translate(self, text, source_language, target_language):
            return None

        async def tts(self, text, language):
            return None

    result = run(language_service.LanguageService(Primary(), Fallback()).asr(b"wav", "en"))
    assert result == language_service.ASRResult("hello", 0.8)


def test_groq_auto_asr_detects_language_without_forcing_a_language(monkeypatch):
    requests = []

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"text": "नमस्ते", "language": "hi"}

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return Response()

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(language_service.httpx, "AsyncClient", Client)

    result = run(language_service.GroqFallbackProvider().asr(b"wav", "auto", "wav"))

    assert result.text == "नमस्ते"
    assert result.confidence is None
    assert result.language == "hi"
    assert result.language_raw == "hi"
    assert "language" not in requests[0][1]["data"]
    assert requests[0][1]["data"]["response_format"] == "verbose_json"


def test_hindi_earnings_voice_phrase_is_recognized():
    import pay_explainer

    assert pay_explainer.detect_intent("मेरी कमाई कितनी हुई") is True
    assert pay_explainer.detect_intent("meri kamai kitni hui") is True


def test_tts_amounts_and_abbreviations_are_spoken_in_the_selected_language():
    assert voice.normalize_tts_text("Total: ₹450 for 2 pcs.", "en") == (
        "Total: four hundred fifty rupees for 2 pieces."
    )
    assert voice.normalize_tts_text("कुल Rs 450", "hi") == "कुल चार सौ पचास रुपये"


def test_tts_cache_is_keyed_by_text_and_language_and_urls_are_signed(monkeypatch, tmp_path):
    calls = []

    class Service:
        async def tts(self, text, language):
            calls.append((text, language))
            return language_service.TTSResult(b"wav", "audio/wav")

    monkeypatch.setattr(language_service, "service", Service())
    monkeypatch.setattr(voice, "_convert_to_ogg", lambda audio: b"ogg-audio")
    monkeypatch.setenv("VOICE_TTS_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("VOICE_TTS_CACHE_TTL_SECONDS", "3600")

    first = run(voice.create_public_audio_url("Pay ₹450", "en", "https://example.test"))
    second = run(voice.create_public_audio_url("Pay ₹450", "en", "https://example.test"))

    assert first == second
    assert calls == [("Pay four hundred fifty rupees", "en")]
    parsed = urlsplit(first)
    key = parsed.path.rsplit("/", 1)[-1]
    query = parse_qs(parsed.query)
    expiry, signature = int(query["expires"][0]), query["sig"][0]
    assert voice.resolve_public_audio(key, expiry, signature).read_bytes() == b"ogg-audio"
    assert voice.resolve_public_audio(key, expiry, "invalid") is None


def test_public_audio_expiry_is_bounded():
    key = hashlib.sha256(b"reply").hexdigest()
    expires = 9999999999
    signature = hmac.new(b"test-secret", f"{key}:{expires}".encode(), hashlib.sha256).hexdigest()
    assert voice.resolve_public_audio(key, expires, signature) is None


def test_preferred_language_migration_backfills_existing_user_language(monkeypatch):
    from sqlalchemy import create_engine, text
    import db

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, phone VARCHAR, name VARCHAR, "
            "role VARCHAR, lang VARCHAR)"
        ))
        connection.execute(text(
            "INSERT INTO users (id, phone, name, role, lang) VALUES (1, '+910000000000', 'A', 'seller', 'hi')"
        ))
        connection.execute(text(
            "CREATE TABLE join_requests (id INTEGER PRIMARY KEY, consent_at FLOAT)"
        ))
    monkeypatch.setattr(db, "engine", engine)

    db.ensure_columns()

    with engine.connect() as connection:
        migrated = connection.execute(text(
            "SELECT preferred_language FROM users WHERE id=1"
        )).scalar_one()
    assert migrated == "hi"
