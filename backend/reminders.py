"""Apple Reminders integration via AppleScript (macOS only).

Set SCRIBE_REMINDERS_LIST=<list name> to enable auto-push of action items.
If unset, push_action_items_if_configured is a no-op.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess

logger = logging.getLogger(__name__)


REMINDERS_LIST = os.environ.get("SCRIBE_REMINDERS_LIST", "").strip()


def extract_action_items(minutes: str) -> list[str]:
    """Pull bullet lines from the Action Items section of the LLM minutes output."""
    if not minutes:
        return []
    # Find the Action Items heading (markdown ## or **bold** style) and grab until the next heading.
    heading_re = re.compile(r"^\s*(?:#{1,6}\s*|\*\*)\s*action items?\b", re.IGNORECASE | re.MULTILINE)
    match = heading_re.search(minutes)
    if not match:
        return []
    tail = minutes[match.end():]
    # Stop at the next heading of any style.
    stop = re.search(r"\n\s*(?:#{1,6}\s|\*\*[^*]+\*\*\s*\n)", tail)
    block = tail[: stop.start()] if stop else tail

    items: list[str] = []
    for raw in block.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # Accept "- item", "* item", "1. item", "| Task | Owner | ... |" (take first cell)
        bullet = re.match(r"^[-*]\s+(.*)", line)
        numbered = re.match(r"^\d+\.\s+(.*)", line)
        table_row = re.match(r"^\|\s*([^|]+?)\s*\|", line)
        body: str | None = None
        if bullet:
            body = bullet.group(1)
        elif numbered:
            body = numbered.group(1)
        elif table_row:
            cell = table_row.group(1).strip()
            # Skip markdown table separators like "---" and header rows like "Task"
            if cell and not re.fullmatch(r":?-+:?", cell) and cell.lower() not in {"task", "action", "item"}:
                body = cell
        if body:
            # Strip bold markers and excessive whitespace
            body = re.sub(r"\*\*([^*]+)\*\*", r"\1", body).strip()
            if body and not body.lower().startswith("none"):
                items.append(body)
    return items


def _osascript_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def push_to_reminders(items: list[str], list_name: str, note: str = "") -> int:
    """Create one reminder per item in the named list. Returns count created."""
    if not items or not list_name:
        return 0
    safe_list = _osascript_escape(list_name)
    safe_note = _osascript_escape(note)
    creates = "\n".join(
        f'make new reminder at end of targetList with properties {{name:"{_osascript_escape(item)}", body:"{safe_note}"}}'
        for item in items
    )
    script = f'''
    tell application "Reminders"
        try
            set targetList to list "{safe_list}"
        on error
            return "ERR_NO_LIST"
        end try
        {creates}
        return "OK"
    end tell
    '''
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        logger.exception("osascript failed while pushing reminders")
        return 0
    out = (result.stdout or "").strip()
    if result.returncode != 0 or out.startswith("ERR_"):
        logger.warning("Reminders push failed: rc=%d stdout=%r stderr=%r",
                       result.returncode, out, (result.stderr or "").strip())
        return 0
    return len(items)


def push_action_items_if_configured(minutes: str, meeting_title: str | None, meeting_type: str | None) -> int:
    """If SCRIBE_REMINDERS_LIST is set, parse action items and push to Reminders. No-op otherwise."""
    if not REMINDERS_LIST:
        return 0
    items = extract_action_items(minutes)
    if not items:
        return 0
    note_parts = []
    if meeting_title:
        note_parts.append(meeting_title)
    if meeting_type:
        note_parts.append(f"[{meeting_type}]")
    note_parts.append("via Scribe")
    note = " — ".join(note_parts)
    count = push_to_reminders(items, REMINDERS_LIST, note=note)
    if count:
        logger.info("Pushed %d action item(s) to Reminders list %r", count, REMINDERS_LIST)
    return count
