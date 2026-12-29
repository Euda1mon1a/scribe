from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, File, Query, UploadFile
from pydantic import BaseModel as BaseSchema
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from backend import __version__
from backend.audio import extract_metadata
from backend.devonthink import save_to_devonthink
from backend.minutes import generate_minutes
from backend.models import AudioMetadata, BatchItem, BatchResult, HealthResponse, MinutesResult, OutputFormat, TranscribeResult
from backend.reminders import push_action_items_if_configured
from backend.transcriber import engine

OUTPUT_DIR = Path.home() / "Documents" / "scribe-output"
WATCH_DIR = Path.home() / "Documents" / "Scribe-Inbox"
PROCESSED_DIR = WATCH_DIR / "processed"
_WATCH_POLL_SECONDS = 10.0
_FILE_STABILITY_SECONDS = 2.0
_INBOX_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".wmv", ".mpeg", ".mpg",
    ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma",
    ".qta",  # Apple Voice Memos drag-export (QuickTime container)
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


@dataclass
class _InboxState:
    processing: bool = False
    filename: str | None = None


# Mutated only from the asyncio event loop (watch loop + /health), so no lock needed.
_inbox_state = _InboxState()


def _count_inbox_pending() -> int:
    """Files currently waiting in the inbox, excluding the one being processed."""
    if not WATCH_DIR.exists():
        return 0
    total = sum(
        1 for f in WATCH_DIR.iterdir()
        if f.is_file()
        and not f.name.startswith(".")
        and f.suffix.lower() in _INBOX_EXTS
    )
    return max(0, total - 1) if _inbox_state.processing else total


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Scribe backend starting — preloading model...")
    engine.load()
    logger.info("Model ready.")
    watch_task = asyncio.create_task(_watch_loop())
    try:
        yield
    finally:
        watch_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch_task


app = FastAPI(title="Scribe", version=__version__, lifespan=lifespan)

# Scribe serves meeting transcripts on a loopback port, and any web page open in
# a browser on this machine can send requests there. Two guards apply:
# - A request whose Origin is not listed in SCRIBE_CORS_ORIGINS is refused before
#   it runs. Browsers send Origin on every cross-site POST, including "simple"
#   ones that skip the CORS preflight. Native clients (the apps, MCP, curl) do
#   not send it, so they are unaffected.
# - A request whose Host is not this machine, or listed in SCRIBE_ALLOWED_HOSTS,
#   is refused. This stops DNS rebinding.
_CORS_ORIGINS = [o.strip() for o in os.environ.get("SCRIBE_CORS_ORIGINS", "").split(",") if o.strip()]
if _CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _hostname(host_header: str) -> str:
    """Host header without its port: "127.0.0.1:8890" -> "127.0.0.1", "[::1]:8890" -> "[::1]"."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h.split("]", 1)[0] + "]"
    return h.rsplit(":", 1)[0] if ":" in h else h


def _allowed_hosts() -> set[str]:
    extra = {h.strip().lower() for h in os.environ.get("SCRIBE_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return {"127.0.0.1", "localhost", "[::1]"} | extra


@app.middleware("http")
async def _origin_and_host_guard(request, call_next):
    origin = request.headers.get("origin")
    if origin and origin not in _CORS_ORIGINS:
        return JSONResponse(status_code=403, content={"error": "origin_not_allowed", "origin": origin})
    hostname = _hostname(request.headers.get("host") or "")
    if hostname not in _allowed_hosts():
        return JSONResponse(status_code=403, content={"error": "host_not_allowed", "host": hostname})
    return await call_next(request)


_FS_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def _sanitize_for_filename(s: str, max_len: int = 80) -> str:
    """Strip filesystem-unsafe chars, collapse whitespace, and truncate."""
    cleaned = _FS_UNSAFE.sub("-", s)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.rstrip(". ")  # trailing dots/spaces cause macOS quirks
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" -")
    return cleaned or "untitled"


def _source_tag(source_name: str, length: int = 6) -> str:
    """Short, stable suffix from the source filename so {date + LLM title} collisions don't clobber files."""
    digest = hashlib.sha1(source_name.encode("utf-8", errors="replace")).hexdigest()
    return digest[:length]


def _build_output_stem(
    source_name: str,
    title: str | None,
    recording_date: str | None,
) -> str:
    """Compose filename stem: '{date} — {title_or_source_stem} [{tag}]'.

    The source-derived tag is always included; two recordings with the same
    recording date and same LLM-generated title will still end up in distinct
    files (and the tag is stable if you re-process the same source file).
    """
    label = _sanitize_for_filename(title) if title else _sanitize_for_filename(Path(source_name).stem)
    tag = _source_tag(source_name)
    if recording_date:
        date_part = recording_date.split(" ", 1)[0]  # "YYYY-MM-DD HH:MM" -> "YYYY-MM-DD"
        return f"{date_part} — {label} [{tag}]"
    return f"{label} [{tag}]"


def _persist_output(
    source_name: str,
    transcript: str,
    minutes: str = "",
    duration: float = 0,
    metadata: AudioMetadata | None = None,
    meeting_type: str | None = None,
    title: str | None = None,
) -> Path:
    """Save output to ~/Documents/scribe-output/ for LLM access."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    recording_date = metadata.recording_date if metadata else None
    stem = _build_output_stem(source_name, title, recording_date)
    out_path = OUTPUT_DIR / f"{stem}.md"
    h1 = title if title else Path(source_name).stem
    content = f"# {h1}\n\n"
    content += f"**Source:** {source_name}\n\n"
    if recording_date:
        content += f"**Recorded:** {recording_date}\n\n"
    if meeting_type:
        content += f"**Meeting Type:** {meeting_type}\n\n"
    content += f"**Duration:** {int(duration // 60)}m {int(duration % 60)}s\n\n"
    if minutes:
        content += f"## Minutes\n\n{minutes}\n\n---\n\n"
    content += f"## Transcript\n\n{transcript}\n"
    out_path.write_text(content, encoding="utf-8")
    # Also write a "latest" symlink
    latest = OUTPUT_DIR / "latest.md"
    latest.unlink(missing_ok=True)
    latest.symlink_to(out_path)
    logger.info("Output saved: %s", out_path)
    return out_path


def _save_upload(upload: UploadFile) -> Path:
    suffix = Path(upload.filename).suffix if upload.filename else ".tmp"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    shutil.copyfileobj(upload.file, tmp)
    tmp.close()
    return Path(tmp.name)


async def _is_file_stable(path: Path) -> bool:
    """Return True if the file size is nonzero and unchanged across a short delay."""
    try:
        size1 = path.stat().st_size
    except FileNotFoundError:
        return False
    await asyncio.sleep(_FILE_STABILITY_SECONDS)
    try:
        return path.stat().st_size == size1 and size1 > 0
    except FileNotFoundError:
        return False


async def _push_reminders_hook(minutes: str, title: str | None, meeting_type: str | None) -> None:
    """Fire-and-forget reminder push. Swallows errors so the main flow isn't affected."""
    if not minutes:
        return
    try:
        await asyncio.to_thread(push_action_items_if_configured, minutes, title, meeting_type)
    except Exception:
        logger.exception("Reminder push hook failed")


async def _process_inbox_file(path: Path) -> None:
    meta_raw = extract_metadata(path)
    meta = AudioMetadata(**meta_raw)
    result = await asyncio.to_thread(engine.transcribe, path, fmt=OutputFormat.txt)
    mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
    _persist_output(
        path.name, result.text, mins, result.duration_seconds,
        metadata=meta, meeting_type=meeting_type, title=title,
    )
    await _push_reminders_hook(mins, title, meeting_type)


async def _watch_loop() -> None:
    """Poll WATCH_DIR for new audio/video files and process them sequentially."""
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(exist_ok=True)
    logger.info("Inbox watcher active: %s", WATCH_DIR)
    # Process everything already in the inbox on startup. The normal success path
    # moves files to processed/, so any file still here means it wasn't handled yet
    # (crash mid-flight, newly-supported extension, or just a pending drop).
    seen: set[Path] = set()
    while True:
        try:
            await asyncio.sleep(_WATCH_POLL_SECONDS)
            for f in sorted(WATCH_DIR.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0):
                if not f.is_file() or f.name.startswith("."):
                    continue
                if f.suffix.lower() not in _INBOX_EXTS:
                    continue
                resolved = f.resolve()
                if resolved in seen:
                    continue
                if not await _is_file_stable(f):
                    continue
                seen.add(resolved)
                logger.info("Auto-processing inbox file: %s", f.name)
                _inbox_state.processing = True
                _inbox_state.filename = f.name
                try:
                    await _process_inbox_file(f)
                    dest = PROCESSED_DIR / f.name
                    if dest.exists():
                        dest = PROCESSED_DIR / f"{f.stem}-{int(time.time())}{f.suffix}"
                    f.rename(dest)
                    logger.info("Inbox file archived → %s", dest.name)
                except Exception:
                    logger.exception("Inbox processing failed: %s", f.name)
                finally:
                    _inbox_state.processing = False
                    _inbox_state.filename = None
        except asyncio.CancelledError:
            logger.info("Inbox watcher stopped.")
            raise
        except Exception:
            logger.exception("Inbox watch loop iteration failed")


@app.get("/health", response_model=HealthResponse)
async def health():
    return HealthResponse(
        status="ok",
        model_loaded=engine.loaded,
        model_name=engine.model_name if engine.loaded else None,
        inbox_processing=_inbox_state.processing,
        inbox_filename=_inbox_state.filename,
        inbox_pending=_count_inbox_pending(),
    )


@app.post("/transcribe", response_model=TranscribeResult)
async def transcribe(
    file: UploadFile = File(...),
    format: OutputFormat = Query(OutputFormat.txt),
    persist: bool = Query(
        True,
        description=(
            "Write the transcript to ~/Documents/scribe-output. Set false for "
            "ephemeral callers (e.g. AAPM) that store their own copy and want no "
            "second copy on disk."
        ),
    ),
):
    tmp_path = _save_upload(file)
    try:
        meta_raw = extract_metadata(tmp_path)
        meta = AudioMetadata(**meta_raw)
        result = engine.transcribe(tmp_path, fmt=format)
        result.metadata = meta
        if persist:
            _persist_output(file.filename or "untitled", result.text, duration=result.duration_seconds, metadata=meta)
        return result
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/transcribe/path", response_model=TranscribeResult)
async def transcribe_path(
    path: str = Query(..., description="Absolute path to audio/video file"),
    format: OutputFormat = Query(OutputFormat.txt),
):
    """Transcribe a local file by path (used by MCP tools)."""
    file_path = Path(path)
    if not file_path.exists():
        return PlainTextResponse(f"File not found: {path}", status_code=404)
    meta_raw = extract_metadata(file_path)
    meta = AudioMetadata(**meta_raw)
    result = engine.transcribe(file_path, fmt=format)
    result.metadata = meta
    return result


@app.post("/minutes", response_model=MinutesResult)
async def minutes(
    file: UploadFile = File(...),
    persist: bool = Query(
        True,
        description=(
            "Write transcript+minutes to ~/Documents/scribe-output. Set false for "
            "ephemeral callers (e.g. AAPM) that store their own encrypted copy."
        ),
    ),
    push_reminders: bool = Query(
        True,
        description=(
            "Push action items to Apple Reminders (when SCRIBE_REMINDERS_LIST is "
            "set). Set false for ephemeral callers."
        ),
    ),
):
    tmp_path = _save_upload(file)
    try:
        meta_raw = extract_metadata(tmp_path)
        meta = AudioMetadata(**meta_raw)
        result = engine.transcribe(tmp_path, fmt=OutputFormat.txt)
        mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
        if persist:
            _persist_output(
                file.filename or "untitled", result.text, mins,
                result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title,
            )
        if push_reminders:
            await _push_reminders_hook(mins, title, meeting_type)
        return MinutesResult(
            transcript=result.text,
            minutes=mins,
            duration_seconds=result.duration_seconds,
            metadata=meta,
            meeting_type=meeting_type,
            title=title,
        )
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/batch/minutes", response_model=BatchResult)
async def batch_minutes(
    files: list[UploadFile] = File(...),
    persist: bool = Query(
        True,
        description="Write each result to ~/Documents/scribe-output. Set false for ephemeral callers.",
    ),
    push_reminders: bool = Query(
        True,
        description="Push action items to Apple Reminders. Set false for ephemeral callers.",
    ),
):
    """Process multiple files sequentially — transcribe + generate minutes for each."""
    items: list[BatchItem] = []
    for upload in files:
        tmp_path = _save_upload(upload)
        fname = upload.filename or "untitled"
        try:
            meta_raw = extract_metadata(tmp_path)
            meta = AudioMetadata(**meta_raw)
            result = engine.transcribe(tmp_path, fmt=OutputFormat.txt)
            mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
            if persist:
                _persist_output(fname, result.text, mins, result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title)
            if push_reminders:
                await _push_reminders_hook(mins, title, meeting_type)
            items.append(BatchItem(
                filename=fname, transcript=result.text, minutes=mins,
                duration_seconds=result.duration_seconds, status="ok",
                metadata=meta, meeting_type=meeting_type, title=title,
            ))
        except Exception as e:
            logger.exception("Batch item failed: %s", fname)
            items.append(BatchItem(
                filename=fname, transcript="", minutes="",
                duration_seconds=0, status="error", error=str(e),
            ))
        finally:
            tmp_path.unlink(missing_ok=True)

    completed = sum(1 for i in items if i.status == "ok")
    return BatchResult(total=len(items), completed=completed, failed=len(items) - completed, items=items)


@app.post("/batch/minutes/paths", response_model=BatchResult)
async def batch_minutes_paths(
    paths: list[str],
    persist: bool = Query(
        True,
        description="Write each result to ~/Documents/scribe-output. Set false for ephemeral callers.",
    ),
    push_reminders: bool = Query(
        True,
        description="Push action items to Apple Reminders. Set false for ephemeral callers.",
    ),
):
    """Process multiple local files by path — for MCP and CLI use."""
    items: list[BatchItem] = []
    for p in paths:
        file_path = Path(p)
        if not file_path.exists():
            items.append(BatchItem(
                filename=file_path.name, transcript="", minutes="",
                duration_seconds=0, status="error", error=f"File not found: {p}",
            ))
            continue
        try:
            meta_raw = extract_metadata(file_path)
            meta = AudioMetadata(**meta_raw)
            result = engine.transcribe(file_path, fmt=OutputFormat.txt)
            mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
            if persist:
                _persist_output(file_path.name, result.text, mins, result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title)
            if push_reminders:
                await _push_reminders_hook(mins, title, meeting_type)
            items.append(BatchItem(
                filename=file_path.name, transcript=result.text, minutes=mins,
                duration_seconds=result.duration_seconds, status="ok",
                metadata=meta, meeting_type=meeting_type, title=title,
            ))
        except Exception as e:
            logger.exception("Batch item failed: %s", file_path.name)
            items.append(BatchItem(
                filename=file_path.name, transcript="", minutes="",
                duration_seconds=0, status="error", error=str(e),
            ))

    completed = sum(1 for i in items if i.status == "ok")
    return BatchResult(total=len(items), completed=completed, failed=len(items) - completed, items=items)


class DevonThinkExport(BaseSchema):
    title: str
    content: str
    tags: list[str] | None = None
    recording_date: str | None = None


@app.post("/export/devonthink")
async def export_to_devonthink_endpoint(body: DevonThinkExport):
    """Save content to DEVONthink Meeting Minutes group (macOS only)."""
    ok = save_to_devonthink(body.title, body.content, tags=body.tags, recording_date=body.recording_date)
    if ok:
        return {"status": "saved", "title": body.title}
    return PlainTextResponse("DEVONthink save failed — check backend logs", status_code=500)


@app.get("/output/latest")
async def get_latest_output():
    """Get the latest transcription/minutes output (for LLMs to read)."""
    latest = OUTPUT_DIR / "latest.md"
    if not latest.exists():
        return PlainTextResponse("No output yet", status_code=404)
    return PlainTextResponse(latest.read_text(encoding="utf-8"))


@app.get("/output/list")
async def list_outputs():
    """List all saved outputs."""
    if not OUTPUT_DIR.exists():
        return {"outputs": []}
    files = sorted(OUTPUT_DIR.glob("*-minutes.md"), key=lambda f: f.stat().st_mtime, reverse=True)
    return {"outputs": [{"name": f.name, "path": str(f), "size": f.stat().st_size} for f in files]}


@app.post("/minutes/path", response_model=MinutesResult)
async def minutes_path(
    path: str = Query(..., description="Absolute path to audio/video file"),
    persist: bool = Query(
        True,
        description="Write transcript+minutes to ~/Documents/scribe-output. Set false for ephemeral callers.",
    ),
    push_reminders: bool = Query(
        True,
        description="Push action items to Apple Reminders. Set false for ephemeral callers.",
    ),
):
    """Transcribe and generate minutes for a local file (used by MCP tools)."""
    file_path = Path(path)
    if not file_path.exists():
        return PlainTextResponse(f"File not found: {path}", status_code=404)
    meta_raw = extract_metadata(file_path)
    meta = AudioMetadata(**meta_raw)
    result = engine.transcribe(file_path, fmt=OutputFormat.txt)
    mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
    if persist:
        _persist_output(file_path.name, result.text, mins, result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title)
    if push_reminders:
        await _push_reminders_hook(mins, title, meeting_type)
    return MinutesResult(
        transcript=result.text,
        minutes=mins,
        duration_seconds=result.duration_seconds,
        metadata=meta,
        meeting_type=meeting_type,
        title=title,
    )


# --- MCP Protocol ---

MCP_TOOLS = [
    {
        "name": "transcribe_file",
        "description": "Transcribe an audio or video file to text using Parakeet TDT (local, private). Returns timestamped transcript.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the audio/video file"},
                "format": {"type": "string", "enum": ["txt", "srt", "vtt", "json"], "default": "txt"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "generate_minutes",
        "description": "Transcribe an audio/video file and generate structured meeting minutes using local LLM (Qwen on Mini). Uses RAG for name/role correction.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the audio/video file"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "batch_minutes",
        "description": "Transcribe multiple audio/video files and generate minutes for each. Processes sequentially.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "List of absolute file paths"},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "get_latest_output",
        "description": "Get the latest transcription/minutes output as markdown. Use this to read results after transcription completes.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


@app.post("/mcp")
async def mcp_handler(request: dict):
    method = request.get("method", "")
    req_id = request.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "scribe", "version": __version__},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        params = request.get("params", {})
        tool_name = params.get("name")
        args = params.get("arguments", {})

        if tool_name == "transcribe_file":
            file_path = Path(args["path"])
            if not file_path.exists():
                return _mcp_error(req_id, f"File not found: {args['path']}")
            meta_raw = extract_metadata(file_path)
            fmt = OutputFormat(args.get("format", "txt"))
            result = engine.transcribe(file_path, fmt=fmt)
            header = ""
            if meta_raw.get("recording_date"):
                header += f"**Recorded:** {meta_raw['recording_date']}\n"
            if meta_raw.get("title"):
                header += f"**Title:** {meta_raw['title']}\n"
            if header:
                header += "\n"
            return _mcp_result(req_id, f"{header}{result.formatted_output}")

        if tool_name == "generate_minutes":
            file_path = Path(args["path"])
            if not file_path.exists():
                return _mcp_error(req_id, f"File not found: {args['path']}")
            meta_raw = extract_metadata(file_path)
            meta = AudioMetadata(**meta_raw)
            result = engine.transcribe(file_path, fmt=OutputFormat.txt)
            mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
            _persist_output(file_path.name, result.text, mins, result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title)
            await _push_reminders_hook(mins, title, meeting_type)
            header = ""
            if title:
                header += f"**Title:** {title}\n"
            if meta.recording_date:
                header += f"**Recorded:** {meta.recording_date}\n"
            if meeting_type:
                header += f"**Meeting Type:** {meeting_type}\n"
            if header:
                header += "\n"
            return _mcp_result(req_id, f"{header}# Transcript\n\n{result.text}\n\n---\n\n# Minutes\n\n{mins}")

        if tool_name == "batch_minutes":
            paths = args.get("paths", [])
            results = []
            for p in paths:
                fp = Path(p)
                if not fp.exists():
                    results.append(f"## {fp.name}\n\nError: File not found")
                    continue
                try:
                    meta_raw = extract_metadata(fp)
                    meta = AudioMetadata(**meta_raw)
                    result = engine.transcribe(fp, fmt=OutputFormat.txt)
                    mins, meeting_type, title = await generate_minutes(result.text, metadata=meta_raw)
                    _persist_output(fp.name, result.text, mins, result.duration_seconds, metadata=meta, meeting_type=meeting_type, title=title)
                    await _push_reminders_hook(mins, title, meeting_type)
                    header = f"## {title or fp.name}"
                    if meta.recording_date:
                        header += f" — {meta.recording_date}"
                    if meeting_type:
                        header += f" [{meeting_type}]"
                    results.append(f"{header}\n\n{mins}")
                except Exception as e:
                    results.append(f"## {fp.name}\n\nError: {e}")
            return _mcp_result(req_id, "\n\n---\n\n".join(results))

        if tool_name == "get_latest_output":
            latest = OUTPUT_DIR / "latest.md"
            if not latest.exists():
                return _mcp_error(req_id, "No output yet — transcribe a file first")
            return _mcp_result(req_id, latest.read_text(encoding="utf-8"))

        return _mcp_error(req_id, f"Unknown tool: {tool_name}")

    if method in ("notifications/initialized", "notifications/cancelled"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return _mcp_error(req_id, f"Unknown method: {method}")


def _mcp_result(req_id, text: str) -> dict:
    return {
        "jsonrpc": "2.0", "id": req_id,
        "result": {"content": [{"type": "text", "text": text}]},
    }


def _mcp_error(req_id, msg: str) -> dict:
    return {
        "jsonrpc": "2.0", "id": req_id,
        "result": {"content": [{"type": "text", "text": f"Error: {msg}"}], "isError": True},
    }


def cli():
    import uvicorn
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8890, log_level="info")


if __name__ == "__main__":
    cli()
