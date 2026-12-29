"""Verify the installed entry point and API without running a speech model."""
import importlib.metadata
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import __version__
from backend.main import app


def test_version_matches_install_and_service():
    assert __version__ == importlib.metadata.version("scribe-minutes") == app.version
    client = TestClient(app, base_url="http://localhost:8890")
    result = client.post("/mcp", json={"jsonrpc": "2.0", "method": "initialize", "id": 1})
    assert result.json()["result"]["serverInfo"]["version"] == __version__


def test_version_does_not_load_the_model_or_start_a_server(tmp_path):
    command = Path(sys.executable).with_name("scribe")
    result = subprocess.run(
        [command, "--version"], cwd=tmp_path, env={"HOME": str(tmp_path)},
        timeout=10, check=True, text=True, capture_output=True,
    )
    assert result.stdout.strip() == f"scribe {__version__}"
    assert not (tmp_path / "Documents").exists()
