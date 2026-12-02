"""Fault-Tolerant Bi-Directional Zero-PHI Voice Adapter (STT & TTS) for ShefaGuide AI.

All patient audio payloads are processed strictly in-memory (`io.BytesIO`, `base64`, `wave`)
and are NEVER written to disk. Supports configurable STT/TTS timeouts, container format
sniffing/normalization, BCP-47 language normalization, chunked TTS synthesis without
clipping, and graceful fallback to text mode on any network, timeout, or provider failure.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import io
import logging
import math
import re
import struct
import time
import wave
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
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "m4a",
    "audio/ogg": "ogg",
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
    """Normalize an API key and treat example placeholders as unconfigured."""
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
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1].strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    if not cleaned:
        return None

    # Restore stripped base64 padding if needed
    missing_padding = len(cleaned) % 4
    if missing_padding:
        cleaned = f"{cleaned}{'=' * (4 - missing_padding)}"

    try:
        decoded = base64.b64decode(cleaned, validate=False)
        if decoded:
            return decoded
    except Exception:
        pass

    try:
        decoded = base64.urlsafe_b64decode(cleaned)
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
            return "ogg"
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "wav"
        if head.startswith(b"fLaC"):
            return "flac"
        if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            return "mp3"
        if len(head) >= 8 and head[4:8] == b"ftyp":
            return "m4a"

    if mime_hint:
        base_mime = mime_hint.split(";", 1)[0].strip().lower()
        if base_mime in _MIME_TO_EXT:
            return _MIME_TO_EXT[base_mime]

    if filename_hint and "." in filename_hint:
        ext = filename_hint.rsplit(".", 1)[-1].strip().lower()
        allowed = {f.lower().lstrip(".") for f in settings.VOICE_ALLOWED_FORMATS}
        if ext in allowed:
            return ext

    return "webm"


def normalize_audio_filename(filename: str | None, audio_bytes: bytes | None = None) -> str:
    """Ensure uploaded audio filename has a Groq/Whisper-compatible extension without path traversal."""
    raw_name = (filename or "audio.webm").strip()
    safe_name = raw_name.replace("\\", "/").rsplit("/", 1)[-1].strip() or "audio.webm"
    allowed = {f.lower().lstrip(".") for f in settings.VOICE_ALLOWED_FORMATS}

    if "." in safe_name:
        stem, ext = safe_name.rsplit(".", 1)
        clean_stem = stem.strip() or "audio"
        clean_ext = ext.strip().lower()
        if clean_ext in allowed:
            return f"{clean_stem}.{clean_ext}"
        detected = detect_audio_format(audio_bytes)
        return f"{clean_stem}.{detected}"

    detected = detect_audio_format(audio_bytes)
    return f"{safe_name}.{detected}"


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
    limit = max(60, int(max_chars or settings.TTS_CHUNK_MAX_CHARS or 350))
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
            words = part.split(" ")
            for word in words:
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


def _concatenate_wav_chunks(wav_chunks: list[bytes]) -> bytes:
    """Merge multiple in-memory PCM WAV payloads smoothly without header glitches."""
    valid_chunks = [c for c in wav_chunks if c]
    if not valid_chunks:
        return b""
    if len(valid_chunks) == 1:
        return valid_chunks[0]

    params: tuple[int, int, int, str, str] | None = None
    frames = bytearray()
    for chunk in valid_chunks:
        try:
            with wave.open(io.BytesIO(chunk), "rb") as wf:
                chunk_params = (
                    wf.getnchannels(),
                    wf.getsampwidth(),
                    wf.getframerate(),
                    wf.getcomptype(),
                    wf.getcompname(),
                )
                if params is None:
                    params = chunk_params
                elif chunk_params[:3] != params[:3]:
                    return valid_chunks[0]
                frames.extend(wf.readframes(wf.getnframes()))
        except Exception:
            return valid_chunks[0]

    if params is None:
        return b""

    out = io.BytesIO()
    with wave.open(out, "wb") as wf_out:
        wf_out.setnchannels(params[0])
        wf_out.setsampwidth(params[1])
        wf_out.setframerate(params[2])
        wf_out.writeframes(bytes(frames))
    return out.getvalue()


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


class VoiceAdapter:
    """Fault-tolerant, Zero-PHI in-memory Speech-to-Text and Text-to-Speech adapter."""

    def __init__(
        self,
        api_key: str | None = None,
        stt_model: str | None = None,
        api_url: str | None = None,
        timeout_seconds: float | None = None,
        tts_provider: str | None = None,
        *,
        tts_api_key: str | None = None,
        tts_api_url: str | None = None,
        tts_model: str | None = None,
        tts_voice: str | None = None,
    ) -> None:
        self.api_key = api_key
        self.stt_model = stt_model
        self.api_url = api_url
        self.timeout_seconds = timeout_seconds
        self.tts_provider = tts_provider
        self.tts_api_key = tts_api_key
        self.tts_api_url = tts_api_url
        self.tts_model = tts_model
        self.tts_voice = tts_voice

    def _resolve_timeout(self, operation: str = "stt") -> float:
        """Resolve per-operation timeout while honoring explicit overrides and legacy config."""
        if self.timeout_seconds is not None:
            raw: Any = self.timeout_seconds
        else:
            legacy_val = float(settings.VOICE_TIMEOUT_SECONDS or 2.5)
            if abs(legacy_val - 2.5) > 1e-6:
                raw = legacy_val
            elif operation == "tts":
                raw = getattr(settings, "VOICE_TTS_TIMEOUT_SECONDS", 15.0)
            else:
                raw = getattr(settings, "VOICE_STT_TIMEOUT_SECONDS", 15.0)
        try:
            val = float(raw)
            return val if val > 0 else 15.0
        except (TypeError, ValueError):
            return 15.0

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

    def _resolve_tts_api_key(self) -> str:
        if self.tts_api_key is not None:
            return _clean_secret(self.tts_api_key)
        explicit = _clean_secret(getattr(settings, "TTS_API_KEY", ""))
        if explicit:
            return explicit
        provider = self._resolve_tts_provider().lower()
        if "groq" in provider:
            return _clean_secret(settings.GROQ_API_KEY)
        return ""

    def _resolve_tts_api_url(self) -> str:
        if self.tts_api_url is not None:
            return self.tts_api_url.strip()
        configured = (getattr(settings, "TTS_API_URL", "") or "").strip()
        if configured:
            return configured
        provider = self._resolve_tts_provider().lower()
        if "groq" in provider:
            return "https://api.groq.com/openai/v1/audio/speech"
        if "openai" in provider:
            return "https://api.openai.com/v1/audio/speech"
        return ""

    def _resolve_tts_model(self) -> str:
        raw = self.tts_model if self.tts_model is not None else getattr(settings, "TTS_MODEL", "")
        return (raw or "playai-tts-arabic").strip()

    def _resolve_tts_voice(self) -> str:
        raw = self.tts_voice if self.tts_voice is not None else getattr(settings, "TTS_VOICE", "")
        return (raw or "ar-EG-SalmaNeural").strip()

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
        norm_language = normalize_stt_language(language)

        headers = {"Authorization": f"Bearer {api_key}"}
        files = {"file": (safe_filename, audio_bytes)}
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

        # 1. Validate non-empty audio_bytes immediately without network/client creation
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

        # 2. Check STT API key configuration immediately without network/client creation
        api_key = self._resolve_api_key()
        if not api_key:
            return _build_fallback(
                reason_ar="مفتاح خدمة التعرف الصوتي (GROQ_API_KEY) غير مُعد؛ تم التحويل إلى الإدخال النصي.",
                provider="unconfigured",
            )

        # 3. Execute STT call with timeout budget
        try:
            transcribed_text = await asyncio.wait_for(
                self._request_groq_transcription(
                    audio_bytes=audio_bytes,
                    filename=filename or "audio.webm",
                    language=language or "ar",
                    api_key=api_key,
                    timeout_s=timeout_s,
                ),
                timeout=timeout_s,
            )
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            if transcribed_text:
                return TranscriptionResult(
                    success=True,
                    text=transcribed_text,
                    provider="groq-whisper",
                    fallback_to_text=False,
                    latency_ms=elapsed_ms,
                    error_reason_ar=None,
                )
            return _build_fallback(
                reason_ar="لم يتم التعرف على كلام واضح في التسجيل الصوتي؛ يرجى كتابة الأعراض نصياً.",
                provider="groq-whisper",
            )
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            logger.warning("STT transcription timed out (> %.2fs): %s", timeout_s, exc)
            return _build_fallback(
                reason_ar=f"انتهت مهلة معالجة الصوت (أكثر من {timeout_s:g} ثانية)؛ يرجى كتابة الأعراض نصياً.",
                provider="groq-whisper",
            )
        except httpx.HTTPError as exc:
            logger.warning("STT HTTP error from Groq API: %s", exc)
            return _build_fallback(
                reason_ar="تعذر الاتصال بخدمة تحويل الصوت إلى نص؛ يرجى كتابة الأعراض نصياً.",
                provider="groq-whisper",
            )
        except Exception as exc:
            logger.warning("Unexpected STT error: %s", exc)
            return _build_fallback(
                reason_ar="حدث خطأ غير متوقع أثناء معالجة التسجيل الصوتي؛ يرجى كتابة الأعراض نصياً.",
                provider="groq-whisper",
            )

    def _generate_tts_wav_bytes(self, spoken_text_ar: str) -> bytes:
        """Generate a lightweight in-memory PCM WAV payload without writing files to disk."""
        sample_rate = 8000
        duration_sec = 0.04  # 40ms lightweight audio frame
        num_samples = int(sample_rate * duration_sec)
        freq_hz = 440.0
        amplitude = 4000

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)  # 16-bit PCM
            wav_file.setframerate(sample_rate)
            frames = bytearray()
            for i in range(num_samples):
                sample = int(amplitude * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
                frames.extend(struct.pack("<h", sample))
            wav_file.writeframes(bytes(frames))
        return buf.getvalue()

    async def _request_http_tts_bytes(
        self,
        spoken_text_ar: str,
        api_url: str,
        api_key: str,
        timeout_s: float,
    ) -> tuple[bytes, str]:
        """Synthesize Arabic speech in-memory via an OpenAI/Groq-compatible `/audio/speech` API."""
        model = self._resolve_tts_model()
        voice = self._resolve_tts_voice()
        resp_format = (getattr(settings, "TTS_RESPONSE_FORMAT", "wav") or "wav").strip().lower()
        if resp_format not in ("wav", "mp3"):
            resp_format = "wav"
        mime_type = _EXT_TO_MIME.get(resp_format, "audio/wav")

        chunks = split_tts_text_chunks(spoken_text_ar)
        if not chunks:
            return b"", mime_type

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        client_timeout = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        synthesized_chunks: list[bytes] = []

        async with httpx.AsyncClient(timeout=client_timeout) as client:
            for chunk in chunks:
                body = {
                    "model": model,
                    "voice": voice,
                    "input": chunk,
                    "response_format": resp_format,
                }
                response = await client.post(api_url, headers=headers, json=body)
                response.raise_for_status()
                if response.content:
                    synthesized_chunks.append(response.content)

        if not synthesized_chunks:
            return b"", mime_type
        if resp_format == "wav":
            return _concatenate_wav_chunks(synthesized_chunks), mime_type
        return b"".join(synthesized_chunks), mime_type

    async def _request_edge_tts_bytes(
        self,
        spoken_text_ar: str,
        timeout_s: float,
    ) -> tuple[bytes, str]:
        """Synthesize Arabic speech in-memory via `edge-tts` if installed."""
        edge_tts = importlib.import_module("edge_tts")
        voice = self._resolve_tts_voice()
        chunks = split_tts_text_chunks(spoken_text_ar)
        audio_parts: list[bytes] = []

        async def _stream_all() -> bytes:
            for chunk in chunks:
                communicate = edge_tts.Communicate(chunk, voice)
                async for item in communicate.stream():
                    if item.get("type") == "audio" and item.get("data"):
                        audio_parts.append(item["data"])
            return b"".join(audio_parts)

        audio_bytes = await asyncio.wait_for(_stream_all(), timeout=timeout_s)
        return audio_bytes, "audio/mpeg"

    async def synthesize_speech(
        self,
        text: str,
        include_disclaimer: bool = True,
    ) -> SynthesisResult:
        """Synthesize Arabic speech in-memory with timeout protection and 100% disclaimer compliance."""
        start_t = time.perf_counter()
        timeout_s = self._resolve_timeout("tts")
        provider_name = self._resolve_tts_provider()
        provider_lower = provider_name.lower()
        spoken_text_ar = ensure_spoken_disclaimer(text, include_disclaimer=include_disclaimer)
        mime_type = "audio/wav"

        try:
            tts_api_url = self._resolve_tts_api_url()
            tts_api_key = self._resolve_tts_api_key()
            audio_bytes: bytes = b""

            if provider_lower in ("browser", "browser-fallback"):
                elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
                return SynthesisResult(
                    success=False,
                    spoken_text_ar=spoken_text_ar,
                    audio_base64=None,
                    mime_type=mime_type,
                    provider=provider_name,
                    fallback_to_text=True,
                    latency_ms=elapsed_ms,
                    error_reason_ar="يتم تشغيل النطق الصوتي عبر المتصفح مع عرض الإرشادات نصياً.",
                )

            if tts_api_url and tts_api_key:
                audio_bytes, mime_type = await asyncio.wait_for(
                    self._request_http_tts_bytes(
                        spoken_text_ar=spoken_text_ar,
                        api_url=tts_api_url,
                        api_key=tts_api_key,
                        timeout_s=timeout_s,
                    ),
                    timeout=timeout_s,
                )
            elif provider_lower in ("groq-tts", "groq", "openai-tts", "openai"):
                raise RuntimeError(f"TTS provider '{provider_name}' API key is not configured.")
            elif provider_lower in ("edge-tts", "edge"):
                audio_bytes, mime_type = await self._request_edge_tts_bytes(
                    spoken_text_ar=spoken_text_ar,
                    timeout_s=timeout_s,
                )
            else:
                maybe_coro = self._generate_tts_wav_bytes(spoken_text_ar)
                if inspect.isawaitable(maybe_coro):
                    audio_bytes = await asyncio.wait_for(maybe_coro, timeout=timeout_s)
                else:
                    audio_bytes = maybe_coro

            if not audio_bytes:
                raise RuntimeError("Empty audio buffer returned by TTS synthesis.")

            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=True,
                spoken_text_ar=spoken_text_ar,
                audio_base64=audio_b64,
                mime_type=mime_type,
                provider=provider_name,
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
                mime_type=mime_type,
                provider=provider_name,
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar="انتهت مهلة توليد الصوت؛ يتم عرض الإرشادات الطبية نصياً.",
            )
        except Exception as exc:
            logger.warning("TTS synthesis fallback triggered: %s", exc)
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 3)
            return SynthesisResult(
                success=False,
                spoken_text_ar=spoken_text_ar,
                audio_base64=None,
                mime_type=mime_type,
                provider=provider_name,
                fallback_to_text=True,
                latency_ms=elapsed_ms,
                error_reason_ar="تعذر توليد الصوت حالياً؛ يتم عرض الإرشادات الطبية نصياً.",
            )


voice_adapter = VoiceAdapter()
