from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".mpeg", ".mpg"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".webm"}
# Formats Parakeet/soundfile can load directly without ffmpeg
DIRECT_AUDIO = {".wav", ".flac", ".ogg", ".mp3"}


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def get_duration(path: Path) -> float:
    if not shutil.which("ffprobe"):
        return 0.0
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    return float(result.stdout.strip()) if result.returncode == 0 else 0.0


def extract_audio(input_path: Path, output_path: Path | None = None) -> Path:
    if output_path is None:
        output_path = Path(tempfile.mktemp(suffix=".wav"))
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(input_path),
         "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
         str(output_path)],
        capture_output=True, check=True,
    )
    return output_path


def extract_metadata(path: Path) -> dict[str, str | None]:
    """Extract metadata from an audio/video file using ffprobe.

    Returns dict with recording_date (ISO 8601), title, and artist.
    Works especially well with Apple Voice Memos (.m4a) which embed
    creation_time and title tags.
    """
    if not shutil.which("ffprobe"):
        return {"recording_date": None, "title": None, "artist": None}

    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return {"recording_date": None, "title": None, "artist": None}

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"recording_date": None, "title": None, "artist": None}

    tags = data.get("format", {}).get("tags", {})

    # Apple Voice Memos use 'creation_time'; other containers may use 'date'
    raw_date = tags.get("creation_time") or tags.get("date") or tags.get("DATE")
    recording_date: str | None = None
    if raw_date:
        # Try parsing ISO 8601 (ffprobe typically gives "2026-04-10T14:30:00.000000Z")
        for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y"):
            try:
                recording_date = datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d %H:%M")
                break
            except ValueError:
                continue
        if recording_date is None:
            recording_date = raw_date  # preserve raw value if parsing fails

    title = tags.get("title") or tags.get("TITLE")
    artist = tags.get("artist") or tags.get("ARTIST")

    return {"recording_date": recording_date, "title": title, "artist": artist}


def prepare_audio(input_path: Path) -> tuple[Path, bool]:
    """Return (audio_path, is_temp).

    Parakeet's load_audio uses soundfile which handles WAV/FLAC/OGG natively.
    For other formats (M4A, MP4, etc.), convert via ffmpeg if available.
    If ffmpeg isn't available, pass through and let Parakeet try anyway.
    """
    ext = input_path.suffix.lower()

    # WAV and other directly-supported formats — pass through
    if ext in DIRECT_AUDIO:
        return input_path, False

    # Video files or non-direct audio — need ffmpeg
    if has_ffmpeg():
        wav_path = extract_audio(input_path)
        return wav_path, True

    # No ffmpeg — pass through and hope Parakeet can handle it
    return input_path, False
