"""Serving of the browser clients. Light on purpose (FastAPI only): the CPU front end imports it
without the engine's dependencies.

* ``static_dir``: the product UI (web/, a single-page app) at "/". A file that exists is served
  as is; any other path without a file extension (/app/studio, /research, …) gets the page.
* ``diagnostics_dir``: the test and diagnostics client (frontend/) at "/diagnostics/".

Pages and build.json are never cached: their script names change with every build, and a cached
page keeps running an old client against a new server (user's session of 16 Nov 2026, 21:49).
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

NO_STORE = {"Cache-Control": "no-store, max-age=0"}


def frontend_build(static_dir: str | None) -> str | None:
    """Identifier written by the frontend build (dist/build.json); None if not bundled."""
    try:
        return json.loads((Path(static_dir) / "build.json").read_text())["build"]
    except Exception:  # noqa: BLE001
        return None


def mount_pages(app: FastAPI, static_dir: str | None, diagnostics_dir: str | None = None) -> None:
    """Adds the page routes. Call after every API route: the page fallback catches the rest."""
    if diagnostics_dir and Path(diagnostics_dir).is_dir():
        diag_index = Path(diagnostics_dir) / "index.html"

        @app.api_route("/diagnostics", methods=["GET", "HEAD"], include_in_schema=False)
        def diagnostics_redirect():
            return Response(status_code=307, headers={"Location": "/diagnostics/"})

        @app.api_route("/diagnostics/", methods=["GET", "HEAD"], include_in_schema=False)
        def diagnostics_root():
            return FileResponse(diag_index, headers=NO_STORE)

        @app.api_route("/diagnostics/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        def diagnostics_index():
            return FileResponse(diag_index, headers=NO_STORE)

        app.mount("/diagnostics", StaticFiles(directory=diagnostics_dir, html=True), name="diagnostics")

    if static_dir and Path(static_dir).is_dir():
        root_dir = Path(static_dir).resolve()
        index = root_dir / "index.html"

        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        def root():
            return FileResponse(index, headers=NO_STORE)

        @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def static_or_page(path: str):
            if path.startswith(("api/", "ws/")):
                raise HTTPException(404)
            target = (root_dir / path).resolve()
            if root_dir in target.parents and target.is_file():
                fresh = target.name in ("index.html", "build.json")
                return FileResponse(target, headers=NO_STORE if fresh else None)
            if Path(path).suffix:
                raise HTTPException(404)
            return FileResponse(index, headers=NO_STORE)
    else:
        @app.get("/", include_in_schema=False)
        def root_missing():
            return JSONResponse({"service": "EmoStream API", "docs": "/api/docs",
                                 "note": "frontend build not bundled"})
