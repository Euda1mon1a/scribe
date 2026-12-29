# Scribe Roadmap

## Current State (v0.1.1)
The Python backend and MCP server ship as `scribe-minutes`. Build the SwiftUI apps from the repository.

---

## Phase 1: Polish for Personal Use (Now)
- [x] LaunchAgent for backend auto-start (see README → Running as a Background Service)
- [ ] App auto-reconnect if backend restarts
- [x] Push to Gitea for backup
- [x] AAPM integration: faculty + resident roster pulled via `SCRIBE_ROSTER_DB_URL`; rotation codes injected into minutes prompt for accurate transcription
- [x] Inbox watch folder — drop audio files into `~/Documents/Scribe-Inbox/` for drop-and-forget processing
- [x] Auto-push action items to Apple Reminders (`SCRIBE_REMINDERS_LIST`)
- [x] Voice Memos drag-and-drop (file-promise handling) + filename-from-LLM-title (`YYYY-MM-DD — {title}.md`)
- [ ] App auto-connect to the configured `scribeBackendURL` if backend is on a remote host

## Phase 2: Distributable macOS App (Future)
Target: Any M1+ Mac user can install from a .dmg without touching a terminal.

**Packaging:**
- Bundle Python runtime (~150MB) via py2app or PyInstaller
- Bundle static ffmpeg binary (~80MB)
- First-launch model download: Parakeet TDT (~600MB) to ~/Library/Application Support/Scribe/
- Total install: ~250MB + 600MB model download
- Code signing + notarization: Apple Developer account ($99/yr)

**Minutes for non-infrastructure users:**
- Option A: Bundle Phi-4-Mini (2.2GB download) — decent quality, runs on 8GB M1
- Option B: Bring-your-own API key (OpenAI/Anthropic) in preferences
- Option C: Transcription-only (minutes as optional upgrade)

**Effort estimate:** ~1 week of packaging and UX work

## Phase 3: iOS App (Exploratory)

**Core constraint:** MLX is macOS-only. iOS requires Core ML.

**Viable path:** WhisperKit (by Argmax) — Swift package running Whisper via Core ML on iPhone. Battle-tested, used in production apps. Loses Parakeet accuracy edge but proven iOS stack.

| Device | Model | Feasible? |
|--------|-------|-----------|
| iPhone 15 Pro+ | Whisper Large v3 Turbo | Yes (~4GB available) |
| iPhone 13/14 | Whisper Small/Medium | Yes (lower quality) |
| Older iPhones | Whisper Tiny/Base | Rough quality |

**Minutes on iOS:**
- On-device: Apple's foundation models in iOS 26 may enable this
- Cloud: API call to OpenAI/Claude (defeats privacy story)
- Skip: Transcription-only on mobile, minutes on Mac

**App Store considerations:**
- Apple takes 30%
- 1-2 week review process
- ~15 existing Whisper-based transcription apps already on store
- Differentiator would be meeting-minutes output, not transcription itself
- Can't claim "local and private" if any cloud fallback exists

**Alternative:** Parakeet TDT → Core ML conversion. Theoretically possible but uncharted — nobody has published a Core ML conversion of Parakeet. Would need to trace the model through coremltools. High effort, uncertain outcome.

## ASR Engine Evaluation (2026-03-26)

Evaluated Cohere Transcribe (2B, Apache 2.0, conformer-based) as potential Parakeet replacement.

**Result: Parakeet TDT stays as default.** Cohere Transcribe hallucinated multilingual output on short clinical dictation (22s). Strong on long-form English benchmarks (5.42% WER, #1 on HF Open ASR Leaderboard) but not suitable for clinical audio without further testing on longer recordings.

Key findings:
- Cohere Transcribe: no timestamps, no diarization, no MLX support (torch/MPS only)
- Parakeet TDT: 25x faster on Apple Silicon (MLX native), reliable on short clips
- MedGemma post-processing corrects medical term ASR errors (e.g., "oscillation" → "auscultation") — added as optional pipeline step

Benchmark script: `scripts/benchmark_asr.py`

**Revisit when:** Cohere ships MLX weights, or if long-form meeting transcription accuracy becomes a bottleneck.

## AAPM Integration Ideas
- [x] Roster + rotation vocabulary pulled from AAPM Postgres → injected into minutes prompt (2026-04-21)
- [x] Ephemeral mode for AAPM: `persist=false` / `push_reminders=false` query flags on `/transcribe`, `/minutes`, `/minutes/path`, and `/batch/minutes*` (backwards-compatible, default `true`) so AAPM — which stores its own encrypted committee minutes — leaves no cleartext `.md` in `~/Documents/scribe-output/` and pushes nothing to Reminders (2026-06-30)
- [x] Action items extracted and routed to Apple Reminders automatically (2026-04-21)
- [x] APE memo compile PoC (2026-04-21): synthesizes Part I slides + Part III scribed minutes + supporting PDFs (Faculty/Resident Survey, Wellbeing) + prior-year memo into Army GME memorandum format (.md + .docx via pandoc reference-doc). See `scripts/compile_ape.py`.
- [ ] Productionize APE compile into `scribe compile-ape --year YY-YY` with auto-discovery of standard file paths (Part I, supporting surveys, Part III latest, prior memo, output dir). Today's PoC works but requires explicit paths each run.
- [ ] Calendar matching: use recording_date to look up the meeting in Google Calendar (MCP already configured), auto-fill title + attendees in minutes. ~50 LoC; deferred until meaningful pain felt from manual title fill.
- [ ] Two-pass minutes / revision workflow: first pass generates, second pass takes user-supplied corrections (e.g., "Sports presenter was Maher, not Hernandez") and regenerates. Addresses the cases where Parakeet drops/garbles a name and the LLM has nothing to attribute correctly.
- [ ] AAPM AY-shift roster offset: when meeting recording_date falls in an AY older than AAPM's currently-loaded planning year, shift PGY annotations down by the year delta. Not urgent; resolves itself going forward as AAPM tracks current AY. See header note in `backend/roster.py`.
- [ ] Transcribe APE/curriculum committee meetings → auto-generate minutes → store back in AAPM
- [ ] Attach transcripts to schedule review sessions
- [ ] MCP tool `generate_minutes` UI trigger in AAPM frontend

## Mini Deployment (Deferred)
The Mini's `~/workspace/scribe` is a Mar-31-era file copy (no `.git`, only `backend/`), running on `0.0.0.0:8890` against the shared `~/.mlx-server-env`. Cleanup, when ready: kill that LaunchAgent, `git clone` fresh into a dedicated `~/.scribe-env/`, repoint LaunchAgent. Held while other Mini work is in flight.
