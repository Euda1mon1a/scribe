# Scribe

Local, privacy-preserving meeting transcription and minutes for macOS. Nothing leaves your machine.

Drop an audio or video file into the app, get a transcript and structured meeting minutes back. Record directly in the app if you prefer. Everything runs on your hardware — no cloud APIs, no data exfiltration, no subscriptions.

## What It Does

1. **Speech-to-text** via [Parakeet TDT](https://huggingface.co/mlx-community/parakeet-tdt-0.6b-v3) — Nvidia's speech model running on Apple MLX (GPU-accelerated on Apple Silicon). ~600MB model, processes audio in 2-minute chunks.
2. **Meeting minutes** via any OpenAI-compatible LLM — takes the transcript and produces attendees, agenda, decisions, action items. Works with local models (Qwen, Llama, Mistral via mlx-lm/ollama/vLLM) or remote APIs.
3. **MCP server** for LLM tools — Claude Code, Gemini CLI, or any MCP client can transcribe files and generate minutes directly.

## Install

> **Security:** version 0.1.0, including the copy on PyPI, lets websites you visit reach the local service. If you have it, stop it and install from this repository, as below.

**Requirements:** macOS 15+ on Apple Silicon, Python 3.12+, ffmpeg.

```bash
# Install ffmpeg if you don't have it
brew install ffmpeg

# Install the backend
pip install "git+https://github.com/Euda1mon1a/scribe.git"
# or: uv pip install "git+https://github.com/Euda1mon1a/scribe.git"

# Start it
scribe
# → Backend running at http://localhost:8890
```

### From source

```bash
git clone https://github.com/Euda1mon1a/scribe.git
cd scribe
pip install -e .   # or: uv pip install -e .
scribe
```

### macOS App

The native SwiftUI app provides drag-drop, recording, and a two-pane results view. Requires [xcodegen](https://github.com/yonaskolb/XcodeGen).

```bash
brew install xcodegen
make app-install    # builds and copies to /Applications
```

Or build manually:
```bash
cd app
xcodegen generate
xcodebuild -project Scribe.xcodeproj -scheme Scribe_macOS -destination 'platform=macOS' build
```

### iOS App

The repo includes an iOS target with recording, file import, and a share extension. To build it:

1. Open `app/project.yml` and set `DEVELOPMENT_TEAM` to your Apple Developer team ID
2. Update the bundle ID prefix (`bundleIdPrefix`) if needed
3. Build the `Scribe_iOS` scheme in Xcode

The iOS app points to `localhost:8890` by default — set the `scribeBackendURL` UserDefaults key to your server's IP if the backend runs on a different machine, and add that IP or name to `SCRIBE_ALLOWED_HOSTS` on the server.

## Configuration

All configuration is via environment variables. None are required — the backend works out of the box for transcription. Minutes generation needs an LLM.

| Variable | Default | Description |
|----------|---------|-------------|
| `SCRIBE_LLM_URL` | `http://127.0.0.1:18080/v1/chat/completions` | OpenAI-compatible chat endpoint for minutes |
| `SCRIBE_LLM_MODEL` | `mlx-community/Qwen3.5-35B-A3B-4bit` | Model name to request |
| `SCRIBE_LLM_HOST` | *(empty)* | SSH host for auto-tunnel to remote LLM (e.g. `my-server`) |
| `SCRIBE_LLM_REMOTE_PORT` | `8080` | LLM port on remote host |
| `SCRIBE_LLM_LOCAL_PORT` | `18080` | Local port for SSH tunnel |
| `SCRIBE_LLM_TIMEOUT` | `300` | LLM request timeout (seconds) |
| `SCRIBE_RAG_URL` | *(empty)* | Optional RAG MCP endpoint for name/role correction |
| `SCRIBE_MEDGEMMA_URL` | *(empty)* | MedGemma endpoint for medical term correction (e.g. `http://127.0.0.1:8086/v1/chat/completions`) |
| `SCRIBE_MEDGEMMA_MODEL` | `mlx-community/medgemma-1.5-4b-it-4bit` | MedGemma model name |
| `SCRIBE_DEVONTHINK_GROUP` | *(empty)* | DEVONthink group UUID for export (saves to inbox if unset) |
| `SCRIBE_REMINDERS_LIST` | *(empty)* | Apple Reminders list name. If set, action items from every meeting are auto-pushed to this list. |
| `SCRIBE_ROSTER_DB_URL` | *(empty)* | Postgres URL for a `people` + `rotation_templates` roster (AAPM schema). Enables name/role and rotation-code correction in minutes. |
| `SCRIBE_ALLOWED_HOSTS` | *(empty)* | Extra host names or IPs, comma-separated, that clients may use to reach the backend. Only `127.0.0.1`, `localhost` and `[::1]` work by default. |
| `SCRIBE_CORS_ORIGINS` | *(empty)* | Web origins, comma-separated, allowed to call the backend from a browser (e.g. `http://localhost:3000`). Every other website is refused. |
| `SCRIBE_ROSTER_TTL_SECONDS` | `3600` | How long to cache the roster lookup before re-querying. |

### Example setups

**Local LLM via Ollama:**
```bash
export SCRIBE_LLM_URL=http://127.0.0.1:11434/v1/chat/completions
export SCRIBE_LLM_MODEL=qwen2.5:32b
scribe
```

**Remote LLM via SSH tunnel:**
```bash
export SCRIBE_LLM_HOST=my-gpu-server
export SCRIBE_LLM_REMOTE_PORT=8080
scribe
# Backend auto-creates: ssh -N -L 18080:127.0.0.1:8080 my-gpu-server
```

**Transcription only (no LLM needed):**
```bash
scribe
# Just use "Transcript Only" mode in the app, or the /transcribe API endpoint
```

## Drop-and-Forget Workflow

Three ingestion paths into the backend, pick any:

1. **macOS app drag-drop.** Drag from Finder, Voice Memos, Mail, or any app that exports audio. File promises are handled, so Voice Memos recordings don't need to be exported to a file first.
2. **Inbox watch folder.** The backend polls `~/Documents/Scribe-Inbox/` every 10s. Drop a file in, walk away. Results land in `~/Documents/scribe-output/` as `YYYY-MM-DD — {title}.md`, and the source file moves to `Scribe-Inbox/processed/`. Processing is sequential — no model contention on batch drops.
3. **MCP / HTTP endpoints.** `/minutes`, `/minutes/path`, `/batch/minutes` — documented under [MCP Integration](#mcp-integration) and [API](#api).

Output filenames use recording date (from ffprobe `creation_time` — Voice Memos embed this) plus the LLM-generated title. Action items, if you've wired up `SCRIBE_REMINDERS_LIST`, push to Apple Reminders automatically as the minutes land.

## Roster Context

If the minutes prompt has a `**Reference information…**` block, it comes from `SCRIBE_ROSTER_DB_URL`. The backend queries:

- `people` table → formatted as Faculty (with roles) + Residents by PGY level
- `rotation_templates` table → `code: name` lines for every non-archived rotation

The LLM uses these to correct misspellings ("Dr. Mayle" → "Dr. Mayell") and preserve exact rotation codes ("FMIT-PGY1", "HILO-PGY3", "NF-CARDIO"). Results are cached in-process for `SCRIBE_ROSTER_TTL_SECONDS`. Failures fall back to the stale cache, or to `SCRIBE_RAG_URL` if that's configured.

The schema expected here is the one used by [AAPM](https://github.com/Euda1mon1a/Autonomous-Assignment-Program-Manager). If you don't have that, leave the var unset — minutes still generate, just without the reference block.

## Running as a Background Service

To keep the backend alive across reboots, drop a LaunchAgent at `~/Library/LaunchAgents/com.<yourname>.scribe.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
    <key>Label</key><string>com.yourname.scribe</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/path/to/scribe/scripts/launch.sh</string>
    </array>
    <key>WorkingDirectory</key><string>/path/to/scribe</string>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
    <key>StandardOutPath</key><string>/Users/YOU/Library/Logs/scribe.log</string>
    <key>StandardErrorPath</key><string>/Users/YOU/Library/Logs/scribe.err.log</string>
</dict></plist>
```

`launch.sh` auto-loads `.env` and prefers the project venv (`./.venv/bin/python`) if present. Manage with `launchctl {load,unload,kickstart} …`.

## MCP Integration

The backend exposes an MCP server at `/mcp`, so any AI coding tool can transcribe files and generate minutes as tool calls. This means you can say "transcribe ~/Downloads/meeting.m4a" in your terminal and get results back inline.

### Claude Code

Add to `~/.claude.json` under `mcpServers`:
```json
"scribe": {
  "type": "http",
  "url": "http://127.0.0.1:8890/mcp"
}
```

Then in Claude Code: *"transcribe this file"* or *"generate minutes for ~/recordings/standup.m4a"* — Claude will call the MCP tools directly.

### Gemini CLI

Add to `~/.gemini/settings.json`:
```json
{
  "mcpServers": {
    "scribe": {
      "httpUrl": "http://127.0.0.1:8890/mcp"
    }
  }
}
```

### ChatGPT (Codex CLI)

Codex supports MCP servers via its config. Add to your Codex MCP config:
```json
{
  "scribe": {
    "type": "http",
    "url": "http://127.0.0.1:8890/mcp"
  }
}
```

### Any MCP Client

The server implements MCP 2024-11-05 over HTTP POST. Point any MCP-compatible client at `http://127.0.0.1:8890/mcp`.

**Available tools:**
- `transcribe_file(path, format)` — speech-to-text (txt, srt, vtt, json)
- `generate_minutes(path)` — transcript + structured minutes
- `batch_minutes(paths)` — process multiple files
- `get_latest_output()` — read the most recent result

## Vibe Coding Setup

If you're using an AI assistant to get this running, here's what to tell it:

> Install and start the Scribe backend: `pip install "git+https://github.com/Euda1mon1a/scribe.git" && scribe`. Then add an MCP server called "scribe" pointing at `http://127.0.0.1:8890/mcp`. If I want meeting minutes, I also need a local LLM — install Ollama, pull a model like `qwen2.5:32b`, and set `SCRIBE_LLM_URL=http://127.0.0.1:11434/v1/chat/completions` before starting scribe.

That's the whole setup. Your AI assistant can handle the rest — it'll have access to the transcribe and minutes tools once the MCP server is configured.

## API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Backend status |
| `/transcribe` | POST | Upload file → transcript |
| `/transcribe/path?path=...` | POST | Local file → transcript |
| `/minutes` | POST | Upload file → transcript + minutes |
| `/minutes/path?path=...` | POST | Local file → transcript + minutes |
| `/batch/minutes` | POST | Multiple files → batch results |
| `/output/list` | GET | List saved outputs |
| `/output/latest` | GET | Latest output as markdown |
| `/export/devonthink` | POST | Save to DEVONthink (macOS) |

### Ephemeral mode (programmatic callers)

`/transcribe`, `/minutes`, `/minutes/path`, and the `/batch/minutes*` endpoints
accept two backwards-compatible query flags. Both default to `true`, so existing
behavior (and the macOS/iOS apps, MCP tools, and inbox watcher) is unchanged:

| Flag | Default | Effect when `false` |
|------|---------|---------------------|
| `persist` | `true` | Do **not** write the transcript/minutes `.md` to `~/Documents/scribe-output/`; the response is returned only. |
| `push_reminders` | `true` | Do **not** push action items to Apple Reminders. |

This is for callers that keep their own system of record and don't want a second
copy on disk. For example **AAPM** (the residency scheduler) stores committee
minutes encrypted in its own database and calls:

```bash
curl -sF file=@meeting.m4a \
  "http://127.0.0.1:8890/minutes?persist=false&push_reminders=false"
```

so no cleartext minutes land in `~/Documents/scribe-output/` and nothing is
pushed to Reminders — AAPM's encrypted copy is the only durable record.

## Medical Transcription

For clinical audio (dictation, encounter notes), ASR models often stumble on medical terminology. An optional post-processing step through [MedGemma](https://huggingface.co/mlx-community/medgemma-1.5-4b-it-4bit) (4B, runs locally on Apple Silicon) corrects domain-specific errors without sending data off-machine.

**Example correction (real 22s clinical dictation):**
| ASR Output | After MedGemma |
|-----------|---------------|
| "lungs clear **oscillation** bilaterally" | "lungs clear **auscultation** bilaterally" |

To enable, set the MedGemma endpoint:

```bash
export SCRIBE_MEDGEMMA_URL=http://127.0.0.1:8086/v1/chat/completions
export SCRIBE_MEDGEMMA_MODEL=mlx-community/medgemma-1.5-4b-it-4bit
scribe
```

The correction step adds ~0.5-1s per transcript and only modifies medical terminology — all other words pass through unchanged. MedGemma runs entirely on your local GPU; no PHI leaves the machine.

See also: [ChartNote](https://github.com/Euda1mon1a/chartnote) for full clinical note generation (SOAP, procedure, etc.) using the same Parakeet + MedGemma pipeline.

### ASR Engine Benchmarks

Tested on 22s clinical dictation (M5 Max, March 2026):

| Engine | Size | Backend | Inference | RTF | Quality |
|--------|------|---------|-----------|-----|---------|
| **Parakeet TDT** | 0.6B | MLX | **0.3s** | **0.012** | Clean, minor medical term errors |
| Cohere Transcribe | 2B | torch/MPS | 3.4s | 0.157 | Hallucinated multilingual output |

Parakeet TDT remains the default. Cohere Transcribe (released 2026-03-26) showed strong benchmark numbers on long-form English but hallucinated on short clinical audio. The benchmark script is at `scripts/benchmark_asr.py`.

## Architecture

```
┌──────────────────────────────────┐
│  SwiftUI App                     │  Native macOS: drag-drop, recording,
│  Record / Open / Batch           │  Liquid Glass UI, keyboard shortcuts
└──────────┬───────────────────────┘
           │ localhost:8890
┌──────────▼───────────────────────┐
│  Python FastAPI Backend          │
│  ├─ Parakeet TDT (STT on MLX)   │  ~600MB, runs on Apple GPU
│  ├─ ffmpeg (audio extraction)    │  video → 16kHz mono WAV
│  ├─ LLM client (minutes)        │  any OpenAI-compatible endpoint
│  └─ /mcp endpoint                │  MCP server for LLM tools
└──────────────────────────────────┘
```

Three ways to use the same backend:
1. **SwiftUI app** — drag-drop GUI
2. **MCP tools** — Claude/Gemini/Codex transcribe via tool calls
3. **REST API** — curl, scripts, integrations

## macOS App Features

- Drag-drop or Cmd+O for single files, Cmd+Shift+O for batch
- Built-in audio recorder (click Record, speak, get minutes)
- Liquid Glass UI (macOS 26+)
- Two-pane results: transcript left, rendered markdown minutes right
- Keyboard shortcuts: Cmd+S (save), Cmd+E (DEVONthink), Cmd+Shift+C (copy minutes), Cmd+N (new)
- Drag transcript/minutes directly into other apps
- Recent transcriptions on the home screen
- System notification when processing completes
- DEVONthink export (macOS)

## License

MIT
