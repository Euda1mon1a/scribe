"""Roster context from the AAPM Postgres database — feeds name/role corrections into minutes.

Set SCRIBE_ROSTER_DB_URL=postgresql://... to enable. If unset, the module is a no-op.
Results are cached in-process for ROSTER_TTL_SECONDS to avoid hammering the DB.

KNOWN GAP — academic year alignment:
    AAPM's `people.pgy_level` reflects the *currently loaded* academic year in AAPM,
    which is not always the same as the AY when a meeting was recorded. As of
    2026-04-25 AAPM is configured for AY 26-27 while real-world is mid AY 25-26;
    AY 25-26 was deleted from AAPM. So a resident showing as PGY3 here may have
    been PGY2 at the recording date, and the actual AY 25-26 PGY3s are absent
    from the roster entirely. Going forward (when AAPM tracks the current AY),
    the data lines up. For retrospective compiles, expect to hand-edit PGY
    annotations on attendee lists.
"""
from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from typing import Optional

logger = logging.getLogger(__name__)


ROSTER_DB_URL = os.environ.get("SCRIBE_ROSTER_DB_URL", "").strip()
ROSTER_TTL_SECONDS = float(os.environ.get("SCRIBE_ROSTER_TTL_SECONDS", "3600"))

_FACULTY_ROLE_LABELS = {
    "pd": "Program Director",
    "apd": "Associate Program Director",
    "dept_chief": "Department Chief",
    "oic": "Officer in Charge",
    "core": "Core Faculty",
    "sports_med": "Sports Medicine",
    "adjunct": "Adjunct Faculty",
    "research": "Research Faculty",
}

_cache: dict[str, tuple[float, str]] = {}


async def _fetch_reference_data() -> tuple[list[dict], list[dict]]:
    import asyncpg  # local import so the module is optional
    conn = await asyncpg.connect(ROSTER_DB_URL)
    try:
        people = await conn.fetch(
            """
            SELECT name, type, pgy_level, faculty_role, admin_type
            FROM people
            WHERE name IS NOT NULL AND name <> ''
            ORDER BY type, pgy_level NULLS LAST, name
            """
        )
        rotations = await conn.fetch(
            """
            SELECT name, abbreviation, rotation_type
            FROM rotation_templates
            WHERE NOT is_archived AND abbreviation IS NOT NULL AND abbreviation <> ''
            ORDER BY abbreviation
            """
        )
        return [dict(r) for r in people], [dict(r) for r in rotations]
    finally:
        await conn.close()


def _format_people(rows: list[dict]) -> str:
    if not rows:
        return ""
    faculty: list[str] = []
    residents_by_pgy: dict[int, list[str]] = defaultdict(list)
    others: list[str] = []

    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        person_type = (r.get("type") or "").lower()
        if person_type == "faculty":
            role = (r.get("faculty_role") or "").lower()
            admin = (r.get("admin_type") or "").strip()
            label = _FACULTY_ROLE_LABELS.get(role, role.replace("_", " ").title() or "Faculty")
            suffix = f", {admin}" if admin else ""
            faculty.append(f"- Dr. {name} ({label}{suffix})")
        elif person_type == "resident":
            pgy = r.get("pgy_level")
            if pgy is not None:
                residents_by_pgy[int(pgy)].append(f"Dr. {name}")
            else:
                others.append(f"- Dr. {name} (Resident)")
        else:
            others.append(f"- Dr. {name} ({person_type.title() or 'Staff'})")

    sections: list[str] = []
    if faculty:
        sections.append("**Faculty:**\n" + "\n".join(faculty))
    if residents_by_pgy:
        lines = ["**Residents:**"]
        for pgy in sorted(residents_by_pgy):
            names = ", ".join(sorted(residents_by_pgy[pgy]))
            lines.append(f"- PGY{pgy}: {names}")
        sections.append("\n".join(lines))
    if others:
        sections.append("**Other staff:**\n" + "\n".join(others))

    return "\n\n".join(sections)


def _format_rotations(rows: list[dict]) -> str:
    if not rows:
        return ""
    # Keep it compact — one line per rotation with abbreviation first for the LLM to pattern-match.
    lines = ["**Rotation codes (program-specific — use these exact abbreviations if referenced):**"]
    for r in rows:
        code = (r.get("abbreviation") or "").strip()
        name = (r.get("name") or "").strip()
        if not code or not name:
            continue
        lines.append(f"- {code}: {name}")
    return "\n".join(lines) if len(lines) > 1 else ""


async def get_roster_context() -> str:
    """Return formatted reference text (people + rotation codes) for the minutes prompt.

    Returns an empty string when SCRIBE_ROSTER_DB_URL is unset or the fetch fails with no
    prior cache. Cached in-process for ROSTER_TTL_SECONDS.
    """
    if not ROSTER_DB_URL:
        return ""
    now = time.monotonic()
    cached = _cache.get("context")
    if cached and now - cached[0] < ROSTER_TTL_SECONDS:
        return cached[1]
    try:
        people_rows, rotation_rows = await _fetch_reference_data()
    except Exception:
        logger.exception("Reference data fetch failed — continuing with prior cache or none")
        return cached[1] if cached else ""

    parts = [p for p in (_format_people(people_rows), _format_rotations(rotation_rows)) if p]
    text = "\n\n".join(parts)
    _cache["context"] = (now, text)
    logger.info(
        "Reference context refreshed: %d people, %d rotations, %d chars",
        len(people_rows), len(rotation_rows), len(text),
    )
    return text
