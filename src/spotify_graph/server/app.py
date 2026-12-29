"""The local web app: a small API over the network, plus the built front end.

It listens on this computer only. Nothing here writes to the database.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from spotify_graph.logging import get_logger
from spotify_graph.server.model import Network, database_size, load_network

LOGGER = get_logger(__name__)

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data: blob:; "
    "connect-src 'self'; worker-src 'self' blob:; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class Holder:
    """Keeps the current snapshot and swaps in a fresh one when the database grows."""

    def __init__(self, database: Path, refresh_minutes: float) -> None:
        self.database = database
        self.refresh_seconds = max(60.0, refresh_minutes * 60.0)
        self.network: Network = load_network(database, version=1)
        self.loaded_size = (len(self.network.ids), self.network.links)
        self.pending = self.loaded_size
        self.loading = False
        self._lock = threading.Lock()

    def watch(self) -> None:
        while True:
            time.sleep(60)
            try:
                self.pending = database_size(self.database)
                grown = self.pending != self.loaded_size
                due = time.time() - self.network.loaded_at >= self.refresh_seconds
                if grown and due:
                    self.reload()
            except Exception as exc:  # noqa: BLE001 - keep serving the snapshot we have
                LOGGER.warning("Could not check the database for new data: %s", exc)

    def reload(self) -> None:
        with self._lock:
            self.loading = True
            try:
                size = database_size(self.database)
                fresh = load_network(self.database, version=self.network.version + 1)
                self.network = fresh
                self.loaded_size = size
                LOGGER.info("Loaded %s people and %s follow links", len(fresh.ids), fresh.links)
            finally:
                self.loading = False


def create_app(database: Path, static_dir: Optional[Path], refresh_minutes: float = 10.0) -> FastAPI:
    holder = Holder(database, refresh_minutes)
    threading.Thread(target=holder.watch, daemon=True).start()
    app = FastAPI(title="Spotify follow network", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=2000)

    @app.middleware("http")
    async def headers(request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def current(version: int) -> Network:
        network = holder.network
        if version != network.version:
            raise HTTPException(status_code=409, detail="The network was reloaded. Refresh to see the new data.")
        return network

    def person_index(network: Network, person: int) -> int:
        if not 0 <= person < len(network.ids):
            raise HTTPException(status_code=404, detail="No such person.")
        return person

    @app.get("/api/meta")
    def meta() -> dict:
        network = holder.network
        return {
            "version": network.version,
            "people": len(network.ids),
            "links": network.links,
            "bots": int(network.bot.sum()),
            "communities": len(network.community_sizes),
            "read": int((network.attempted | network.following_read).sum()),
            "loadedAt": network.loaded_at,
            "bounds": network.bounds,
            "inDatabase": {"people": holder.pending[0], "links": holder.pending[1]},
            "loading": holder.loading,
        }

    @app.get("/api/nodes.bin")
    def nodes(v: int) -> Response:
        return Response(content=current(v).binary(), media_type="application/octet-stream")

    @app.get("/api/search")
    def search(v: int, q: str = Query("", max_length=200)) -> dict:
        return {"people": current(v).search(q)}

    @app.get("/api/person/{person}")
    def person(person: int, v: int) -> dict:
        network = current(v)
        return network.person(person_index(network, person))

    @app.get("/api/brief/{person}")
    def brief(person: int, v: int) -> dict:
        network = current(v)
        return network.brief(person_index(network, person))

    @app.get("/api/find")
    def find(v: int, id: str = Query(..., max_length=200)) -> dict:
        network = current(v)
        index = network.index_of.get(id)
        if index is None:
            raise HTTPException(status_code=404, detail="No such person.")
        return network.brief(index)

    @app.get("/api/route")
    def route(a: int, b: int, v: int, extra: int = Query(0, ge=0, le=2)) -> dict:
        network = current(v)
        return network.routes(person_index(network, a), person_index(network, b), extra=extra)

    @app.get("/api/view")
    def view(v: int, x0: float, y0: float, x1: float, y1: float) -> dict:
        return current(v).view(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    @app.post("/api/reload")
    def reload() -> JSONResponse:
        if holder.loading:
            return JSONResponse({"started": False})
        threading.Thread(target=holder.reload, daemon=True).start()
        return JSONResponse({"started": True})

    if static_dir and (static_dir / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-store"})

    return app
