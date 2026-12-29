"""Web pages must not be able to use the local Scribe service.

Nothing here loads a speech model: TestClient is used without its context
manager, so the app's startup hook never runs.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import main

EVIL = {"Origin": "https://attacker.example"}


@pytest.fixture
def exports(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "save_to_devonthink", lambda *a, **k: calls.append((a, k)) or True)
    return calls


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path)
    (tmp_path / "latest.md").write_text("private minutes", encoding="utf-8")
    return TestClient(main.app, base_url="http://127.0.0.1:8890")


def test_a_website_cannot_read_minutes(client):
    r = client.get("/output/latest", headers=EVIL)
    assert r.status_code == 403
    assert "private minutes" not in r.text
    assert "access-control-allow-origin" not in r.headers


def test_a_website_cannot_start_an_export(client, exports):
    body = {"title": "t", "content": "c"}
    assert client.post("/export/devonthink", json=body, headers=EVIL).status_code == 403
    assert exports == []


def test_a_website_cannot_upload_even_without_a_preflight(client, monkeypatch):
    saved = []
    monkeypatch.setattr(main, "_save_upload", lambda f: saved.append(f))
    r = client.post("/minutes", files={"file": ("a.m4a", b"x")}, headers=EVIL)
    assert r.status_code == 403
    assert saved == []


def test_preflight_and_null_origin_are_refused(client):
    ask = {**EVIL, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
    r = client.options("/export/devonthink", headers=ask)
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers
    assert client.get("/output/latest", headers={"Origin": "null"}).status_code == 403


@pytest.mark.parametrize("host", ["attacker.example:8890", "attacker.example", "127.0.0.1.attacker.example", ""])
def test_dns_rebinding_host_is_refused(client, host):
    assert client.get("/output/latest", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:8890", "localhost:8890", "[::1]:8890", "LOCALHOST"])
def test_local_clients_still_work(client, exports, host):
    assert client.get("/output/latest", headers={"Host": host}).text == "private minutes"
    r = client.post("/export/devonthink", json={"title": "t", "content": "c"}, headers={"Host": host})
    assert r.status_code == 200
    assert len(exports) == 1


def test_allowed_hosts_can_be_extended(client, monkeypatch):
    server = {"Host": "studio.example:8890"}
    assert client.get("/output/latest", headers=server).status_code == 403
    monkeypatch.setenv("SCRIBE_ALLOWED_HOSTS", "studio.example, other.example")
    assert client.get("/output/latest", headers=server).status_code == 200
