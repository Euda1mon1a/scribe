#!/usr/bin/env python3
"""Head-to-head ASR benchmark: Parakeet TDT vs Cohere Transcribe."""

import sys
import time
from pathlib import Path

# ── CLI ──────────────────────────────────────────────────────────────
if len(sys.argv) < 2:
    print("Usage: python benchmark_asr.py <audio_file> [--long]")
    sys.exit(1)

audio_path = Path(sys.argv[1]).expanduser().resolve()
long_mode = "--long" in sys.argv

if not audio_path.exists():
    print(f"File not found: {audio_path}")
    sys.exit(1)

print(f"Audio: {audio_path} ({audio_path.stat().st_size / 1e6:.1f} MB)")
print("=" * 70)

# ── Parakeet TDT ────────────────────────────────────────────────────
print("\n[1/2] Parakeet TDT 0.6B (MLX)")
print("-" * 40)

import shutil
import subprocess
import tempfile

import mlx.core as mx
from parakeet_mlx import from_pretrained, DecodingConfig, Greedy


def get_duration(path: Path) -> float:
    if not shutil.which("ffprobe"):
        return 0.0
    r = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    return float(r.stdout.strip()) if r.returncode == 0 else 0.0


def prepare_audio(input_path: Path) -> tuple[Path, bool]:
    ext = input_path.suffix.lower()
    if ext in {".wav", ".flac", ".ogg", ".mp3"}:
        return input_path, False
    if shutil.which("ffmpeg"):
        wav_path = Path(tempfile.mktemp(suffix=".wav"))
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(input_path),
             "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
             str(wav_path)],
            capture_output=True, check=True,
        )
        return wav_path, True
    return input_path, False


t0 = time.perf_counter()
parakeet_model = from_pretrained("mlx-community/parakeet-tdt-0.6b-v3")
t_load_p = time.perf_counter() - t0
print(f"  Model load: {t_load_p:.1f}s")

wav_path, is_temp = prepare_audio(audio_path)
duration = get_duration(wav_path) or get_duration(audio_path)
print(f"  Audio duration: {duration:.1f}s")

t0 = time.perf_counter()
parakeet_result = parakeet_model.transcribe(
    wav_path,
    dtype=mx.bfloat16,
    decoding_config=DecodingConfig(decoding=Greedy()),
    chunk_duration=120.0,
    overlap_duration=15.0,
)
t_infer_p = time.perf_counter() - t0

if is_temp:
    wav_path.unlink(missing_ok=True)

parakeet_text = parakeet_result.text.strip()
print(f"  Inference: {t_infer_p:.1f}s (RTF: {t_infer_p / max(duration, 0.1):.3f})")
print(f"  Words: {len(parakeet_text.split())}")
print(f"  Text: {parakeet_text[:300]}{'...' if len(parakeet_text) > 300 else ''}")

# ── Cohere Transcribe ───────────────────────────────────────────────
print(f"\n[2/2] Cohere Transcribe 2B (torch/MPS)")
print("-" * 40)

import torch
from transformers import AutoProcessor, AutoModelForSpeechSeq2Seq

COHERE_MODEL_ID = "CohereLabs/cohere-transcribe-03-2026"
device = "mps" if torch.backends.mps.is_available() else "cpu"

t0 = time.perf_counter()
cohere_processor = AutoProcessor.from_pretrained(COHERE_MODEL_ID, trust_remote_code=True)
cohere_model = AutoModelForSpeechSeq2Seq.from_pretrained(
    COHERE_MODEL_ID, trust_remote_code=True,
).to(device)
cohere_model.eval()
t_load_c = time.perf_counter() - t0
print(f"  Model load: {t_load_c:.1f}s")

# Convert to WAV if needed (soundfile can't read m4a)
cohere_wav, cohere_is_temp = prepare_audio(audio_path)

t0 = time.perf_counter()
cohere_texts = cohere_model.transcribe(
    processor=cohere_processor,
    audio_files=[str(cohere_wav)],
    language="en",
)
cohere_text = cohere_texts[0].strip()
t_infer_c = time.perf_counter() - t0

if cohere_is_temp:
    cohere_wav.unlink(missing_ok=True)

print(f"  Inference: {t_infer_c:.1f}s (RTF: {t_infer_c / max(duration, 0.1):.3f})")
print(f"  Words: {len(cohere_text.split())}")
print(f"  Text: {cohere_text[:300]}{'...' if len(cohere_text) > 300 else ''}")

# ── MedGemma Medical Term Correction ────────────────────────────────
import httpx

MEDGEMMA_URL = "http://127.0.0.1:8086/v1/chat/completions"
MEDGEMMA_MODEL = "mlx-community/medgemma-1.5-4b-it-4bit"

CORRECTION_PROMPT = """You are a medical transcription editor. Given an ASR transcript of a clinical encounter, correct ONLY medical terminology errors while preserving every other word exactly as-is.

Common ASR errors to fix:
- Misheard medical terms (e.g., "oscillation" → "auscultation", "scleral" when context is pulmonary)
- Garbled drug names, anatomy terms, procedure names
- Medical abbreviations that were expanded incorrectly

Rules:
1. ONLY fix medical terminology. Do not rephrase, reorganize, or add content.
2. If unsure whether a word is wrong, leave it unchanged.
3. Return ONLY the corrected transcript, nothing else. No explanations.

TRANSCRIPT:
{transcript}

CORRECTED TRANSCRIPT:"""


def medgemma_correct(transcript: str) -> tuple[str, float]:
    """Send transcript to MedGemma for medical term correction. Returns (text, time)."""
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(
                MEDGEMMA_URL,
                json={
                    "model": MEDGEMMA_MODEL,
                    "messages": [{"role": "user", "content": CORRECTION_PROMPT.format(transcript=transcript)}],
                    "max_tokens": 1024,
                    "temperature": 0.1,
                },
            )
            resp.raise_for_status()
            import re
            content = resp.json()["choices"][0]["message"]["content"]
            content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL)
            return content.strip(), time.perf_counter() - t0
    except Exception as e:
        print(f"  MedGemma error: {e}")
        return transcript, time.perf_counter() - t0


print(f"\n[3/3] MedGemma 4B Medical Term Correction")
print("-" * 40)

parakeet_corrected, t_med_p = medgemma_correct(parakeet_text)
print(f"  Parakeet correction: {t_med_p:.1f}s")
print(f"  Text: {parakeet_corrected[:300]}{'...' if len(parakeet_corrected) > 300 else ''}")

cohere_corrected, t_med_c = medgemma_correct(cohere_text)
print(f"  Cohere correction:   {t_med_c:.1f}s")
print(f"  Text: {cohere_corrected[:300]}{'...' if len(cohere_corrected) > 300 else ''}")

# ── Comparison ──────────────────────────────────────────────────────
print("\n" + "=" * 70)
print("COMPARISON — Raw ASR")
print("=" * 70)
print(f"  {'Metric':<25} {'Parakeet TDT':>15} {'Cohere Transcribe':>18}")
print(f"  {'-' * 25} {'-' * 15} {'-' * 18}")
print(f"  {'Model size':<25} {'0.6B':>15} {'2B':>18}")
print(f"  {'Backend':<25} {'MLX (Apple Si)':>15} {'torch (MPS)':>18}")
print(f"  {'Load time':<25} {t_load_p:>14.1f}s {t_load_c:>17.1f}s")
print(f"  {'Inference time':<25} {t_infer_p:>14.1f}s {t_infer_c:>17.1f}s")
rtf_p = t_infer_p / max(duration, 0.1)
rtf_c = t_infer_c / max(duration, 0.1)
print(f"  {'RTF (lower=faster)':<25} {rtf_p:>14.3f} {rtf_c:>17.3f}")
print(f"  {'Word count':<25} {len(parakeet_text.split()):>15} {len(cohere_text.split()):>18}")

print(f"\n  COMPARISON — After MedGemma Correction")
print(f"  {'-' * 25} {'-' * 15} {'-' * 18}")
print(f"  {'Correction time':<25} {t_med_p:>14.1f}s {t_med_c:>17.1f}s")
print(f"  {'Total pipeline':<25} {t_infer_p + t_med_p:>14.1f}s {t_infer_c + t_med_c:>17.1f}s")
print(f"  {'Words (corrected)':<25} {len(parakeet_corrected.split()):>15} {len(cohere_corrected.split()):>18}")

# Save outputs for manual comparison
out_dir = Path("/Users/aaronmontgomery/Documents/scribe-output/benchmark")
out_dir.mkdir(parents=True, exist_ok=True)
stem = audio_path.stem
(out_dir / f"{stem}_parakeet_raw.txt").write_text(parakeet_text)
(out_dir / f"{stem}_parakeet_medgemma.txt").write_text(parakeet_corrected)
(out_dir / f"{stem}_cohere_raw.txt").write_text(cohere_text)
(out_dir / f"{stem}_cohere_medgemma.txt").write_text(cohere_corrected)
print(f"\n  Outputs saved to: {out_dir}/")
print(f"    diff {stem}_parakeet_raw.txt {stem}_parakeet_medgemma.txt")
print(f"    diff {stem}_cohere_raw.txt {stem}_cohere_medgemma.txt")
