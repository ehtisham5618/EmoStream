# EmoStream — working notes for Claude Code

EmoStream turns **one static portrait + voice audio** into a continuously animated, emotion-controllable talking avatar. This repository is the second implementation, started from scratch on 2026-11-14. The earlier implementation described in `docs/reference/FYP_Mid_Report.pdf` was discarded; the PDF is a requirements reference only.

## Hard rules

- **No results without measurement.** Targets in the report (25 FPS, ≤ 6 GB, p50 ≤ 350 ms, macro-F1 ≥ 0.70, ArcFace ≥ 0.80, …) are goals. Never write them as achieved unless a script in this repo produced the number, and say which GPU and which split.
- **No reuse of discarded artifacts.** On the Modal volume `emostream-mead-raw`, only `archives/` and `extracted/` are original data. `derived/`, `features/`, `issue2/`, `pilot/` and the whole `emostream-studio-data` volume belong to the old build: do not read them for training, evaluation or manifests.
- **The raw MEAD volume is read-only.** Mount it with `.read_only()`. All new data goes to `emostream-v2-data`; all model weights to `emostream-v2-models`.
- **The test split stays untouched** during model selection. Splits are actor-disjoint and fixed by `SPLIT_SEED` in `modal/apps/mead_manifest.py`. Select on `val`; report `test` once, at the end.
- **Never commit** checkpoints, datasets, generated media, HAR files or secrets (`.gitignore` enforces the common cases).
- **No Keyframe code or API** in the engine. Keyframe Labs is a product reference (`docs/reverse_engineering/`), nothing more.
- **Safety:** consent checkbox before upload, visible "AI-generated" watermark on every output frame, no voice cloning, uploads are not stored by default.
- Ask before launching GPU jobs expected to exceed roughly an hour or a few dollars; smaller runs are fine. State the estimated cost of each batch.
- Shell note: multi-line Python passed through a bash heredoc sometimes fails on quotes here; write the script to a file and run it. Python on Windows writes CRLF in text mode: use `newline=""` when editing files (web/ is LF, enforced by Prettier). Run web/'s vitest from an upper-case `C:\` path (PowerShell); from `c:/` it fails to load suites.

## Current state (16 Nov 2026)

- Branch `iteration/animation-quality`; `master` holds the first build. Baseline checkpoint `reg` is frozen at `emostream/_frozen/reg_2026-11-15/` (do not overwrite). Current default checkpoint (17 Nov, evening): `ph_aug` — as `wl_base` but trained half the time on degraded "real microphone" audio features (`/mead_v2/wavlm_aug`); significantly better SyncNet than `wl_base`. Portraits with lip ratio >= 0.2 are closed to a relaxed ratio 0.15 (`retarget.lip_target_for`). Live worker: L40S only, frame skipping at 1 s. Before that: `wl_base` — WavLM-base-plus layer-6 speech features (`emostream/audio/wavlm.py`, one definition for training and serving), concordance loss, 2 frames look-ahead, emotion strength 1.5. Previous: `it_ccc_la2` (Ditto HuBERT features; per-frame read-out slot 4 live, hop 5 for exports). The feature type is stored in each checkpoint's config.
- MEAD audio for WavLM: `emostream-v2-data:/mead_v2/audio/<actor>/` (from `audio.tar`; train/val actors only). For 13 actors audio and video files are numbered differently; always use the content-verified map `/mead_v2/manifests/audio_map.json` (`evaluation/benchmarks/mead_audio_match.py`), never file numbers.
- Live transport (16 Nov, after the user's failed browser sessions): H.264 over the WebSocket with ack-based pacing (`backend/streaming/video.py`), WebCodecs decoding and an adaptive jitter buffer in the client, and the avatar's voice played and recorded on the picture's timeline (`SyncedVoice`). JPEG frames remain as a fallback (`?video=jpeg` forces them). See `docs/iterations/current_iteration/transport_fix.md`. Local link emulation: `evaluation/benchmarks/throttle_proxy.py` + `fake_server.py --video`.
- Reports: `docs/iterations/current_iteration/`. Integration contract: `docs/integration/frontend_backend_contract.md` (keep it in step with `backend/`).
- Product UI (17 Nov 2026, branch `iteration/lovable-ui-integration`): `web/` is the user's Lovable design, connected to the real engine and served at `/` (static single-page build, `web/dist/client`). Preserve its design exactly; do not redesign it. `frontend/` is the test and diagnostics client, served at `/diagnostics/`; its `src/lib` is the one engine-client implementation, imported by `web/` as `@engine/*` (keep it compatible with web's stricter TypeScript settings). Build both with `bash scripts/build_frontends.sh` (one build id) before `modal deploy`. Browser checks: `evaluation/benchmarks/studio_e2e.py`; visual comparison with the delivered design: `evaluation/benchmarks/ui_visual_compare.py`. Report: `docs/integration/lovable_ui_integration_report.md`.
- 2 Dec 2026 (`docs/iterations/current_iteration/portrait_generalisation_and_naturalness.md`): deployment split into a CPU front end (`web`) and an on-demand GPU `engine` (stops 120 s after the last request; browsing never starts it). Every portrait's rest mouth and mouth range are calibrated at registration (`emostream/engine/mouth_calibration.py`, probes in `/models/emostream/ph_aug/mouth_probes.npz`); speech-driven head motion and phrase-end blinks (`emostream/engine/natural_motion.py`). Both on by default (`EMOSTREAM_MOUTH_CAL`, `EMOSTREAM_NATURAL`). Generalisation check: `modal/apps/portrait_eval.py` (12 portraits, 3 voices) + `evaluation/benchmarks/portrait_eval.py`; the phoneme app must be deployed (`modal deploy modal/apps/phonemes.py`).
- The product UI shows only measured figures (`web/src/lib/benchmarks.ts`, each with model, date and source) or data from the user's own sessions in the tab; no demo or illustrative data.
- Future iterations (TTS/LLM input, dashboard modules, RTX 4050 optimisation, integrations, final test-split evaluation) are out of scope until the user starts them.

## Layout

```
docs/reference/            FYP mid-report (requirements)
docs/reverse_engineering/  Keyframe Labs findings, every claim labelled by evidence type
docs/architecture/         EmoStream design
docs/experiments/          Dated experiment records (PoC runs, MEAD validation, training)
docs/evaluation/           Metric definitions and reports
modal/apps/                Modal entry points (one file per job); _bench.py = shared timing/VRAM helpers
emostream/                 Python package: engine, models, data, metrics
backend/                   FastAPI app (api/, services/, streaming/)
web/                       product UI (Lovable design, TanStack Start SPA build)
frontend/                  React + TypeScript + Vite diagnostics client; src/lib = engine client
scripts/                   build_frontends.sh
training/                  configs and training entry points
evaluation/                benchmark and metric runners
tests/                     pytest
outputs/                   local downloads of generated media (git-ignored)
```

## Modal

- CLI 1.6.1. Two profiles: `ehtisham-malik5618` (holds raw MEAD and the test-split packs; credit exhausted on 15 Nov 2026) and `abdulmat40` (select with `MODAL_PROFILE=abdulmat40`; holds checkpoints, validation data and train/val packs under the same volume names, **not** the test packs or raw MEAD). The live app is deployed in `abdulmat40`. On Windows prefix commands with `PYTHONWARNINGS=ignore PYTHONIOENCODING=utf-8`; in Git Bash also `MSYS_NO_PATHCONV=1` for `modal volume` paths.
- `modal run modal/apps/<file>.py` — the directory is named `modal/` but has no `__init__.py`, so it does not shadow the installed package. Do not add one.
- L4 capacity is sometimes unavailable; functions list fallbacks (`gpu=["L4", "A10G", "T4"]`). Always record which GPU a number came from.
- Volumes: `emostream-mead-raw` (read-only source), `emostream-v2-data` (`/data`), `emostream-v2-models` (`/models`).

## Conventions

- Video is 25 FPS; one frame = 40 ms = 640 samples at 16 kHz. All timing is derived from sample offsets, never from wall-clock arrival.
- Emotions: `neutral, happy, sad, angry, surprised`; intensity in [0, 1].
- Experiment records state: date, commit of any third-party repo, GPU, input, command, raw numbers, and what was *not* measured.
