"""CPU front end: serves the browser clients and a GPU-free /api/info.

The GPU engine (``backend.api.app.create_app``) runs as a separate on-demand worker. Nothing
here touches it: opening, browsing or leaving the site open costs only this small CPU
container. The page reads ``engine_url`` from /api/info and connects to the engine only when
a live session or an MP4 export starts; the GPU worker then starts, serves, and stops after a
short idle period.

``engine_status`` returns the engine's description without waking it (on Modal: the deployed
function's runner count, a control-plane call).
"""
from __future__ import annotations

import time
from typing import Callable

from fastapi import FastAPI

from .pages import frontend_build, mount_pages


def create_web_app(static_dir: str | None, diagnostics_dir: str | None, engine_url: str | None,
                   engine_status: Callable[[], dict] | None = None, engine_facts: dict | None = None,
                   status_ttl_s: float = 10.0) -> FastAPI:
    app = FastAPI(title="EmoStream", version="0.4.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    build = frontend_build(static_dir)
    cache: dict = {"t": 0.0, "v": None}

    def status() -> dict:
        if engine_status is None:
            return {}
        now = time.monotonic()
        if cache["v"] is None or now - cache["t"] > status_ttl_s:
            try:
                cache["v"] = engine_status()
            except Exception as e:  # noqa: BLE001 - status is informative only
                cache["v"] = {"state": "unknown", "error": type(e).__name__}
            cache["t"] = now
        return cache["v"]

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/info")
    def info():
        return {
            **(engine_facts or {}),
            "frontend_build": build,
            # Where live sessions (/ws/session) and MP4 exports (/api/export) go. None = this origin.
            "engine_url": engine_url,
            # "idle": no GPU worker running (the first session starts one; about a minute);
            # "running": a worker is up. Reading this does not start the GPU.
            "engine": status(),
        }

    mount_pages(app, static_dir, diagnostics_dir)
    return app
