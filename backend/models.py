from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel


class OutputFormat(str, Enum):
    txt = "txt"
    srt = "srt"
    vtt = "vtt"
    json = "json"


class Sentence(BaseModel):
    text: str
    start: float
    end: float
    confidence: float


class AudioMetadata(BaseModel):
    recording_date: Optional[str] = None
    title: Optional[str] = None
    artist: Optional[str] = None


class TranscribeResult(BaseModel):
    text: str
    sentences: list[Sentence]
    duration_seconds: float
    format: OutputFormat
    formatted_output: str
    metadata: Optional[AudioMetadata] = None


class MinutesResult(BaseModel):
    transcript: str
    minutes: str
    duration_seconds: float
    metadata: Optional[AudioMetadata] = None
    meeting_type: Optional[str] = None
    title: Optional[str] = None


class BatchItem(BaseModel):
    filename: str
    transcript: str
    minutes: str
    duration_seconds: float
    status: str  # "ok" or "error"
    error: Optional[str] = None
    metadata: Optional[AudioMetadata] = None
    meeting_type: Optional[str] = None
    title: Optional[str] = None


class BatchResult(BaseModel):
    total: int
    completed: int
    failed: int
    items: list[BatchItem]


class HealthResponse(BaseModel):
    status: str
    model_loaded: bool
    model_name: Optional[str] = None
    inbox_processing: bool = False
    inbox_filename: Optional[str] = None
    inbox_pending: int = 0
