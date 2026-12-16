"""Thin web server for the Signoff UI.

Serves ui/static/index.html and exposes one JSON endpoint per Contract function.
USE_MOCK=1 (default) uses ui/mock_core.py; USE_MOCK=0 uses signoff/core.py (Cognee, LLM, Entire).

Run:  .venv/Scripts/python -m uvicorn ui.server:app --port 8000
"""

from __future__ import annotations

import importlib
import logging
import os
from pathlib import Path
from types import ModuleType
from typing import Annotated

from fastapi import FastAPI, Path as PathParam, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from signoff.models import Decision, SignoffError

log = logging.getLogger("signoff.ui")
STATIC_DIR = Path(__file__).resolve().parent / "static"
USE_MOCK = os.environ.get("USE_MOCK", "1").strip() != "0"

_core: ModuleType | None = None


def core() -> ModuleType:
    """The backend module, imported on first use so a broken backend never stops the page loading."""
    global _core
    if _core is None:
        name = "ui.mock_core" if USE_MOCK else "signoff.core"
        try:
            _core = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - shown to the user as a readable error
            log.exception("Could not load %s", name)
            raise SignoffError(f"The backend ({name}) could not start: {type(exc).__name__}. "
                               "Check the server log and your .env.") from exc
    return _core


def call(fn: str, *args, **kwargs):
    func = getattr(core(), fn, None)
    if func is None:
        raise SignoffError(f"The backend does not implement {fn}() yet.")
    return func(*args, **kwargs)


app = FastAPI(title="Signoff", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")


@app.exception_handler(SignoffError)
async def _signoff_error(_: Request, exc: SignoffError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": str(exc)})


@app.exception_handler(Exception)
async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
    log.exception("Unexpected error", exc_info=exc)
    return JSONResponse(status_code=500,
                        content={"error": "Something went wrong on the server. Check the server log."})


@app.middleware("http")
async def _headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# --- Request bodies -----------------------------------------------------------

DecisionId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9]{1,26}-D\d{1,3}$")]


class CheckBody(BaseModel):
    decisions: list[Decision] = Field(max_length=50)
    memory: bool = True


class SignOffBody(BaseModel):
    pr_id: int = Field(ge=1)
    decision_id: str = Field(pattern=r"^[A-Za-z0-9]{1,26}-D\d{1,3}$")
    reviewer: str = Field(min_length=1, max_length=60)


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=500)


# --- Contract endpoints -------------------------------------------------------


@app.get("/api/prs")
def list_prs():
    return [p.model_dump() for p in call("list_prs")]


@app.get("/api/extract/{checkpoint_id}")
def extract(checkpoint_id: Annotated[str, PathParam(max_length=26)]):
    return [d.model_dump() for d in call("extract", checkpoint_id)]


@app.post("/api/check")
def check(body: CheckBody):
    return [v.model_dump() for v in call("check", body.decisions, memory=body.memory)]


@app.post("/api/sign_off")
def sign_off(body: SignOffBody):
    return call("sign_off", body.pr_id, body.decision_id, body.reviewer).model_dump()


@app.get("/api/audit/{pr_id}")
def audit(pr_id: Annotated[int, PathParam(ge=1)]):
    return call("audit", pr_id).model_dump()


@app.get("/api/graph/{decision_id}")
def graph(decision_id: DecisionId):
    return call("graph", decision_id).model_dump()


@app.get("/api/metrics")
def metrics():
    return call("metrics").model_dump()


@app.get("/api/memory")
def memory_status():
    return call("memory_status")


@app.post("/api/ask")
def ask(body: AskBody):
    return call("ask", body.question).model_dump()


# --- UI helpers (not part of the Contract) -------------------------------------


@app.get("/api/config")
def config():
    return {"mock": USE_MOCK}


@app.post("/api/reset")
def reset():
    """Demo reset. Mock only; the real backend resets with `python -m signoff.cli load`."""
    if not USE_MOCK:
        raise SignoffError("Reset is only available in mock mode. Use `python -m signoff.cli load`.")
    core().reset()
    return {"ok": True}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
