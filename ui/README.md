# Signoff web UI

A single page (`ui/static/index.html`) served by a thin FastAPI app (`ui/server.py`) with one JSON
endpoint per Contract function. It talks to `ui/mock_core.py` (sample data, no keys) by default, or
to the real backend in `signoff/core.py` (Cognee, LLM, Entire) with `USE_MOCK=0`.

## Run it

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ketki-mude/Signoff.git
cd Signoff
git checkout ui/frontend
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt   # macOS/Linux: .venv/bin/python
```

Mock backend (no API keys needed):

```bash
.venv/Scripts/python -m uvicorn ui.server:app --port 8000
```

Open http://127.0.0.1:8000/.

Real backend: copy `.env.example` to `.env`, set `LLM_API_KEY`, load memory once, then start with
`USE_MOCK=0`:

```bash
.venv/Scripts/python -m signoff.cli load          # about 90 s
USE_MOCK=0 .venv/Scripts/python -m uvicorn ui.server:app --port 8000
# Windows PowerShell:  $env:USE_MOCK="0"; .venv/Scripts/python -m uvicorn ui.server:app --port 8000
```

On the real backend a review takes about 30 s and a sign-off about 50 s. The UI saves sign-offs in
the background, so you can keep reviewing.

## Demo reset

- Mock: `curl -X POST http://127.0.0.1:8000/api/reset` (or delete `.cache/mock_state.json`).
- Real: `python -m signoff.cli load` and `python -m signoff.cli metrics --reset`.
- Blocks live only in the browser (the Contract has no `block()` yet): clear the site's local storage.

`MOCK_SIGNOFF_DELAY=<seconds>` makes the mock's sign-off slow like the real one, to test the UI.

## Notes

- `uvicorn --reload` can hang on Windows; restart the server by hand after Python changes. The HTML
  is read on every request, so page changes only need a browser refresh.
- Errors from the backend (`SignoffError`) come back as `{"error": "..."}` with status 400 and are
  shown in the page as a readable banner; anything unexpected is a 500 with a generic message.
- Tests: `.venv/Scripts/python -m pytest -q` (`tests/test_ui_server.py` covers the server and mock).
