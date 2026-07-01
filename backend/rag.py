"""Local RAG over domain-relevant markdown docs (ACGME rules, scheduling policies, etc.).

Set SCRIBE_RAG_DOCS_DIR=/abs/path (colon-separated) to enable. If unset, this module is a no-op.
Uses fastembed (MiniLM-L6, ~90MB ONNX) for local embeddings. Index is held in
process memory and rebuilt on startup or when file mtimes change. Only markdown
files whose names match SCRIBE_RAG_DOC_ALLOWLIST (colon-separated basenames,
empty = all) are indexed. Chunks are split on ## headings.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


RAG_DOCS_DIR = os.environ.get("SCRIBE_RAG_DOCS_DIR", "").strip()
RAG_DOC_ALLOWLIST = {
    s.strip() for s in os.environ.get("SCRIBE_RAG_DOC_ALLOWLIST", "").split(":") if s.strip()
}
RAG_TOP_K = int(os.environ.get("SCRIBE_RAG_TOP_K", "5"))
RAG_MIN_SCORE = float(os.environ.get("SCRIBE_RAG_MIN_SCORE", "0.25"))
RAG_CHUNK_CHAR_LIMIT = 2000


@dataclass
class _Index:
    embeddings: "np.ndarray"  # type: ignore[name-defined]  # noqa: F821
    sources: list[str]
    texts: list[str]
    built_at: float
    mtimes: dict[str, float]


_index_lock = asyncio.Lock()
_cached_index: _Index | None = None


def _doc_paths() -> list[Path]:
    paths: list[Path] = []
    for root in filter(None, (d.strip() for d in RAG_DOCS_DIR.split(":"))):
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        for md in sorted(base.glob("*.md")):
            if RAG_DOC_ALLOWLIST and md.name not in RAG_DOC_ALLOWLIST:
                continue
            paths.append(md)
    return paths


def _chunk_file(path: Path) -> list[tuple[str, str]]:
    """Split on ## headings. Each chunk gets a '# <section>' prefix for retrieval context."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except Exception:
        return []
    basename = path.name
    chunks: list[tuple[str, str]] = []
    current_heading = basename
    current_lines: list[str] = []
    heading_line = 1
    for i, line in enumerate(lines, 1):
        if line.startswith("## "):
            if current_lines:
                text = "".join(current_lines).strip()
                if len(text) > 40:
                    chunks.append((f"{basename}:{heading_line}", f"# {current_heading}\n{text}"[:RAG_CHUNK_CHAR_LIMIT]))
            current_heading = line.lstrip("#").strip()
            current_lines = [line]
            heading_line = i
        else:
            current_lines.append(line)
    if current_lines:
        text = "".join(current_lines).strip()
        if len(text) > 40:
            chunks.append((f"{basename}:{heading_line}", f"# {current_heading}\n{text}"[:RAG_CHUNK_CHAR_LIMIT]))
    return chunks


def _build_index_sync(paths: list[Path]) -> _Index | None:
    import numpy as np
    from fastembed import TextEmbedding

    all_chunks: list[tuple[str, str]] = []
    mtimes: dict[str, float] = {}
    for p in paths:
        mtimes[str(p)] = p.stat().st_mtime
        all_chunks.extend(_chunk_file(p))
    if not all_chunks:
        return None

    sources = [c[0] for c in all_chunks]
    texts = [c[1] for c in all_chunks]
    model = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2")
    embeddings = np.array(list(model.embed(texts)), dtype=np.float32)
    return _Index(embeddings=embeddings, sources=sources, texts=texts, built_at=time.time(), mtimes=mtimes)


async def _ensure_index() -> _Index | None:
    global _cached_index
    if not RAG_DOCS_DIR:
        return None
    async with _index_lock:
        paths = _doc_paths()
        if not paths:
            logger.warning("RAG enabled but no markdown files found in %s", RAG_DOCS_DIR)
            return None
        current_mtimes = {str(p): p.stat().st_mtime for p in paths}
        if _cached_index is not None and _cached_index.mtimes == current_mtimes:
            return _cached_index
        logger.info("Building RAG index from %d files...", len(paths))
        idx = await asyncio.to_thread(_build_index_sync, paths)
        if idx is None:
            return None
        _cached_index = idx
        logger.info("RAG index built: %d chunks from %d files", len(idx.texts), len(paths))
        return idx


def _embed_query_sync(query: str):
    import numpy as np
    from fastembed import TextEmbedding
    model = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2")
    return np.array(next(iter(model.embed([query]))), dtype=np.float32)


async def get_rag_context(query: str, top_k: int = RAG_TOP_K) -> str:
    """Return formatted top-K context chunks most relevant to the query. Empty string when disabled."""
    if not RAG_DOCS_DIR or not query.strip():
        return ""
    idx = await _ensure_index()
    if idx is None:
        return ""
    import numpy as np
    try:
        qv = await asyncio.to_thread(_embed_query_sync, query[:4000])
    except Exception:
        logger.exception("RAG query embedding failed")
        return ""
    q = qv / (np.linalg.norm(qv) + 1e-9)
    d = idx.embeddings / (np.linalg.norm(idx.embeddings, axis=1, keepdims=True) + 1e-9)
    scores = d @ q
    top = np.argsort(scores)[::-1][:top_k]

    parts: list[str] = []
    for i in top:
        score = float(scores[i])
        if score < RAG_MIN_SCORE:
            break
        parts.append(f"### [{idx.sources[i]}] (relevance {score:.2f})\n{idx.texts[i]}")
    if not parts:
        return ""
    body = "\n\n".join(parts)
    return f"**Domain reference (AAPM rag-knowledge):**\n\n{body}"


def make_query_from_transcript(transcript: str, limit: int = 3500) -> str:
    """Build a compact query string from a long transcript — head + tail of cleaned text."""
    cleaned = re.sub(r"\s+", " ", transcript).strip()
    if len(cleaned) <= limit:
        return cleaned
    head = cleaned[: limit // 2]
    tail = cleaned[-limit // 2 :]
    return f"{head} ... {tail}"
