"""
Speech-to-text transcription service supporting local Whisper and Sarvam AI Batch API.
"""
import json
import logging
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from app.config import settings
from app.models import TranscriptLine


logger = logging.getLogger(__name__)
_whisper_model = None


def _get_whisper_model(model_name: str = "base"):
    global _whisper_model
    if _whisper_model is None:
        import whisper
        _whisper_model = whisper.load_model(model_name)
    return _whisper_model


def _classify_speaker_role(text: str) -> str:
    """
    Lightweight heuristic classification of speaker role from a single segment.

    Returns one of: "Doctor", "Patient", "Caregiver", "Unknown".

    We prefer the AI (Gemini) when available, and fall back to heuristics when it
    cannot classify (or when the API key is missing).
    """
    t = (text or "").strip()
    if not t:
        return "Unknown"

    # Prefer Gemini when configured; if it returns Unknown, use heuristics.
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        role = _classify_speaker_with_gemini(text, gemini_key)
        if role in {"Doctor", "Patient", "Caregiver"}:
            return role

    lower = t.lower()

    # Doctor self-identification or clear clinician narration about "the patient"
    doctor_markers = [
        "i am the doctor",
        "i'm the doctor",
        "this is the doctor",
        "as the doctor",
        "as a doctor",
    ]
    if any(m in lower for m in doctor_markers):
        return "Doctor"
    if "dr " in lower or "doctor " in lower and "patient" in lower:
        return "Doctor"

    # Caregiver: mentions of "my mother/father/child" etc.
    caregiver_markers = [
        "my mother",
        "my father",
        "my dad",
        "my mom",
        "my son",
        "my daughter",
        "my child",
        "my wife",
        "my husband",
    ]
    if any(m in lower for m in caregiver_markers):
        return "Caregiver"

    # Doctor or caregiver talking *about* the patient in third person.
    # If "patient" is explicitly mentioned without first-person "i have", assume Doctor.
    if "patient" in lower and "i have" not in lower and "i am having" not in lower:
        return "Doctor"

    # Patient speaking in first person about their own symptoms.
    patient_markers = [
        "i am having",
        "i'm having",
        "i have",
        "i am suffering from",
        "i'm suffering from",
        "i feel",
        "i am feeling",
        "i'm feeling",
        "i am experiencing",
        "i'm experiencing",
    ]
    if any(m in lower for m in patient_markers):
        return "Patient"

    # Sentences like "This is <name> ..." or "My name is <name> ..." are usually
    # patients introducing themselves (unless explicitly marked as doctor or caregiver).
    if lower.startswith("this is ") and "doctor" not in lower and "dr " not in lower:
        return "Patient"
    if lower.startswith("my name is "):
        return "Patient"

    return "Unknown"


def _classify_speaker_with_gemini(text: str, api_key: str, model: str = "gemini-2.0-flash") -> str:
    """
    Ask Gemini to classify who is speaking in a single utterance.

    Returns one of: "Doctor", "Patient", "Caregiver", "Unknown".
    """
    utterance = (text or "").strip()
    if not utterance:
        return "Unknown"

    prompt = f"""
You are labeling who is speaking in a clinical conversation.

ROLES:
- Doctor: clinician, emergency physician, nurse, or hospital staff asking questions or describing findings.
- Patient: the person receiving care, speaking in first person about their own symptoms.
- Caregiver: family member or bystander (e.g. "my mother", "my son", "my father").

Given ONE utterance, choose exactly one role: "Doctor", "Patient", or "Caregiver".
If it is impossible to tell, return "Unknown".

Return ONLY JSON like: {{"role": "Doctor"}}.

Utterance:
{utterance}
""".strip()

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }

    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
        j = json.loads(raw)

        text_resp = ""
        candidates = j.get("candidates") or []
        if candidates:
            parts = (((candidates[0].get("content") or {}).get("parts")) or [])
            if parts and isinstance(parts[0], dict):
                text_resp = (parts[0].get("text") or "").strip()

        if not text_resp:
            return "Unknown"

        # Some models may wrap JSON in ``` fences
        if "```" in text_resp:
            text_resp = text_resp.split("```")[1]
            if text_resp.strip().lower().startswith("json"):
                text_resp = text_resp.strip()[4:].strip()

        data = json.loads(text_resp)
        role = (data.get("role") or "").strip().capitalize()
        if role in {"Doctor", "Patient", "Caregiver"}:
            return role
        return "Unknown"
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError, ValueError):
        return "Unknown"


def _format_timestamp(start_seconds: Optional[float | int]) -> str:
    """Format seconds into MM:SS or HH:MM:SS."""
    if start_seconds is None:
        return "00:00"
    try:
        total_secs = max(0, int(float(start_seconds)))
    except (TypeError, ValueError):
        return "00:00"
    mins, secs = divmod(total_secs, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _parse_sarvam_output(data: Any) -> list[TranscriptLine]:
    """
    Parse Sarvam Batch API JSON output into TranscriptLine items.

    Preference order:
    1. diarized_transcript.entries
    2. segments
    3. top-level transcript
    """
    if not isinstance(data, dict):
        raise ValueError("Malformed Sarvam output: expected JSON object")

    lines: list[TranscriptLine] = []

    diarized = data.get("diarized_transcript")
    entries = diarized.get("entries") if isinstance(diarized, dict) else None
    if isinstance(entries, list) and entries:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            text = (entry.get("transcript") or entry.get("text") or "").strip()
            if not text:
                continue
            ts = _format_timestamp(entry.get("start_time_seconds", entry.get("start")))
            lines.append(
                TranscriptLine(
                    id=len(lines) + 1,
                    text=text,
                    speaker=_classify_speaker_role(text),
                    timestamp=ts,
                )
            )
        return lines

    segments = data.get("segments")
    if isinstance(segments, list) and segments:
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            text = (seg.get("text") or seg.get("transcript") or "").strip()
            if not text:
                continue
            ts = _format_timestamp(seg.get("start", seg.get("start_time_seconds")))
            lines.append(
                TranscriptLine(
                    id=len(lines) + 1,
                    text=text,
                    speaker=_classify_speaker_role(text),
                    timestamp=ts,
                )
            )
        return lines

    if "transcript" in data and isinstance(data.get("transcript"), str):
        text = data["transcript"].strip()
        if not text:
            return []
        return [
            TranscriptLine(
                id=1,
                text=text,
                speaker=_classify_speaker_role(text),
                timestamp="00:00",
            )
        ]

    if isinstance(entries, list) or isinstance(segments, list):
        return []

    raise ValueError("Malformed Sarvam output: missing diarized_transcript, segments, and transcript")


def _transcribe_with_sarvam_path(
    audio_path: Path,
    *,
    api_key: str,
    model: str,
    mode: str,
    poll_interval: int,
    timeout_seconds: int,
) -> list[TranscriptLine]:
    """Run Sarvam Batch speech-to-text on a local audio file and parse results."""
    from sarvamai import SarvamAI

    client = SarvamAI(api_subscription_key=api_key)
    job = client.speech_to_text_job.create_job(
        model=model,
        mode=mode,
        with_diarization=True,
        timestamp_granularity="segment",
    )

    if not job.upload_files(file_paths=[str(audio_path)]):
        raise RuntimeError("Sarvam Batch API failed to upload audio file")

    job.start()
    job.wait_until_complete(poll_interval=poll_interval, timeout=timeout_seconds)

    if job.is_failed():
        file_results = None
        try:
            file_results = job.get_file_results()
        except Exception:
            pass
        raise RuntimeError(f"Sarvam Batch job failed (details={file_results})")

    with tempfile.TemporaryDirectory() as output_dir:
        if not job.download_outputs(output_dir=output_dir):
            raise RuntimeError("Sarvam Batch API failed to download job outputs")

        json_files = sorted(Path(output_dir).glob("*.json"))
        if not json_files:
            raise RuntimeError("Sarvam Batch job completed without JSON output files")

        all_lines: list[TranscriptLine] = []
        for jf in json_files:
            raw_text = jf.read_text(encoding="utf-8")
            data = json.loads(raw_text)
            parsed = _parse_sarvam_output(data)
            for item in parsed:
                all_lines.append(
                    TranscriptLine(
                        id=len(all_lines) + 1,
                        text=item.text,
                        speaker=item.speaker,
                        timestamp=item.timestamp,
                    )
                )
        return all_lines


def transcribe_audio(
    audio_path: Path,
    *,
    model_name: str = "base",
) -> list[TranscriptLine]:
    """
    Transcribe audio file with Whisper **in translation mode**.

    - Supports multilingual speech (e.g. English + Tamil) in the same recording.
    - Whisper auto-detects the spoken language and **translates everything into
      standard English text**, so downstream extraction logic can stay language-agnostic.
    """
    model = _get_whisper_model(model_name)
    result = model.transcribe(
        str(audio_path),
        task="translate",
        fp16=False,
        no_speech_threshold=0.6,        # treat low-probability segments as silence
        logprob_threshold=-1.0,         # drop very low-confidence segments
        compression_ratio_threshold=2.4,  # filter out repetitive/noise-like output
        condition_on_previous_text=False,  # avoid propagating errors in noisy audio
    )
    segments = result.get("segments") or []
    lines: list[TranscriptLine] = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        ts = _format_timestamp(seg.get("start") or 0)
        speaker_role = _classify_speaker_role(text)

        lines.append(
            TranscriptLine(
                id=len(lines) + 1,
                text=text,
                speaker=speaker_role,  # Doctor / Patient / Caregiver / Unknown
                timestamp=ts,
            )
        )
    return lines


def transcribe_audio_bytes(
    audio_bytes: bytes,
    *,
    model_name: str = "base",
    filename_suffix: str = ".webm",
) -> list[TranscriptLine]:
    """Transcribe from in-memory audio bytes using the configured STT provider."""
    provider = (settings.transcription_provider or "whisper").strip().lower()
    if provider not in {"whisper", "sarvam"}:
        raise ValueError(f"Unsupported TRANSCRIPTION_PROVIDER: {settings.transcription_provider}")

    if provider == "sarvam":
        api_key = (settings.sarvam_api_key or "").strip()
        if not api_key:
            raise ValueError("SARVAM_API_KEY is required when TRANSCRIPTION_PROVIDER=sarvam")

    with tempfile.NamedTemporaryFile(suffix=filename_suffix, delete=False) as f:
        f.write(audio_bytes)
        path = Path(f.name)
    try:
        if provider == "whisper":
            logger.info("Transcription provider selected: whisper (model=%s)", model_name)
            return transcribe_audio(path, model_name=model_name)

        logger.info(
            "Transcription provider selected: sarvam (model=%s, mode=%s)",
            settings.sarvam_model,
            settings.sarvam_mode,
        )
        try:
            lines = _transcribe_with_sarvam_path(
                path,
                api_key=settings.sarvam_api_key.strip(),
                model=settings.sarvam_model,
                mode=settings.sarvam_mode,
                poll_interval=settings.sarvam_poll_interval,
                timeout_seconds=settings.sarvam_timeout_seconds,
            )
            logger.info("Sarvam transcription succeeded (segments=%d)", len(lines))
            return lines
        except Exception as sarvam_err:
            logger.warning("Sarvam transcription failed: %s", sarvam_err)
            if not settings.sarvam_fallback_to_whisper:
                raise RuntimeError(f"Sarvam transcription failed: {sarvam_err}") from sarvam_err
            logger.warning("Attempting Whisper fallback (model=%s)", model_name)
            try:
                return transcribe_audio(path, model_name=model_name)
            except Exception as whisper_err:
                raise RuntimeError(
                    f"Sarvam transcription failed ({sarvam_err}); Whisper fallback failed ({whisper_err})"
                ) from whisper_err
    finally:
        path.unlink(missing_ok=True)
