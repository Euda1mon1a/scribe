"""APE memo compilation PoC.

Pulls APE Part I slides + APE Part III scribed minutes + optional prior-year memo
and asks the configured LLM to synthesize into the Army GME memorandum format.

Usage:
    SCRIBE_LLM_URL=http://127.0.0.1:8084/v1/chat/completions \
    SCRIBE_LLM_MODEL=mlx-community/gemma-4-31b-it-4bit \
    .venv/bin/python scripts/compile_ape.py \
        --part1 "/path/to/APE Part 1.pptx" \
        --part3 "/path/to/scribe-output/...APE...md" \
        --prior "/path/to/2025 FM APE Minutes.pdf" \
        --ay "AY 25-26" \
        --out "/path/to/APE-AY25-26-memo.md"
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def extract_pptx(path: Path) -> str:
    from pptx import Presentation
    p = Presentation(str(path))
    out: list[str] = []
    for i, slide in enumerate(p.slides, 1):
        out.append(f"\n--- Slide {i} ---")
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    t = "".join(r.text for r in para.runs).strip()
                    if t:
                        out.append(t)
    return "\n".join(out).strip()


def extract_pdf(path: Path) -> str:
    r = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=False)
    return (r.stdout or "").strip()


PROMPT = """You are compiling the Annual Program Evaluation (APE) memorandum for the Tripler Family Medicine Residency Program ({ay}). Produce a completed memo in the Army GME memorandum format (shown below as a style reference from last year).

Use the three input sources to populate the memo:
1. PART I (SWOT analysis, mission, overall program overview — extracted from slides)
2. PART III (proposal-level meeting minutes with votes and decisions — from the voting session recording)
3. PRIOR-YEAR MEMO (style + tone reference ONLY — do not copy its content verbatim, but follow the same structure, voice, and level of detail)

Rules:
- If a required section has no data in the inputs, write "[DATA PLACEHOLDER: <what's needed>]" rather than fabricating numbers or narrative.
- Use the prior-year memo for the header format (MCHK-FMR, MEMORANDUM FOR, SUBJECT lines).
- For Part 2 content (resident/faculty performance data, graduate board pass rates, etc.), if it's not in Parts I or III, mark it as a placeholder.
- Attendees should come from Part III (the APE Part III meeting). Match the rank/position format of the prior-year memo.
- Decisions Made in Part III become the "Areas for improvement" action plans where applicable.
- Do not invent data. Prefer accurate-with-gaps to invented-but-complete.
- Output pure Markdown. No code fences around the whole thing.

=== TEMPLATE STRUCTURE (from the official blank template) ===

MCHK-[Office symbol]                                                         Date

MEMORANDUM FOR Director of Medical Education / Designated Institutional Official
SUBJECT: Annual Evaluation of [name of program] Residency or Fellowship Curriculum

1. Purpose: Document the annual formal, systematic evaluation of the [name and category of program] curriculum.
2. Meeting [date, location, start/end time]. Attendance: a. Teaching faculty, b. Residents, c. Others.
3. Methodology and materials used: a. Team description + 4 focus areas (resident perf, faculty dev/perf, graduate perf, program quality). b. Evaluation team participants. c. Inputs considered (ACGME accreditation letter, GMEC internal review, written evaluations).
4. Results: a. Resident performance (aggregate data + areas for improvement + action plans). b. Graduate performance (survey results, board pass rates + action plans). c. Faculty development and performance (assessment methods, faculty dev activities, scholarship + action plans). d. Program quality (measures, resident/faculty feedback + action plans).
5. Faculty approval statement.
Signature block of Program Director.

=== PRIOR-YEAR MEMO (style reference — AY 24-25) ===

{prior_year}

=== INPUT: APE PART I — SWOT / Program Overview (slides) ===

{part1}

=== INPUT: APE PART III — Proposal Voting Session (scribed minutes) ===

{part3}
{supporting_block}
=== NOW PRODUCE THE {ay} APE MEMORANDUM ===
"""


def extract_any(path: Path) -> str:
    """Extract text from .pdf, .pptx, or .md/.txt. Returns plain text."""
    suffix = path.suffix.lower()
    if suffix == ".pptx":
        return extract_pptx(path)
    if suffix == ".pdf":
        return extract_pdf(path)
    return path.read_text(encoding="utf-8", errors="replace")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part1", type=Path, required=True, help="APE Part 1 slides (.pptx)")
    ap.add_argument("--part3", type=Path, required=True, help="Scribed APE Part III minutes (.md)")
    ap.add_argument("--prior", type=Path, help="Prior-year completed memo (.pdf)")
    ap.add_argument("--supporting", type=Path, action="append", default=[],
                    help="Additional data source (.pdf, .pptx, .md). Pass multiple times. "
                         "E.g. Faculty Survey, Resident Survey, Wellbeing, ITE scores, board pass data.")
    ap.add_argument("--ay", required=True, help='Academic year, e.g. "AY 25-26"')
    ap.add_argument("--out", type=Path, required=True, help="Output path for compiled memo (.md)")
    ap.add_argument("--docx", type=Path, help="Also write a .docx via pandoc (optional --reference-doc)")
    ap.add_argument("--reference-doc", type=Path, help="Reference .docx to preserve styling when writing --docx")
    args = ap.parse_args()

    llm_url = os.environ.get("SCRIBE_LLM_URL", "").strip()
    llm_model = os.environ.get("SCRIBE_LLM_MODEL", "").strip()
    llm_timeout = float(os.environ.get("SCRIBE_LLM_TIMEOUT", "1800"))
    max_tokens = int(os.environ.get("SCRIBE_LLM_MAX_TOKENS", "16384"))
    if not llm_url or not llm_model:
        raise SystemExit("Set SCRIBE_LLM_URL and SCRIBE_LLM_MODEL in env.")

    part1_text = extract_pptx(args.part1)
    part3_text = args.part3.read_text(encoding="utf-8")
    prior_text = extract_pdf(args.prior) if args.prior and args.prior.exists() else "[No prior-year memo provided]"

    print(f"Part I: {len(part1_text)} chars")
    print(f"Part III: {len(part3_text)} chars")
    print(f"Prior year: {len(prior_text)} chars")
    if len(prior_text) > 12000:
        prior_text = prior_text[:12000] + "\n\n[...prior year truncated for prompt size...]"

    supporting_blocks: list[str] = []
    # Cap each supporting doc so the total prompt stays manageable
    per_doc_cap = int(os.environ.get("SCRIBE_APE_SUPPORTING_CAP", "8000"))
    for sp in args.supporting:
        if not sp.exists():
            print(f"WARNING: supporting file not found: {sp}")
            continue
        text = extract_any(sp)
        if len(text) > per_doc_cap:
            text = text[:per_doc_cap] + f"\n\n[...truncated from {len(text)} chars...]"
        supporting_blocks.append(
            f"\n=== INPUT: SUPPORTING DATA — {sp.name} ===\n\n{text}"
        )
        print(f"Supporting {sp.name}: {len(text)} chars")
    supporting_block = "\n".join(supporting_blocks)

    prompt = PROMPT.format(
        ay=args.ay, prior_year=prior_text, part1=part1_text,
        part3=part3_text, supporting_block=supporting_block,
    )
    print(f"Prompt: {len(prompt)} chars, calling {llm_model}...")

    async with httpx.AsyncClient(timeout=llm_timeout) as client:
        resp = await client.post(
            llm_url,
            json={
                "model": llm_model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "temperature": 0.2,
            },
        )
        resp.raise_for_status()
        data = resp.json()

    message = data["choices"][0].get("message", {})
    finish = data["choices"][0].get("finish_reason")
    content = message.get("content") or message.get("reasoning") or ""
    if finish == "length":
        print(f"WARNING: output cut at max_tokens={max_tokens}; consider raising SCRIBE_LLM_MAX_TOKENS")
    print(f"finish: {finish}, output: {len(content)} chars")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(content.strip() + "\n", encoding="utf-8")
    print(f"wrote: {args.out}")

    if args.docx:
        args.docx.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["pandoc", str(args.out), "-o", str(args.docx), "--from=markdown", "--to=docx"]
        if args.reference_doc and args.reference_doc.exists():
            cmd.append(f"--reference-doc={args.reference_doc}")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"pandoc failed: {r.stderr.strip()}")
        else:
            print(f"wrote: {args.docx}")


if __name__ == "__main__":
    asyncio.run(main())
