"""Local Speech-to-Text service using faster-whisper with FFmpeg decode fallback."""

from dataclasses import dataclass
from pathlib import Path
import subprocess
from threading import Lock
import tempfile
from faster_whisper import WhisperModel

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_lock = Lock()
_whisper_model: WhisperModel | None = None


class AudioTranscriptionError(RuntimeError):
    """Raised when uploaded audio cannot be decoded or transcribed cleanly."""


@dataclass(frozen=True)
class TranscriptionResult:
    """Result of local faster-whisper transcription."""

    transcript: str
    language: str
    duration_sec: float


def _get_whisper_model() -> WhisperModel:
    global _whisper_model
    if _whisper_model is None:
        with _lock:
            if _whisper_model is None:
                settings = get_settings()
                logger.info("Loading faster-whisper model: %s", settings.whisper_model_size)
                _whisper_model = WhisperModel(
                    settings.whisper_model_size,
                    device="cpu",
                    compute_type="int8",
                )
    return _whisper_model


def _run_transcribe(model: WhisperModel, audio_path: str) -> TranscriptionResult:
    segments, info = model.transcribe(audio_path, beam_size=5, vad_filter=True)
    transcript_parts = [seg.text.strip() for seg in segments if seg.text.strip()]
    transcript = " ".join(transcript_parts).strip()
    return TranscriptionResult(
        transcript=transcript,
        language=getattr(info, "language", "en") or "en",
        duration_sec=float(getattr(info, "duration", 0.0) or 0.0),
    )


def _transcode_to_wav(src_path: Path, dst_path: Path) -> None:
    """Decode browser-recorded WebM/Ogg/MP4 containers into 16kHz mono PCM WAV via ffmpeg."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(dst_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0 or not dst_path.exists() or dst_path.stat().st_size == 0:
        detail = (proc.stderr or "").strip()[:200] or f"ffmpeg exit code {proc.returncode}"
        raise AudioTranscriptionError(f"Audio file could not be decoded: {detail}")


def transcribe_audio_bytes(audio_bytes: bytes, suffix: str = ".webm") -> TranscriptionResult:
    """Transcribe recorded audio bytes locally using faster-whisper."""
    model = _get_whisper_model()

    tmp_path: Path | None = None
    wav_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp.flush()
            tmp_path = Path(tmp.name)

        try:
            return _run_transcribe(model, str(tmp_path))
        except Exception as primary_exc:
            logger.warning(
                "Primary faster-whisper decode failed for %s (%s); attempting ffmpeg WAV transcode.",
                suffix,
                type(primary_exc).__name__,
            )
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as wav_tmp:
                wav_path = Path(wav_tmp.name)
            try:
                _transcode_to_wav(tmp_path, wav_path)
                return _run_transcribe(model, str(wav_path))
            except AudioTranscriptionError:
                raise
            except Exception as fallback_exc:
                logger.exception("Audio transcription failed after ffmpeg fallback")
                raise AudioTranscriptionError(
                    "Unable to transcribe recorded audio. Please try recording again or use text fallback."
                ) from fallback_exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if wav_path is not None:
            wav_path.unlink(missing_ok=True)
