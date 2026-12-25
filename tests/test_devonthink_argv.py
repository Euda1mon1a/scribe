"""The DEVONthink export must never splice caller text into AppleScript source.

save_to_devonthink() builds an osascript call from a title, content, group
UUID and tags, all of which can arrive in an /export/devonthink request body.
Escaping by hand missed backslashes in the record name: a title ending in "\\"
escaped the closing quote, and the content was then parsed as AppleScript.
These tests stub subprocess.run (nothing executes, DEVONthink is not touched)
and check that the script text is fixed and every value is a separate argv.
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from backend import devonthink

HOSTILE_TITLE = 'Weekly sync \\'
HOSTILE_CONTENT = 'MARKER_7f3a" & (do shell script "true") & "'
HOSTILE_TAG = 'minutes" , "x'
HOSTILE_UUID = 'ABC" & (do shell script "true") & "'


@pytest.fixture
def captured(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="UUID-1\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("group_uuid", ["", HOSTILE_UUID])
def test_script_text_is_constant_and_values_travel_as_argv(captured, group_uuid):
    ok = devonthink.save_to_devonthink(
        HOSTILE_TITLE, HOSTILE_CONTENT, tags=[HOSTILE_TAG, "scribe"],
        group_uuid=group_uuid, recording_date="2026-12-10",
    )
    assert ok
    (cmd,) = captured
    assert cmd[:2] == ["osascript", "-e"]
    script = cmd[2]
    for value in (HOSTILE_TITLE, "MARKER_7f3a", HOSTILE_TAG, "do shell script"):
        assert value not in script, f"caller text reached the AppleScript source: {value!r}"
    assert "on run argv" in script
    assert cmd[3:] == ["--", "2026-12-10 — " + HOSTILE_TITLE, HOSTILE_CONTENT, group_uuid, HOSTILE_TAG, "scribe"]


def test_same_script_for_every_input(captured):
    devonthink.save_to_devonthink("a", "b", tags=[], recording_date="2026-01-01")
    devonthink.save_to_devonthink(HOSTILE_TITLE, HOSTILE_CONTENT, tags=["t"], group_uuid="G")
    assert captured[0][2] == captured[1][2]


def test_values_starting_with_a_dash_cannot_become_osascript_options(captured):
    devonthink.save_to_devonthink("-e x", "-e do shell script", tags=["-s"], recording_date="-e oops")
    (cmd,) = captured
    assert cmd[3] == "--"
    assert not cmd[4].startswith("-"), "record name must start with a validated date"
    assert cmd[4][:4].isdigit()
