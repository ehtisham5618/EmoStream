"""EmoStream live application on Modal: a CPU front end and an on-demand GPU engine.

    bash scripts/build_frontends.sh      # web/ (product UI, at /) + frontend/ (diagnostics, at /diagnostics/)
    modal serve  modal/apps/serve.py     # temporary URLs, live reload
    modal deploy modal/apps/serve.py     # persistent URLs

Two web functions:

* ``web`` (CPU, a quarter core): the site, the diagnostics client and a GPU-free /api/info.
  Browsing, or leaving a page open, costs only this container. /api/info tells the page where
  the engine is and whether a GPU worker is running, without starting one.
* ``engine`` (GPU): /ws/session (live) and /api/export (MP4). It starts only when a session or
  an export begins (a cold start: about a minute, including a 6 s warm-up session), serves one
  session at a time, and stops after ``ENGINE_IDLE_S`` without a request.

Environment:
    EMOSTREAM_RUN       trained behaviour model under /models/emostream (default "ph_aug": WavLM
                        features, trained half the time on degraded "real microphone" audio, 17 Nov 2026;
                        previous: "wl_base", "it_ccc_la2"; original baseline: "reg")
    EMOSTREAM_EMOTION_GAIN  scale of the emotion branch (default 1.5; 1.0 = as trained)
    EMOSTREAM_HOP       1 (default) per-frame streaming, lowest delay, needs an L40S-class GPU;
                        5 block streaming, for an A10G
    EMOSTREAM_GPU       Modal GPU types in order of preference (default "L40S"; measured too slow
                        for live sessions with the WavLM model: A100-40GB (render 27 ms per frame),
                        A10G, L4, T4). Output quality does not depend on the GPU, only speed does.
    EMOSTREAM_TENSORRT  "1" (default) for the TensorRT renderer, "0" for PyTorch (required on a T4)
    EMOSTREAM_ENGINE_IDLE_S  seconds the GPU worker stays up after its last request (default 120)
    EMOSTREAM_MOUTH_CAL "1" (default): per-portrait rest mouth and movement range (any portrait)
    EMOSTREAM_NATURAL   strength of speech-driven head motion and phrase-end blinks (default 1.0; 0 = off)
"""
from __future__ import annotations

import os

import modal

import _common as C

APP_NAME = "emostream-v2-live"
RUN = os.environ.get("EMOSTREAM_RUN", "ph_aug")
EMOTION_GAIN = os.environ.get("EMOSTREAM_EMOTION_GAIN", "1.5")
SLOT = os.environ.get("EMOSTREAM_SLOT", "4")    # per-frame read-out slot, 0 (more look-ahead) .. 4
HOP = os.environ.get("EMOSTREAM_HOP", "1")   # 1 = per-frame streaming (L40S); 5 = block streaming (A10G)
# Comma-separated preference list. L40S only by default: an A100 fallback (tried 17 Nov 2026)
# renders a frame in 27 ms instead of 17.5 ms and, with encoding on top, fell behind in the
# user's session 6 (server latency 700 ms, 16 % of frames skipped). A start that waits for an
# L40S is better than a session that silently drops frames.
GPU = [g.strip() for g in os.environ.get("EMOSTREAM_GPU", "L40S").split(",") if g.strip()]
TENSORRT = os.environ.get("EMOSTREAM_TENSORRT", "1") == "1"   # needs an Ampere-or-newer GPU (not T4)
# Shorter than a cold start makes no sense (a second session would pay for it again); 2 minutes
# keeps a worker for back-to-back takes and stops it soon after the last one.
MOUTH_CAL = os.environ.get("EMOSTREAM_MOUTH_CAL", "1")
NATURAL = os.environ.get("EMOSTREAM_NATURAL", "1.0")
ENGINE_IDLE_S = int(os.environ.get("EMOSTREAM_ENGINE_IDLE_S", "120"))
# Pages allowed to call the engine's /api/export from another origin: this app's front end
# (deployed or `modal serve`) and local development servers.
CORS = os.environ.get("EMOSTREAM_CORS_REGEX",
                      r"https://[a-z0-9-]+--emostream-v2-live-web(-dev)?\.([a-z0-9-]+\.)?modal\.run"
                      r"|http://(localhost|127\.0\.0\.1)(:\d+)?")

app = modal.App(APP_NAME)

engine_image = C.engine_image(
    extra_pip=("fastapi==0.115.6", "python-multipart==0.0.20", "av==13.1.0", "transformers==4.46.3"),
    tensorrt=TENSORRT,
    env={"HF_HOME": f"{C.MODELS}/hf",    # speech-encoder weights cached on the models volume
         "EMOSTREAM_RUN": RUN, "EMOSTREAM_TENSORRT": "1" if TENSORRT else "0",
         "EMOSTREAM_EMOTION_GAIN": EMOTION_GAIN, "EMOSTREAM_HOP": HOP, "EMOSTREAM_SLOT": SLOT,
         "EMOSTREAM_MOUTH_CAL": MOUTH_CAL, "EMOSTREAM_NATURAL": NATURAL},
    local_dirs=((str(C.ROOT / "backend"), "/root/backend"),),
)

# The front end needs FastAPI and the built pages only: no CUDA, no model, starts in seconds.
web_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install("fastapi[standard]==0.115.6")
    .env({"EMOSTREAM_RUN": RUN, "EMOSTREAM_GPU": ",".join(GPU), "EMOSTREAM_ENGINE_IDLE_S": str(ENGINE_IDLE_S)})
    .add_local_file(str(C.ROOT / "modal" / "apps" / "_common.py"), "/root/_common.py")
    .add_local_dir(str(C.ROOT / "backend"), "/root/backend")
    .add_local_dir(str(C.ROOT / "web" / "dist" / "client"), "/root/web_dist")
    .add_local_dir(str(C.ROOT / "frontend" / "dist"), "/root/frontend_dist")
)


@app.function(image=web_image, cpu=0.25, memory=512, scaledown_window=300, timeout=600)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def web():
    """The site. Never starts the GPU engine."""
    import sys

    sys.path.insert(0, "/root")
    from backend.api.web import create_web_app

    engine_fn = modal.Function.from_name(APP_NAME, "engine")
    try:
        engine_url = engine_fn.get_web_url()
    except Exception:  # noqa: BLE001 - the page then falls back to its own origin
        engine_url = None

    def engine_status() -> dict:
        s = engine_fn.get_current_stats()   # control-plane call; does not start a container
        return {"state": "running" if s.num_total_runners else "idle",
                "workers": s.num_total_runners, "busy_sessions": s.num_running_inputs,
                "idle_stop_s": int(os.environ["EMOSTREAM_ENGINE_IDLE_S"])}

    gpu = os.environ["EMOSTREAM_GPU"].split(",")[0]
    facts = {"model": os.environ["EMOSTREAM_RUN"], "gpu": f"NVIDIA {gpu} (started on demand)",
             "renderer": "tensorrt_fp16", "models": ["emostream"],
             "emotions": ["neutral", "happy", "sad", "angry", "surprised"], "fps": 25, "sample_rate": 16000,
             "max_session_seconds": 900}
    return create_web_app("/root/web_dist", "/root/frontend_dist", engine_url, engine_status, facts)


@app.function(image=engine_image, gpu=GPU if len(GPU) > 1 else GPU[0], volumes={C.MODELS: C.models_vol},
              scaledown_window=ENGINE_IDLE_S, max_containers=1, timeout=3600)
@modal.concurrent(max_inputs=32)
@modal.asgi_app()
def engine():
    """The GPU engine: /ws/session and /api/export. Started by the first session or export."""
    os.chdir(C.REPO)
    from backend.api.app import create_app
    from backend.services.live import GpuEngineProvider

    trt = os.environ.get("EMOSTREAM_TENSORRT", "1") == "1"
    provider = GpuEngineProvider(
        C.ensure_checkpoints(tensorrt=trt),
        emostream_checkpoint=f"{C.MODELS}/emostream/{os.environ.get('EMOSTREAM_RUN', 'ph_aug')}/model.pt",
        tensorrt=trt, emotion_gain=float(os.environ.get("EMOSTREAM_EMOTION_GAIN", "1.5")),
        hop=int(os.environ.get("EMOSTREAM_HOP", "1")),
        slot=int(os.environ.get("EMOSTREAM_SLOT", "4")),
        # Frames are skipped only when the engine is this far behind. The browser now buffers
        # adaptively and plays the voice with the picture, so a late frame is better than a
        # missing one; 450 ms skipped 4 % of frames when microphone audio arrived in bursts.
        max_latency_ms=float(os.environ.get("EMOSTREAM_MAX_LATENCY_MS", "1000")),
        mouth_calibration=os.environ.get("EMOSTREAM_MOUTH_CAL", "1") == "1",
        natural=float(os.environ.get("EMOSTREAM_NATURAL", "1.0")),
    )
    # One throw-away session before the first request is served; a real session then
    # starts on a warm engine. Uses the example portrait that ships with the Ditto repository.
    import glob

    examples = sorted(glob.glob(f"{C.REPO}/example/*.png") + glob.glob(f"{C.REPO}/example/*.jpg"))
    # 6 s rather than 2 s: the first real session after a cold start still skipped 36 of 710 frames
    # with a 2 s warm-up (17 Nov 2026); later sessions on the same worker skipped none.
    print("warm-up:", provider.warm_up(examples[0], seconds=6.0) if examples else "no example portrait found", flush=True)
    # CORS: module constant (a regex cannot go through the image environment: Modal rejects its escapes)
    return create_app(provider, cors_origin_regex=CORS)
