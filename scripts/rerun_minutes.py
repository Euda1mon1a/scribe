"""One-shot minutes regeneration against an existing scribe-output .md.

Usage:
    SCRIBE_LLM_MODEL=mlx-community/gemma-4-31b-it-4bit \
    SCRIBE_LLM_URL=http://127.0.0.1:8085/v1/chat/completions \
    .venv/bin/python scripts/rerun_minutes.py <existing-md> [--suffix MODELTAG]

Extracts the transcript section (`## Transcript`) from the input file and
regenerates minutes via the configured LLM. Writes a sibling file with a
_<suffix>.md extension so the original stays intact for comparison.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.minutes import generate_minutes  # noqa: E402
from backend.roster import get_roster_context  # noqa: E402


def extract_transcript(md: str) -> str:
    match = re.search(r"^## Transcript\s*\n", md, flags=re.MULTILINE)
    if not match:
        raise SystemExit("No '## Transcript' section found in input file.")
    return md[match.end():].strip()


def extract_header_field(md: str, label: str) -> str | None:
    match = re.search(rf"^\*\*{label}:\*\*\s+(.+)$", md, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path, help="Existing scribe-output .md file")
    parser.add_argument("--suffix", default="rerun", help="Filename suffix for the new output")
    args = parser.parse_args()

    text = args.input.read_text(encoding="utf-8")
    transcript = extract_transcript(text)
    recording_date = extract_header_field(text, "Recorded")
    source = extract_header_field(text, "Source") or args.input.name

    metadata = {"recording_date": recording_date, "title": None, "artist": None}
    print(f"input:   {args.input}")
    print(f"source:  {source}")
    print(f"recording_date: {recording_date}")
    print(f"transcript chars: {len(transcript)}")
    roster = await get_roster_context()
    print(f"roster chars: {len(roster)}")

    print("calling LLM...")
    minutes_text, meeting_type, title = await generate_minutes(transcript, metadata=metadata)
    print(f"meeting_type: {meeting_type}")
    print(f"title: {title}")
    print(f"minutes chars: {len(minutes_text)}")

    out_path = args.input.with_name(f"{args.input.stem}_{args.suffix}.md")
    out_path.write_text(
        f"# {title or args.input.stem} ({args.suffix})\n\n"
        f"**Source:** {source}\n\n"
        f"**Recorded:** {recording_date}\n\n"
        f"**Meeting Type:** {meeting_type}\n\n"
        f"## Minutes\n\n{minutes_text}\n",
        encoding="utf-8",
    )
    print(f"wrote: {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
