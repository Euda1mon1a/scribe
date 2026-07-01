from __future__ import annotations

import logging
import os
import re
import subprocess
import time

import httpx

from backend.rag import get_rag_context, make_query_from_transcript
from backend.roster import get_roster_context

logger = logging.getLogger(__name__)

# --- Configuration (all overridable via environment) ---
# LLM for minutes generation (any OpenAI-compatible endpoint)
QWEN_URL = os.environ.get("SCRIBE_LLM_URL", "http://127.0.0.1:18080/v1/chat/completions")
QWEN_MODEL = os.environ.get("SCRIBE_LLM_MODEL", "mlx-community/Qwen3.5-35B-A3B-4bit")

# SSH tunnel to remote LLM (set SCRIBE_LLM_HOST to enable auto-tunnel, e.g. "mini")
LLM_HOST = os.environ.get("SCRIBE_LLM_HOST", "")  # empty = no tunnel, use LLM_URL directly
LLM_REMOTE_PORT = int(os.environ.get("SCRIBE_LLM_REMOTE_PORT", "8080"))
LLM_LOCAL_PORT = int(os.environ.get("SCRIBE_LLM_LOCAL_PORT", "18080"))

# RAG context server (optional, for name/role correction in minutes)
RAG_URL = os.environ.get("SCRIBE_RAG_URL", "")  # empty = skip RAG

TIMEOUT = float(os.environ.get("SCRIBE_LLM_TIMEOUT", "300"))

_tunnel_proc: subprocess.Popen | None = None


def _ensure_tunnel() -> bool:
    """Ensure SSH tunnel to remote LLM is up. Returns True if LLM is reachable."""
    global _tunnel_proc

    # If no SSH host configured, assume LLM_URL is directly reachable
    if not LLM_HOST:
        return True

    # Check if tunnel is already working
    if _tunnel_proc is not None and _tunnel_proc.poll() is None:
        return True

    # Check if port is already forwarded (maybe from another process)
    try:
        with httpx.Client(timeout=3) as c:
            r = c.get(f"http://127.0.0.1:{LLM_LOCAL_PORT}/v1/models")
            if r.status_code == 200:
                return True
    except Exception:
        pass

    # Start SSH tunnel
    logger.info("Starting SSH tunnel to %s (localhost:%d -> %s:%d)",
                LLM_HOST, LLM_LOCAL_PORT, LLM_HOST, LLM_REMOTE_PORT)
    try:
        _tunnel_proc = subprocess.Popen(
            ["ssh", "-N", "-L", f"{LLM_LOCAL_PORT}:127.0.0.1:{LLM_REMOTE_PORT}", LLM_HOST,
             "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=30",
             "-o", "ExitOnForwardFailure=yes"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        time.sleep(2)
        if _tunnel_proc.poll() is not None:
            stderr = _tunnel_proc.stderr.read().decode() if _tunnel_proc.stderr else ""
            logger.error("SSH tunnel failed: %s", stderr)
            _tunnel_proc = None
            return False
        logger.info("SSH tunnel established.")
        return True
    except Exception:
        logger.exception("Failed to start SSH tunnel")
        _tunnel_proc = None
        return False


async def _query_rag(query: str) -> str:
    """Query RAG server for context (names, roles, etc.). Returns empty string on failure or if disabled."""
    if not RAG_URL:
        return ""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                RAG_URL,
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "rag_search", "arguments": {"query": query, "top_k": 5}},
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("result", {}).get("content", [])
                if content:
                    return content[0].get("text", "")
    except Exception:
        logger.debug("RAG query failed (non-critical), proceeding without context")
    return ""


MINUTES_PROMPT = """You are an expert meeting-minutes writer for a Family Medicine residency program (Tripler Army Medical Center). Produce detailed, structured meeting minutes in Markdown from the transcript below.

{metadata_context}{attendee_context}{rag_context}Required sections, in order:
- **Date / Location** (use the recording date provided if available; infer location from context)
- **Meeting Type** (classify as one of: CCC, PEC, APE, Faculty Meeting, Didactics, Board Review, M&M, Journal Club, Grand Rounds, Huddle, Admin, Other)
- **Attendees** — Group as Faculty / Residents (by PGY level). Rules:
  - If a **confirmed attendee list** is provided above, use EXACTLY that list as the Attendees section — these are the people actually in the room. Correct spellings/roles using the roster, but do NOT add roster members who aren't on the confirmed list. (People come and go; this list is the roll call at the time minutes were generated.)
  - Otherwise, for **program-wide governance meetings** (APE, CCC, PEC, Faculty Meeting) with no confirmed list: attendance is assumed program-wide — list ALL faculty + residents from the roster above; if the transcript calls someone out as absent (e.g., "Dr. X is on night float", "Dr. Y is TDY") still list them but append "— absent (reason)". Add an "Others present" subsection with `[PLACEHOLDER: Others present — program coordinator, guests, observers]`.
  - For **smaller meetings** (Huddle, Admin, 1-on-1, Didactics) with no confirmed list: list only people the transcript names (who spoke or was addressed).
  - Always use the roster spellings and roles (don't invent). The roster is for spelling/role correction and for people **mentioned** in discussion — when a confirmed attendee list is provided it is NOT the attendee list.
- **Summary** (3-5 sentences — what was discussed, what was decided, what's next)
- **Agenda Items** — For each topic/proposal:
  - **Presenter:** Name the specific person who presented, inferred from transcript cues ("I'd like to present...", "Dr. X's proposal", "presented by..."). If unclear, say "unclear".
  - **Summary:** What was proposed or discussed
  - **Discussion highlights:** Specific arguments, numbers, alternatives raised — preserve quantitative detail (block counts, vote splits mid-discussion, specific dates mentioned)
  - **Vote / Outcome:** Exact vote counts if taken (e.g., "13 in favor, 4 opposed"); note recounts and any split votes across sub-items (e.g., separate PGY1/PGY2/PGY3 votes)
  - **Priority:** If the meeting ranked proposals, capture the ranking
- **Decisions Made** — Synthesized list of what was approved, rescinded, or deferred
- **Action Items** — Markdown table with columns: Task | Owner | Deadline (use "TBD" when unstated)
- **Next Steps / Follow-ups** — What happens between this meeting and the next

IMPORTANT: On the very first two lines of your response, output ONLY these tags:
MEETING_TYPE: <type>
TITLE: <6-10 word descriptive title capturing the main topic, suitable as a filename — no colons, slashes, or quotes>

Then output the full minutes below them.

Do not fabricate. Prefer accurate-with-gaps to invented-but-complete. Use the domain reference above to decode acronyms (FMIT, PCU, CCC, PEC, APE, ACGME, etc.) and understand scheduling policies in context. When the transcript is ambiguous about attribution, say so — don't guess.

---
TRANSCRIPT:
{transcript}
---

MEETING MINUTES:"""


def _parse_meta(content: str) -> tuple[str | None, str | None, str]:
    """Extract MEETING_TYPE and TITLE tags from LLM output. Returns (meeting_type, title, cleaned_content)."""
    meeting_type: str | None = None
    title: str | None = None
    lines = content.strip().split("\n")
    idx = 0
    while idx < len(lines) and idx < 3:
        stripped = lines[idx].strip()
        if stripped.startswith("MEETING_TYPE:"):
            meeting_type = stripped.split(":", 1)[1].strip() or None
        elif stripped.startswith("TITLE:"):
            title = stripped.split(":", 1)[1].strip() or None
        else:
            break
        idx += 1
    remainder = "\n".join(lines[idx:]).strip()
    return meeting_type, title, remainder


async def generate_minutes(transcript: str, metadata: dict[str, str | None] | None = None, attendees: list[str] | None = None) -> tuple[str, str | None, str | None]:
    if not _ensure_tunnel():
        return "*(Minutes generation unavailable — cannot reach LLM)*\n\nRaw transcript attached above.", None, None

    # Build combined reference context: roster (people + rotations) first, then domain docs
    # retrieved via local RAG (AAPM rag-knowledge). The MCP RAG remains as a legacy fallback
    # for setups that have it wired, but the local RAG takes precedence if configured.
    roster_text = await get_roster_context()
    domain_context = await get_rag_context(make_query_from_transcript(transcript))
    if not roster_text and not domain_context:
        # Last-resort fallback to the MCP RAG if neither local source is configured
        mcp_text = await _query_rag("faculty residents roster names roles scheduling")
        if mcp_text:
            domain_context = f"**Domain reference (MCP RAG):**\n{mcp_text}"

    rag_blocks: list[str] = []
    if roster_text:
        rag_blocks.append(
            "**Program roster (use for spellings and roles — only list people the transcript names):**\n"
            + roster_text
        )
    if domain_context:
        rag_blocks.append(domain_context)
    rag_context = ("\n\n".join(rag_blocks) + "\n\n") if rag_blocks else ""
    if rag_blocks:
        logger.info(
            "Reference context injected (roster=%d chars, domain=%d chars)",
            len(roster_text), len(domain_context),
        )

    # Build metadata context string
    metadata_context = ""
    if metadata:
        parts = []
        if metadata.get("recording_date"):
            parts.append(f"Recording date: {metadata['recording_date']}")
        if metadata.get("title"):
            parts.append(f"File title: {metadata['title']}")
        if parts:
            metadata_context = f"**Recording metadata:** {'; '.join(parts)}\n\n"

    # Confirmed attendees from the caller's roll call. Scopes the Attendees section
    # to who was actually present; the roster stays available for people *mentioned*.
    attendee_context = ""
    if attendees:
        names = "\n".join(f"- {name}" for name in attendees if name and name.strip())
        if names:
            attendee_context = (
                "**Confirmed attendees (from the meeting roll call — this IS the "
                "authoritative attendance; do NOT add anyone else to the Attendees "
                "section):**\n" + names + "\n\n"
            )

    prompt = MINUTES_PROMPT.format(
        transcript=transcript,
        rag_context=rag_context,
        metadata_context=metadata_context,
        attendee_context=attendee_context,
    )

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        try:
            resp = await client.post(
                QWEN_URL,
                json={
                    "model": QWEN_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    # 16384 gives thinking-mode models (Gemma 4, Qwen 3.5) headroom for
                    # internal reasoning + detailed multi-proposal meeting minutes.
                    "max_tokens": int(os.environ.get("SCRIBE_LLM_MAX_TOKENS", "16384")),
                    "temperature": 0.3,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            message = data["choices"][0].get("message", {})
            finish = data["choices"][0].get("finish_reason")
            # Some MLX thinking-mode responses put text only in `reasoning` when the
            # model ran out of budget before emitting the final `content`. Prefer content;
            # fall back to reasoning so partial output is still usable.
            content = message.get("content") or ""
            if not content.strip():
                reasoning = message.get("reasoning") or ""
                if reasoning.strip():
                    logger.warning(
                        "LLM returned empty content (finish=%s); falling back to reasoning field (%d chars)",
                        finish, len(reasoning),
                    )
                    content = reasoning
            # Strip <think> reasoning tags if present (Qwen/DeepSeek inline variants)
            content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL)
            content = re.sub(r"^Thinking Process:.*?(?=^#|\Z)", "", content, flags=re.DOTALL | re.MULTILINE)
            if finish == "length":
                logger.warning("LLM output was cut off by max_tokens — consider raising SCRIBE_LLM_MAX_TOKENS")
            meeting_type, title, cleaned = _parse_meta(content.strip())
            return cleaned, meeting_type, title
        except httpx.ConnectError:
            logger.warning("Could not reach LLM at %s", QWEN_URL)
            return "*(Minutes generation unavailable — LLM not reachable)*\n\nRaw transcript attached above.", None, None
        except Exception:
            logger.exception("Minutes generation failed")
            return "*(Minutes generation failed — see backend logs)*", None, None
