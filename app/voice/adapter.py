"""Fault-Tolerant Bi-Directional Zero-PHI Voice Adapter (STT & TTS) for ShefaGuide AI.

All patient audio payloads are processed strictly in-memory (`io.BytesIO`, `base64`, `bytes`)
and are NEVER written to disk. Supports multi-format audio detection/normalization,
BCP-47 language normalization, bounded async timeouts, thread-safe LRU TTS caching,
real Arabic TTS (Gemini TTS -> ElevenLabs -> Edge TTS), and graceful fallback to text mode.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import io
import logging
import os
import re
import struct
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx

from app.core.config import settings
from app.schemas.triage import (
    DEFAULT_DISCLAIMER_AR,
    SynthesisResult,
    TranscriptionResult,
    VoiceSynthesizeRequest,
    VoiceTranscribeRequest,
    VoiceTriageRequest,
    VoiceTriageResponse,
)

logger = logging.getLogger("shefaguide.voice")

_PLACEHOLDER_PREFIXES: tuple[str, ...] = ("your_", "changeme", "replace_me")

_MIME_TO_EXT: dict[str, str] = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/wav": "wav",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mpga": "mpga",
    "audio/mp4": "m4a",
    "video/mp4": "mp4",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "m4a",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/opus": "opus",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
}

_EXT_TO_MIME: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "mpeg": "audio/mpeg",
    "mpga": "audio/mpeg",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "flac": "audio/flac",
}

_BASE64_CHARS_RE = re.compile(r"^[A-Za-z0-9+/=_-]+$")

_EG_DIACRITICS_MAP: list[tuple[str, str]] = [
    (r"\bايه\b", "إِيه"),
    (r"\bإيه\b", "إِيه"),
    (r"\bده\b", "دَه"),
    (r"\bدي\b", "دِي"),
    (r"\bدول\b", "دُول"),
    (r"\bاللي\b", "اللِّي"),
    (r"\bمش\b", "مِش"),
    (r"\bمفيش\b", "مَفِيش"),
    (r"\bما فيش\b", "مَفِيش"),
    (r"\bعشان\b", "عَشَان"),
    (r"\bعلشان\b", "عَلَشَان"),
    (r"\bدلوقتي\b", "دِلْوَقْتِي"),
    (r"\bبقالك\b", "بَقَالَك"),
    (r"\bبتحس\b", "بِتْحِسّ"),
    (r"\bبييجي\b", "بِيِيجِي"),
    (r"\bبيمشي\b", "بِيِمْشِي"),
    (r"\bكويس\b", "كْوَيِّس"),
    (r"\bمتقلقش\b", "مَتِقْلَقْش"),
    (r"\bقولي\b", "قُولِّي"),
    (r"\bلي\b", "لِيَّا"),
    (r"\bليه\b", "لِيه"),
    (r"\bزي\b", "زَيّ"),
    (r"\bكده\b", "كِدَه"),
    (r"\bبرضه\b", "بَرْضُه"),
    (r"\bخالص\b", "خَالِص"),
    (r"\bأوي\b", "قَوِي"),
    (r"\bحاجة\b", "حَاجَة"),
    (r"\bتعبان\b", "تَعْبَان"),
    (r"\bأهلا\b", "أَهْلًا"),
    (r"\bأهلاً\b", "أَهْلًا"),
    (r"\bبيك\b", "بِيك"),
    (r"\bيا غالي\b", "يَا غَالِي"),
    (r"\bخد نفس\b", "خُد نَفَس"),
    (r"\bواطمن\b", "وَاطَّمِّن"),
    (r"\bشوية\b", "شْوَيَّة"),
    (r"\bبتاع\b", "بِتَاع"),
    (r"\bبتاعت\b", "بِتَاعِت"),
    (r"\bإزيك\b", "إِزَّيَّك"),
    (r"\bعامل\b", "عَامِل"),
]

__all__ = [
    "SynthesisResult",
    "TranscriptionResult",
    "VoiceAdapter",
    "VoiceSynthesizeRequest",
    "VoiceTranscribeRequest",
    "VoiceTriageRequest",
    "VoiceTriageResponse",
    "decode_audio_base64",
    "detect_audio_format",
    "ensure_spoken_disclaimer",
    "normalize_audio_filename",
    "normalize_stt_language",
    "split_tts_text_chunks",
    "voice_adapter",
]


def _clean_secret(value: str | None) -> str:
    """Normalize an API key and treat empty or placeholder values as unconfigured."""
    cleaned = (value or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
        return ""
    return cleaned


def decode_audio_base64(audio_base64: str | None) -> bytes | None:
    """Safely decode a base64 audio string (with optional data-URI prefix) strictly in memory."""
    if not audio_base64 or not isinstance(audio_base64, str):
        return None
    cleaned = audio_base64.strip()
    if not cleaned:
        return None
    if cleaned[:5].lower() == "data:" and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1].strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    if not cleaned or not _BASE64_CHARS_RE.fullmatch(cleaned):
        return None

    missing_padding = len(cleaned) % 4
    if missing_padding == 1:
        return None
    if missing_padding:
        cleaned = f"{cleaned}{'=' * (4 - missing_padding)}"

    try:
        if "-" in cleaned or "_" in cleaned:
            decoded = base64.urlsafe_b64decode(cleaned)
        else:
            decoded = base64.b64decode(cleaned, validate=True)
        return decoded if decoded else None
    except Exception as exc:
        logger.warning("In-memory base64 audio decoding failed: %s", exc)
        return None


def detect_audio_format(
    audio_bytes: bytes | None,
    filename_hint: str | None = None,
    mime_hint: str | None = None,
) -> str:
    """Infer a supported audio container extension from magic bytes, MIME type, or filename."""
    if audio_bytes:
        head = audio_bytes[:16]
        if head.startswith(b"\x1a\x45\xdf\xa3"):
            return "webm"
        if head.startswith(b"OggS"):
            if b"OpusHead" in audio_bytes[:64]:
                return "opus"
            return "ogg"
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "wav"
        if head.startswith(b"fLaC"):
            return "flac"
        if head.startswith(b"ID3") or (
            len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
        ):
            return "mp3"
        if len(head) >= 8 and head[4:8] == b"ftyp":
            if (mime_hint and mime_hint.split(";", 1)[0].strip().lower() == "video/mp4") or (
                filename_hint and filename_hint.strip().lower().endswith(".mp4")
            ):
                return "mp4"
            return "m4a"

    if mime_hint:
        base_mime = mime_hint.split(";", 1)[0].strip().lower()
        if base_mime in _MIME_TO_EXT:
            return _MIME_TO_EXT[base_mime]

    allowed = {f.lower().lstrip(".") for f in settings.VOICE_ALLOWED_FORMATS}
    if filename_hint and "." in filename_hint:
        ext = filename_hint.rsplit(".", 1)[-1].strip().lower()
        if ext in allowed:
            return ext

    return "webm"


def normalize_audio_filename(filename: str | None, audio_bytes: bytes | None = None) -> str:
    """Ensure uploaded audio filename has a supported extension without path traversal."""
    raw_name = (filename or "audio.webm").strip()
    safe_name = raw_name.replace("\\", "/").rsplit("/", 1)[-1].strip() or "audio.webm"
    allowed = {f.lower().lstrip(".") for f in settings.VOICE_ALLOWED_FORMATS}

    if "." in safe_name:
        stem, ext = safe_name.rsplit(".", 1)
        clean_stem = re.sub(r"[^\w.\-]", "_", stem.strip()) or "audio"
        clean_ext = ext.strip().lower()
        if clean_ext in allowed:
            return f"{clean_stem}.{clean_ext}"
        detected = detect_audio_format(audio_bytes)
        return f"{clean_stem}.{detected}"

    clean_stem = re.sub(r"[^\w.\-]", "_", safe_name) or "audio"
    detected = detect_audio_format(audio_bytes)
    return f"{clean_stem}.{detected}"


def normalize_stt_language(language: str | None) -> str:
    """Convert BCP-47 language tags (e.g. 'ar-EG', 'ar_SA') to ISO-639-1 ('ar') for Whisper."""
    raw = (language or "ar").strip().lower()
    if not raw or raw == "arabic" or raw.startswith(("ar-", "ar_")):
        return "ar"
    if "-" in raw:
        return raw.split("-", 1)[0] or "ar"
    if "_" in raw:
        return raw.split("_", 1)[0] or "ar"
    return raw


def split_tts_text_chunks(text: str, max_chars: int | None = None) -> list[str]:
    """Split Arabic/English TTS text at natural punctuation boundaries to prevent audio clipping."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []
    if max_chars is not None and int(max_chars) > 0:
        limit = int(max_chars)
    else:
        limit = max(60, int(getattr(settings, "TTS_CHUNK_MAX_CHARS", 350) or 350))
    if len(cleaned) <= limit:
        return [cleaned]

    sentences = re.split(r"(?<=[.!؟؛،\n])\s+", cleaned)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        part = sentence.strip()
        if not part:
            continue
        if len(part) > limit:
            for word in part.split(" "):
                candidate = f"{current} {word}".strip() if current else word
                if len(candidate) <= limit:
                    current = candidate
                else:
                    if current:
                        chunks.append(current)
                    current = word
            continue
        candidate = f"{current} {part}".strip() if current else part
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return chunks


def ensure_spoken_disclaimer(text: str, include_disclaimer: bool = True) -> str:
    """Guarantee DEFAULT_DISCLAIMER_AR is appended to spoken_text_ar when include_disclaimer=True (SLO-03)."""
    cleaned = (text or "").strip()
    if not include_disclaimer:
        return cleaned if cleaned else DEFAULT_DISCLAIMER_AR
    if not cleaned:
        return DEFAULT_DISCLAIMER_AR
    if DEFAULT_DISCLAIMER_AR in cleaned:
        return cleaned
    return f"{cleaned}\n\n{DEFAULT_DISCLAIMER_AR}"


def _normalize_egyptian_tts_text(text: str) -> str:
    """Normalize Egyptian Arabic phone numbers, list prefixes, and standalone digits for TTS."""
    t = re.sub(r"\(?\b123\b\)?", "واحد اتنين تلاتة", text)
    t = re.sub(r"\(?\b122\b\)?", "واحد اتنين اتنين", t)
    t = re.sub(r"\(?\b180\b\)?", "واحد تمانية صفر", t)
    t = re.sub(r"\(?\b121\b\)?", "واحد اتنين واحد", t)
    # Only strip numbered list prefixes at the start of a line (never decimals like 39.5 or ranges like 3-4)
    t = re.sub(r"(?m)^\s*\d+[\.\-\)]\s+", "", t)
    digits = {
        "0": "صفر",
        "1": "واحد",
        "2": "اتنين",
        "3": "تلاتة",
        "4": "أربعة",
        "5": "خمسة",
        "6": "ستة",
        "7": "سبعة",
        "8": "تمانية",
        "9": "تسعة",
        "10": "عشرة",
    }
    t = re.sub(r"(?<![\d.\-])\b(?:10|[0-9])\b(?![\d.\-])", lambda m: digits[m.group(0)], t)
    return t.strip()


def _apply_egyptian_diacritics(text: str) -> str:
    """Add light Egyptian dialect pronunciation hints without altering clinical semantics."""
    eg_text = text
    for pattern, replacement in _EG_DIACRITICS_MAP:
        eg_text = re.sub(pattern, replacement, eg_text)
    return eg_text


def _wrap_pcm_as_wav(pcm: bytes, sample_rate: int = 24000) -> bytes:
    """Wrap raw 16-bit mono PCM bytes with a standard RIFF/WAVE header strictly in memory."""
    wav_hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        len(pcm),
    )
    return wav_hdr + pcm


class VoiceAdapter:
    """Fault-tolerant, Zero-PHI in-memory Speech-to-Text and Text-to-Speech adapter."""

    _MAX_AUDIO_CACHE_SIZE: int = 64

    def __init__(
        self,
        api_key: str | None = None,
        stt_model: str | None = None,
        api_url: str | None = None,
        timeout_seconds: float | None = None,
        tts_provider: str | None = None,
        tts_voice: str | None = None,
        *,
        tts_api_key: str | None = None,
        tts_api_url: str | None = None,
        tts_model: str | None = None,
    ) -> None:
        self.api_key = api_key
        self.stt_model = stt_model
        self.api_url = api_url
        self.timeout_seconds = timeout_seconds
        self.tts_provider = tts_provider
        self.tts_voice = tts_voice
        self.tts_api_key = tts_api_key
        self.tts_api_url = tts_api_url
        self.tts_model = tts_model
        self._audio_cache: OrderedDict[str, tuple[bytes, str, str]] = OrderedDict()
        self._cache_lock = threading.Lock()

    def _resolve_timeout(self, operation: str = "stt") -> float:
        """Resolve bounded async timeout honoring explicit overrides and configured defaults."""
        if self.timeout_seconds is not None:
            raw: Any = self.timeout_seconds
        else:
            try:
                legacy_val = float(settings.VOICE_TIMEOUT_SECONDS or 2.5)
            except (TypeError, ValueError):
                legacy_val = 2.5
            if abs(legacy_val - 2.5) > 1e-6:
                raw = legacy_val
            elif operation == "tts":
                raw = getattr(settings, "VOICE_TTS_TIMEOUT_SECONDS", legacy_val)
            else:
                raw = getattr(settings, "VOICE_STT_TIMEOUT_SECONDS", legacy_val)
        try:
            val = float(raw)
            return val if val > 0 else 2.5
        except (TypeError, ValueError):
            return 2.5

    def _resolve_api_key(self) -> str:
        """Resolve STT API key from explicit override, STT_API_KEY, or GROQ_API_KEY."""
        if self.api_key is not None:
            return _clean_secret(self.api_key)
        stt_override = _clean_secret(getattr(settings, "STT_API_KEY", ""))
        if stt_override:
            return stt_override
        return _clean_secret(settings.GROQ_API_KEY)

    def _resolve_stt_model(self) -> str:
        raw = self.stt_model if self.stt_model is not None else settings.GROQ_STT_MODEL
        return (raw or "whisper-large-v3").strip()

    def _resolve_api_url(self) -> str:
        raw = self.api_url if self.api_url is not None else settings.GROQ_API_URL
        return (raw or "https://api.groq.com/openai/v1/audio/transcriptions").strip()

    def _resolve_tts_provider(self) -> str:
        raw = self.tts_provider if self.tts_provider is not None else settings.TTS_PROVIDER
        return (raw or "edge-or-browser-fallback").strip()

    def _resolve_tts_voice(self) -> str:
        raw = self.tts_voice if self.tts_voice is not None else settings.TTS_VOICE
        return (raw or "ar-EG-SalmaNeural").strip()

    def _resolve_tts_api_key(self) -> str:
        if self.tts_api_key is not None:
            return _clean_secret(self.tts_api_key)
        return _clean_secret(getattr(settings, "TTS_API_KEY", ""))

    def _resolve_gemini_tts_key(self) -> str:
        return _clean_secret(settings.GEMINI_API_KEY) or _clean_secret(os.getenv("GOOGLE_API_KEY"))

    def _resolve_gemini_stt_key(self) -> str:
        return _clean_secret(settings.GEMINI_API_KEY) or _clean_secret(os.getenv("GOOGLE_API_KEY"))

    def _resolve_elevenlabs_tts_key(self) -> str:
        return _clean_secret(os.getenv("ELEVENLABS_API_KEY"))

    def _cache_get(self, key: str) -> tuple[bytes, str, str] | None:
        lock = getattr(self, "_cache_lock", None)
        if lock is None:
            return None
        with lock:
            cache: OrderedDict[str, tuple[bytes, str, str]] | None = getattr(
                self, "_audio_cache", None
            )
            if cache is None or key not in cache:
                return None
            cache.move_to_end(key)
            return cache[key]

    def _cache_put(self, key: str, value: tuple[bytes, str, str]) -> None:
        lock = getattr(self, "_cache_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._cache_lock = lock
        with lock:
            cache: OrderedDict[str, tuple[bytes, str, str]] | None = getattr(
                self, "_audio_cache", None
            )
            if cache is None:
                cache = OrderedDict()
                self._audio_cache = cache
            cache[key] = value
            cache.move_to_end(key)
            while len(cache) > self._MAX_AUDIO_CACHE_SIZE:
                cache.popitem(last=False)

    async def _request_groq_transcription(
        self,
        audio_bytes: bytes,
        filename: str,
        language: str,
        api_key: str,
        timeout_s: float,
    ) -> str:
        """Send multipart audio bytes in-memory to Groq Whisper STT endpoint."""
        url = self._resolve_api_url()
        model = self._resolve_stt_model()
        safe_filename = normalize_audio_filename(filename, audio_bytes)
        ext = safe_filename.rsplit(".", 1)[-1].lower() if "." in safe_filename else "webm"
        mime_type = _EXT_TO_MIME.get(ext, "application/octet-stream")
        norm_language = normalize_stt_language(language)

        headers = {"Authorization": f"Bearer {api_key}"}
        files = {"file": (safe_filename, audio_bytes, mime_type)}
        data: dict[str, str] = {"model": model, "language": norm_language}
        stt_prompt = (getattr(settings, "GROQ_STT_PROMPT", "") or "").strip()
        if stt_prompt:
            data["prompt"] = stt_prompt

        client_timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        deadline = time.monotonic() + timeout_s

        async with httpx.AsyncClient(timeout=client_timeout) as client:
            for attempt in range(2):
                response = await client.post(url, headers=headers, files=files, data=data)
                if response.status_code in (429, 502, 503) and attempt == 0:
                    remaining = deadline - time.monotonic()
                    if remaining > 1.0:
                        await asyncio.sleep(min(0.25, remaining * 0.2))
                        continue
                response.raise_for_status()
                payload = response.json()
                if isinstance(payload, dict):
                    return str(payload.get("text", "")).strip()
                return ""
        return ""

    async def _request_gemini_transcription(
        self,
        audio_bytes: bytes,
        filename: str,
        language: str,
        api_key: str,
        timeout_s: float,
    ) -> str:
        """Transcribe in-memory audio with Gemini without generating clinical content."""
        safe_filename = normalize_audio_filename(filename, audio_bytes)
        ext = safe_filename.rsplit(".", 1)[-1].lower() if "." in safe_filename else "webm"
        mime_type = _EXT_TO_MIME.get(ext, "application/octet-stream")
        model = (
            getattr(settings, "GEMINI_STT_MODEL", "")
            or getattr(settings, "GEMINI_MODEL", "")
            or "gemini-3.8-flash"
        ).strip()
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        language_instruction = (
            "Egyptian Arabic (Masri)" if language.lower().startswith("ar") else language
        )
        prompt = (
            f"Transcribe only the words spoken in this audio, in {language_instruction}. "
            "Preserve the speaker's original wording and dialect. Do not translate, summarize, "
            "interpret symptoms, add medical advice, or guess inaudible words. "
            "Return only the transcript; return an empty response if no speech is intelligible."
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(audio_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 2048},
        }
        client_timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        async with httpx.AsyncClient(timeout=client_timeout) as client:
            response = await client.post(
                url,
                headers={"x-goog-api-key": api_key},
                json=payload,
            )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            return ""
        transcript_parts: list[str] = []
        for candidate in body.get("candidates") or []:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            for part in parts or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    transcript_parts.append(part["text"].strip())
            if transcript_parts:
                break
        return " ".join(part for part in transcript_parts if part).strip()

    async def transcribe_audio(
        self,
        audio_bytes: bytes | None,
        filename: str = "audio.webm",
        language: str = "ar",
        fallback_text: str | None = None,
    ) -> TranscriptionResult:
        """Transcribe patient audio bytes with strict timeout enforcement and graceful fallback."""
        start_t = time.perf_counter()
        timeout_s = self._resolve_timeout("stt")
        clean_fallback = (fallback_text or "").strip()

        def _build_fallback(reason_ar: str, provider: str = "fallback_text") -> TranscriptionResult:
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            if clean_fallback:
                return TranscriptionResult(
                    success=True,
                    text=clean_fallback,
                    provider=provider,
                    fallback_to_text=True,
                    latency_ms=elapsed_ms,
                    error_reason_ar=reason_ar,
                )
            return TranscriptionResult(
                success=False,
                text="",
                provider=provider,
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar=reason_ar,
            )

        if not audio_bytes or len(audio_bytes) == 0:
            return _build_fallback(
                reason_ar="لم يتم إرسال مقطع صوتي صالح؛ تم التحويل إلى الإدخال النصي.",
                provider="fallback_text",
            )

        max_bytes = int(getattr(settings, "VOICE_MAX_AUDIO_BYTES", 25 * 1024 * 1024))
        if len(audio_bytes) > max_bytes:
            return _build_fallback(
                reason_ar="حجم التسجيل الصوتي يتجاوز الحد المسموح؛ يرجى تسجيل مقطع أقصر أو الكتابة نصياً.",
                provider="fallback_text",
            )

        provider_preference = str(
            getattr(settings, "STT_PROVIDER", "gemini-groq") or "gemini-groq"
        ).strip().lower()
        use_gemini = provider_preference in {
            "gemini",
            "gemini-audio",
            "gemini-groq",
        }
        use_groq = provider_preference not in {"gemini-only"}
        gemini_key = self._resolve_gemini_stt_key() if use_gemini else ""
        groq_key = self._resolve_api_key() if use_groq else ""
        if not gemini_key and not groq_key:
            return _build_fallback(
                reason_ar="مفاتيح خدمات التعرف الصوتي غير مُعدة؛ تم التحويل إلى الإدخال النصي.",
                provider="unconfigured",
            )

        deadline = time.monotonic() + timeout_s
        gemini_was_attempted = False
        if gemini_key:
            gemini_was_attempted = True
            gemini_timeout = min(timeout_s, max(0.5, timeout_s * 0.65))
            try:
                transcribed_text = await asyncio.wait_for(
                    self._request_gemini_transcription(
                        audio_bytes=audio_bytes,
                        filename=filename or "audio.webm",
                        language=language or "ar",
                        api_key=gemini_key,
                        timeout_s=gemini_timeout,
                    ),
                    timeout=gemini_timeout,
                )
                if transcribed_text:
                    return TranscriptionResult(
                        success=True,
                        text=transcribed_text,
                        provider="gemini-audio",
                        fallback_to_text=False,
                        latency_ms=round((time.perf_counter() - start_t) * 1000.0, 3),
                        error_reason_ar=None,
                    )
                logger.warning("Gemini STT returned an empty transcript; trying fallback.")
            except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
                logger.warning("Gemini STT timed out; trying fallback: %s", exc)
            except httpx.HTTPError as exc:
                logger.warning("Gemini STT HTTP error; trying fallback: %s", exc)
            except (ValueError, TypeError) as exc:
                logger.warning("Gemini STT response could not be parsed; trying fallback: %s", exc)
            except Exception:
                logger.exception("Unexpected Gemini STT error; trying fallback.")

        remaining_s = deadline - time.monotonic()
        if groq_key and remaining_s > 0.05:
            try:
                transcribed_text = await asyncio.wait_for(
                    self._request_groq_transcription(
                        audio_bytes=audio_bytes,
                        filename=filename or "audio.webm",
                        language=language or "ar",
                        api_key=groq_key,
                        timeout_s=remaining_s,
                    ),
                    timeout=remaining_s,
                )
                if transcribed_text:
                    return TranscriptionResult(
                        success=True,
                        text=transcribed_text,
                        provider="groq-whisper",
                        fallback_to_text=False,
                        latency_ms=round((time.perf_counter() - start_t) * 1000.0, 3),
                        error_reason_ar=None,
                    )
                logger.warning("Groq STT returned an empty transcript.")
            except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
                logger.warning("Groq STT timed out: %s", exc)
            except httpx.HTTPError as exc:
                logger.warning("Groq STT HTTP error: %s", exc)
            except (ValueError, TypeError) as exc:
                logger.warning("Groq STT response could not be parsed: %s", exc)
            except Exception:
                logger.exception("Unexpected Groq STT error.")

        fallback_provider = (
            "gemini-audio+groq-whisper" if gemini_was_attempted else "groq-whisper"
        )
        reason = (
            "تعذر تحويل التسجيل إلى نص بالخدمات المتاحة؛ يرجى مراجعة النص الظاهر أو كتابة الأعراض."
            if gemini_was_attempted
            else "لم يتم التعرف على كلام واضح في التسجيل الصوتي؛ يرجى كتابة الأعراض نصياً."
        )
        return _build_fallback(reason_ar=reason, provider=fallback_provider)

    async def _request_gemini_tts(
        self,
        eg_text: str,
        api_key: str,
        timeout_s: float,
    ) -> tuple[bytes, str, str] | None:
        """Synthesize Egyptian Arabic WAV audio in-memory using Gemini TTS."""
        spoken_text = (eg_text or "").strip()
        if not spoken_text:
            return None

        tts_model = (getattr(settings, "GEMINI_TTS_MODEL", "") or "gemini-3.8-flash-lite-tts").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{tts_model}:generateContent?key={api_key}"
        # Pass only the target Arabic transcript: dedicated `-tts` models treat `contents`
        # text verbatim (reading prepended prompts aloud) and reject `systemInstruction`.
        payload = {
            "contents": [{"parts": [{"text": spoken_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Orus"}}},
            },
        }
        client_timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        async with httpx.AsyncClient(timeout=client_timeout) as client:
            resp = await client.post(url, json=payload)
        if resp.status_code != 200:
            return None
        data = resp.json()
        raw_b64 = ""
        for candidate in data.get("candidates") or []:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            for part in parts or []:
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if isinstance(inline, dict) and inline.get("data"):
                    raw_b64 = str(inline["data"])
                    break
            if raw_b64:
                break
        if not raw_b64:
            return None
        pcm = base64.b64decode(raw_b64)
        if not pcm:
            return None
        return (_wrap_pcm_as_wav(pcm, sample_rate=24000), "audio/wav", "gemini-tts")

    async def _request_elevenlabs_tts(
        self,
        eg_text: str,
        el_key: str,
        timeout_s: float,
    ) -> tuple[bytes, str, str] | None:
        """Synthesize Arabic MP3 audio in-memory using ElevenLabs TTS."""
        el_voice = os.getenv("ELEVENLABS_VOICE_ID", "").strip() or "pNInz6obpgDQGcFmaJgB"
        el_url = f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice}"
        el_headers = {
            "xi-api-key": el_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        el_payload = {
            "text": eg_text,
            "model_id": "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.35, "similarity_boost": 0.80, "style": 0.45},
        }
        client_timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        async with httpx.AsyncClient(timeout=client_timeout) as client:
            el_resp = await client.post(el_url, headers=el_headers, json=el_payload)
        if el_resp.status_code == 200 and el_resp.content:
            return (el_resp.content, "audio/mpeg", "elevenlabs-tts")
        return None

    async def _request_edge_tts_audio(self, spoken_text_ar: str) -> tuple[bytes, str, str] | bytes:
        """Synthesize Egyptian Arabic speech in-memory (Gemini TTS -> ElevenLabs -> Edge TTS)."""
        normalized = _normalize_egyptian_tts_text(spoken_text_ar)
        voice = self._resolve_tts_voice()
        cache_key = f"{voice}::{normalized}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        timeout_s = self._resolve_timeout("tts")
        eg_text = _apply_egyptian_diacritics(normalized)

        gemini_key = self._resolve_gemini_tts_key()
        if gemini_key:
            try:
                gemini_res = await self._request_gemini_tts(eg_text, gemini_key, timeout_s)
                if gemini_res is not None:
                    self._cache_put(cache_key, gemini_res)
                    return gemini_res
            except Exception as exc:
                logger.warning("Gemini TTS fallback: %s", exc)

        el_key = self._resolve_elevenlabs_tts_key()
        if el_key:
            try:
                el_res = await self._request_elevenlabs_tts(eg_text, el_key, timeout_s)
                if el_res is not None:
                    self._cache_put(cache_key, el_res)
                    return el_res
            except Exception as exc:
                logger.warning("ElevenLabs TTS fallback: %s", exc)

        import edge_tts

        parts = split_tts_text_chunks(eg_text) or [eg_text]

        async def _synth_part(chunk_text: str) -> bytes:
            comm = edge_tts.Communicate(chunk_text, voice=voice, rate="-6%")
            buf = io.BytesIO()
            async for item in comm.stream():
                if item.get("type") == "audio" and item.get("data"):
                    buf.write(item["data"])
            return buf.getvalue()

        audio_parts = await asyncio.wait_for(
            asyncio.gather(*(_synth_part(pt) for pt in parts)),
            timeout=timeout_s,
        )
        mp3_bytes = b"".join(audio_parts)
        if not mp3_bytes:
            raise RuntimeError("Empty audio buffer returned by Edge TTS.")
        result = (mp3_bytes, "audio/mpeg", "edge-tts")
        self._cache_put(cache_key, result)
        return result

    async def synthesize_speech(
        self,
        text: str,
        include_disclaimer: bool = True,
    ) -> SynthesisResult:
        """Synthesize Arabic speech in-memory with strict timeout and browser/text fallback."""
        start_t = time.perf_counter()
        timeout_s = self._resolve_timeout("tts")
        configured_provider = self._resolve_tts_provider()
        spoken_text_ar = ensure_spoken_disclaimer(text, include_disclaimer=include_disclaimer)
        default_provider = "edge-tts" if "edge" in configured_provider.lower() else configured_provider

        if configured_provider.lower() in ("browser", "browser-only", "browser-fallback"):
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=False,
                spoken_text_ar=spoken_text_ar,
                audio_base64=None,
                mime_type="audio/mpeg",
                provider="browser-fallback",
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar="يتم تشغيل النطق الصوتي عبر المتصفح مع عرض الإرشادات نصياً.",
            )

        try:
            maybe_coro = self._request_edge_tts_audio(spoken_text_ar)
            if inspect.isawaitable(maybe_coro):
                raw_out = await asyncio.wait_for(maybe_coro, timeout=timeout_s)
            else:
                raw_out = maybe_coro

            if isinstance(raw_out, tuple):
                audio_bytes, mime_type, actual_provider = raw_out
            else:
                audio_bytes = raw_out
                mime_type = "audio/mpeg"
                actual_provider = default_provider

            if not audio_bytes:
                raise RuntimeError("Empty audio buffer returned by TTS provider.")

            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=True,
                spoken_text_ar=spoken_text_ar,
                audio_base64=audio_b64,
                mime_type=mime_type,
                provider=actual_provider,
                fallback_to_text=False,
                latency_ms=elapsed_ms,
                error_reason_ar=None,
            )
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            logger.warning("TTS synthesis timed out (> %.2fs): %s", timeout_s, exc)
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=False,
                spoken_text_ar=spoken_text_ar,
                audio_base64=None,
                mime_type="audio/mpeg",
                provider="browser-fallback",
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar="انتهت مهلة توليد الصوت؛ يتم التحويل لقارئ المتصفح أو العرض النصي.",
            )
        except Exception as exc:
            logger.warning("TTS synthesis fallback triggered: %s", exc)
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=False,
                spoken_text_ar=spoken_text_ar,
                audio_base64=None,
                mime_type="audio/mpeg",
                provider="browser-fallback",
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar="تعذر توليد الصوت من الخادم؛ يتم التحويل لقارئ المتصفح أو العرض النصي.",
            )


voice_adapter = VoiceAdapter()
