"""Fault-Tolerant Bi-Directional Voice Adapter package for ShefaGuide AI."""

from __future__ import annotations

from app.voice.adapter import (
    SynthesisResult,
    TranscriptionResult,
    VoiceAdapter,
    VoiceSynthesizeRequest,
    VoiceTranscribeRequest,
    VoiceTriageRequest,
    VoiceTriageResponse,
    decode_audio_base64,
    detect_audio_format,
    ensure_spoken_disclaimer,
    normalize_audio_filename,
    normalize_stt_language,
    split_tts_text_chunks,
    voice_adapter,
)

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
