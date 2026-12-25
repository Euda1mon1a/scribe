"""DEVONthink integration via AppleScript (macOS only)."""
from __future__ import annotations

import logging
import os
import re
import subprocess
from datetime import datetime

logger = logging.getLogger(__name__)

# Target group UUID in DEVONthink (set via env or pass per-call)
DEFAULT_GROUP_UUID = os.environ.get("SCRIBE_DEVONTHINK_GROUP", "")


# Fixed AppleScript: argv is (name, content, group UUID or "", tag, tag, ...).
_SAVE_SCRIPT = """
on run argv
    set recName to item 1 of argv
    set recContent to item 2 of argv
    set groupUUID to item 3 of argv
    set tagList to {}
    if (count of argv) > 3 then set tagList to items 4 thru -1 of argv
    tell application "DEVONthink"
        if groupUUID is "" then
            set theGroup to incoming group of database 1
        else
            set theGroup to get record with uuid groupUUID
        end if
        set theRecord to create record with {name:recName, type:markdown, plain text:recContent} in theGroup
        set tags of theRecord to tagList
        return uuid of theRecord
    end tell
end run
"""


def save_to_devonthink(
    title: str,
    content: str,
    tags: list[str] | None = None,
    group_uuid: str = "",
    recording_date: str | None = None,
) -> bool:
    """Save markdown content to DEVONthink via AppleScript. Returns True on success.

    Set SCRIBE_DEVONTHINK_GROUP env var to your target group UUID,
    or pass group_uuid directly. If neither is set, saves to the global inbox.

    If recording_date is provided (format "YYYY-MM-DD" or "YYYY-MM-DD HH:MM"),
    it's used in the record name. Otherwise today's date is used.
    """
    uuid = group_uuid or DEFAULT_GROUP_UUID
    if tags is None:
        tags = ["minutes", "scribe"]

    date_str = recording_date.split(" ", 1)[0] if recording_date else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        date_str = datetime.now().strftime("%Y-%m-%d")
    record_name = f"{date_str} — {title}"

    # Every caller value travels to osascript as an argument, never as
    # AppleScript source, so no title, content, UUID or tag can change the
    # script. (Hand escaping missed backslashes in the record name.) "--" ends
    # osascript's option parsing, so a value starting with "-" stays an argument.
    argv = [record_name, content, uuid, *tags]

    try:
        result = subprocess.run(
            ["osascript", "-e", _SAVE_SCRIPT, "--", *argv],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            uuid = result.stdout.strip()
            logger.info("Saved to DEVONthink: %s (uuid: %s)", record_name, uuid)
            return True
        else:
            logger.error("DEVONthink AppleScript failed: %s", result.stderr)
            return False
    except FileNotFoundError:
        logger.warning("osascript not available — not on macOS?")
        return False
    except subprocess.TimeoutExpired:
        logger.error("DEVONthink AppleScript timed out")
        return False
    except Exception:
        logger.exception("DEVONthink save failed")
        return False
