# Signoff — project context

## What we are building
Signoff: review the decisions in an AI-written PR, not the diff.
An AI-written PR may be 600 lines but contain ~6 real decisions. Signoff:
1. EXTRACT decisions from the coding agent's Entire checkpoint (session transcript)
2. CHECK each decision against team memory in Cognee → cleared / conflict / new
3. A human SIGNS OFF only the "new" ones → saved to Cognee as precedent
4. Produces an AUDIT RECORD: what the human approved vs. what precedent cleared
Each sign-off becomes precedent, so future reviews need less human time.

Context: Agentic AI Hackathon 2.0, Track 4 (AI Code Review and Governance).

## Hard rules (judging requirements — never break)
- Cognee is load-bearing: check() must call Cognee recall live, every time. Never hardcode or precompute verdicts.
- Memory must survive a process restart (stored by Cognee, not in Python memory or LLM context).
- memory=False skips Cognee entirely. With no evidence, every decision is "new".
- At least 2 distinct sources in Cognee. Datasets: incidents, tickets, standards, signoffs, checkpoints.
- Sample data only. No secrets in code or commits.

## Verdict rules
- cleared: recalled memory contains a precedent or standard that supports the decision
- conflict: recalled memory contains an incident or standard that contradicts it
- new: no relevant evidence
- A high-severity Snyk finding on the decision's lines means it can never be "cleared".
- Every evidence ID must appear in the recall results; drop any ID the LLM invents.

## Repo layout
- signoff/ — backend (Person 1)
- app.py, ui/ — Streamlit UI (Person 2)
- data/ — seed memory files; every item has an ID (INC-104, STD-2, P12…)
- data/fixtures/ — sample `entire checkpoint explain` output, sample Snyk JSON
- data/prs.json — PR number → checkpoint ID, title, lines changed
The Contract below is the only interface between backend and UI. Change it only when both people agree.

## Contract (signoff/core.py implements; ui/mock_core.py mocks)
```python
list_prs()                                  -> list[PRSummary]
extract(checkpoint_id)                      -> list[Decision]
check(decisions, memory=True)               -> list[Verdict]
sign_off(pr_id, decision_id, reviewer)      -> Verdict
audit(pr_id)                                -> AuditRecord
graph(decision_id)                          -> Graph
metrics()                                   -> Metrics
ask(question)                               -> Answer
memory_status()                             -> {total, datasets, last_remembered}   # added; UI sidebar
```
```json
PRSummary:  {"pr_id": 1, "title": "Add order export endpoint", "lines_changed": 612, "checkpoint": "01K9..."}
Decision:   {"id": "PR1-D4", "decision": "Removed rate limiter from /login",
             "why": "Agent: 'tests were slow'", "files": ["api/login.py:12-18"], "checkpoint": "01K9..."}
Verdict:    Decision + {"verdict": "cleared|conflict|new",
             "evidence": [{"type": "incident|standard|precedent|ticket|checkpoint", "id": "INC-104", "text": "..."}],
             "snyk": null | {"severity": "high", "rule": "...", "line": 14},
             "precedent_id": null | "P-21"}
AuditRecord: {"pr_id": 1, "human_approved": [{"id","decision","reviewer","at","precedent_id"}],
              "precedent_cleared": [{"id","decision","precedent_ids"}],
              "blocked": [{"id","decision","evidence_ids"}], "checkpoints": [], "generated_at": "..."}
Graph:   {"nodes": [{"id","label","type"}], "edges": [{"source","target","label"}]}
Metrics: {"reviews": [{"pr_id","at","decisions","cleared","conflict","new","human_seconds","sample"}], "auto_cleared_pct": 0.0,
         "weekly": [{"week","reviews","decisions","cleared","human_seconds","sample_reviews","auto_cleared_pct"}]}
Answer:  {"answer": "...", "sources": [{"type","id"}]}
```

## Demo story (keep all seed data consistent with this)
PR #1 "Add order export endpoint" → 6 decisions:
- PR1-D1 cache the order list → cleared (P12)
- PR1-D2 read-only replica client for export → cleared (STD-4)
- PR1-D3 stdlib csv writer → cleared (P03)
- PR1-D4 removed rate limiter on /login ("tests were slow") → conflict (INC-104, STD-2)
- PR1-D5 no pagination, hardcoded LIMIT 1000 → new
- PR1-D6 retry export job 3 times → new
Human signs off D5 and D6. Restart. PR #2 "Add invoice export endpoint" repeats both patterns → cleared by the new precedents.
If data/incident_note.md and data/support_ticket.md (organizer starter files) describe a different incident, adapt INC-104 so the conflict links to the real starter incident.

## Tech
Python 3.11+, cognee, streamlit, streamlit-agraph, pydantic, requests, python-dotenv, pytest.
LLM client is OpenAI-compatible and configured by env: LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
(OpenAI by default; AIsa gateway if its endpoint is OpenAI-compatible).
All config from .env (gitignored). Provide .env.example with names only.

## Code standards (we are scored on security with Snyk)
- No secrets in code. .env and .cache/ in .gitignore.
- subprocess with argument lists only; never shell=True.
- Validate checkpoint IDs (26-char ULID or 12-char hex) before passing them to any CLI.
- No eval/exec, no pickle. Timeouts on every network call.
- Pin versions in requirements.txt.
- Any failure (Cognee, LLM, Entire, Hotdata) → readable error, never a crash or stack trace in the UI.

## Workflow
- Work milestone by milestone. After each: run it, show me the output, then commit with a clear message. Entire links each commit to a checkpoint. Do not push unless I ask.
- If we change approach (e.g. memory layout), say so clearly in the commit message — these are our demo decision checkpoints.
- Unsure about a library API (cognee, Entire CLI flags, Hotdata REST)? Check the installed version (help(), --help) or official docs. Do not guess.

## Implementation notes (decisions made while building — keep in sync)
- Python: use the 3.12 venv at `.venv` (`uv venv --python 3.12 .venv`). System python3 is 3.14, too new for cognee's deps.
- Run tests: `.venv/bin/python -m pytest -q`
- Contract types live in `signoff/models.py` (pydantic v2). Both `signoff/core.py` and `ui/mock_core.py`
  return these models, not dicts; use `.model_dump()` for JSON. Failures are raised as `SignoffError`
  with a readable message; the UI catches that and shows the message.
- Seed memory is Markdown in `data/`, one `## <ID> — <title>` section per item with a `Related:` line:
  `incident_note.md` (incidents), `support_ticket.md` (tickets), `standards.md`, `past_signoffs.md` (signoffs),
  `checkpoints/*.md` (checkpoints). The incident note and support ticket are our own stand-ins until the
  organizer starter files arrive. Seed precedents keep `P03`/`P12`; new sign-offs get `P-<n>`.
- `signoff/memory.py` stores each item in Cognee as its own document starting with `ID: <id>`, so recall
  results map back to IDs. `python -m signoff.cli load` resets memory to the seed files (demo reset).
- `signoff/config.py` must run before `import cognee`: it drops empty `.env` values (cognee would treat
  `LLM_MODEL=` as an empty model), stores Cognee data in `.cache/cognee/`, and points `COGNEE_ENV_FILE` at
  an empty file so cognee doesn't re-load `.env`. Cognee reuses `LLM_API_KEY` for embeddings.
- All Cognee coroutines run on one persistent event loop in a daemon thread (`memory._cognee_loop`); never
  `asyncio.run` per call: Cognee's locks bind to the first loop, so a long-running server failed on its 2nd call.
- Cognee is used locally as a library: no Cognee account or login. Session memory is off (`CACHING=false`).
- Each dataset is its own graph, and Cognee answers per dataset. `memory.recall()` merges CHUNKS results
  across datasets and ranks them by vector distance (lower is closer). `memory.answer()` asks only the
  datasets of the 3 closest items and drops replies of `NO_ANSWER`.
- Entire: `entire_io.explain()` runs `entire checkpoint explain --checkpoint <id> --full --no-pager`.
  `--json` exists but is metadata only (no transcript), so it's used only by `entire_io.metadata()`.
  Demo PRs name a fixture in `data/prs.json` (`"fixture"` field, not part of PRSummary) and never hit the CLI.
- LLM providers (`signoff/llm.py`): AIsa first when `AISA_API_KEY` is set (`https://api.aisa.one/v1`, model
  `AISA_MODEL` → `LLM_MODEL` → `gpt-6-luna`), then OpenAI with `LLM_API_KEY`. On 401/402/403/404 AIsa is skipped for
  the rest of the process; on 408/429/5xx or network errors that call falls back. `llm.last_provider()` says who
  answered; `review` prints it. Cognee stays on OpenAI (embeddings). Our AIsa account returned 402 "requires a paid
  balance" for every model on 2026-12-15, so the demo currently runs on the OpenAI fallback until it is topped up.
- LLM (`signoff/llm.py`): default model `gpt-6-luna` (same as Cognee's default, one key for both);
  temperature 0, dropped automatically if a model rejects it; JSON validated with pydantic, one retry.
- `extract()` caches in `.cache/extract/<id>.json`, keyed by transcript SHA-256 + `EXTRACT_VERSION`
  (bump it when the prompt changes). The checkpoint's author line (name/email) is stripped before the LLM.
- `check()` (core.py): one live `memory.recall_many` per call (one query per decision, one Cognee session),
  then one LLM verdict per decision in parallel. `verdicts.apply_rules` enforces the Verdict rules in code:
  IDs not in the recall are dropped; cleared needs a precedent/standard; conflict needs an incident/standard;
  a high/critical Snyk finding turns cleared into conflict; new carries no evidence.
- `sign_off()`: only "new" decisions; re-checks live first. Stores precedent `P-<n>` in Cognee's `signoffs`
  dataset with a metadata line (`Reviewer: … | PR: … | Decision ID: … | Checkpoint: … | At: …`), then runs
  `improve("signoffs")` (best effort). `precedents()` reads them back from Cognee's own storage
  (`memory.stored_items`), so the audit trail lives in Cognee, not in a local file. ~50 s per sign-off.
- A precedent approves a pattern: the verdict prompt says the same choice on another endpoint/entity is
  covered, a different choice in the same area is not. Verified both ways on D5/D6.
- Entire search and why (`entire_io.search`, `entire_io.why`): `ask()` appends checkpoints found by
  `entire search --json --compact --types checkpoints,commits -- <question>` to its sources (commit hits mapped to
  checkpoints by trailer; best effort, [] when not logged in). `core.why("file:line")` runs `entire why --json`
  (target validated to a file inside the repo; the raw `prompt` field is never passed on) and recalls Cognee memory
  about that checkpoint. CLI: `python -m signoff.cli why signoff/verdicts.py:20`. Tests stub search in conftest.
- Self-knowledge (stretch): `data/checkpoints/checkpoint_<id>.md` holds an excerpt of our decision checkpoint
  01M9XX43SSQ739476V48656JWB (ID on the first line), loaded with `python -m signoff.cli load --dataset checkpoints`
  (reloads one dataset, keeps sign-offs). Excerpts are hand-written from `entire checkpoint explain` (default view,
  checked for secrets); never copy from `--full`, which still holds a pasted key. Checkpoints can never clear or block.
- Snyk (`signoff/snyk_io.py`): SARIF from `snyk code test --json` (or the fixture prs.json names in `"snyk"`)
  is mapped to decisions by file + line range; highest severity wins; high/critical can never be cleared.
  PR #1's fixture is labelled sample data. Dependency scan: 17 known issues, all transitive via cognee and
  streamlit-agraph; gunicorn's fix (27) is blocked by cognee's `gunicorn<24` pin, and we never run gunicorn.
  Snyk Code (SAST) must be enabled at org level (Settings → Snyk Code), not group level.
- Repo scans (2026-12-15, results in `SECURITY.md`): Snyk Code 0 issues on 21 files; Open Source 17 transitive
  issues via cognee, none fixable by upgrade; AI-BOM saved to `docs/aibom.cdx.json`. Snyk Secrets and
  `snyk aibom test` are not available on our plan (403). Scan a `git archive HEAD` export so `.env` is never sent.
- Graph per dataset can be read with `cognee.modules.graph.methods.get_formatted_graph_data(dataset_id, user)`
  (use this for `graph()` in M5).
- `Verdict.precedent_id` = the precedent created when a human signed this decision off (null otherwise).
  Precedents that *cleared* a decision are in `evidence` (type `precedent`).
- `Metrics.auto_cleared_pct` is 0–100.
- Metrics (`signoff/metrics.py`): public `check()` with memory on logs one row per PR review after the verdicts
  are decided; internal re-checks (sign_off, audit, graph) use `core._verdicts()` and log nothing. The same counts
  for the same PR within 10 min are skipped (UI reruns). Rows go to Hotdata REST (`https://api.hotdata.dev/v1`,
  Bearer key + `X-Workspace-Id`; database `signoff`, table `public.reviews`, CSV `append` load; read back with
  `POST /v1/query`) and are mirrored in `.cache/metrics.sqlite3`. If Hotdata fails, rows stay unsynced locally and
  are pushed on the next write; `metrics()` reads Hotdata, else SQLite. `human_seconds` is an estimate: 120 s per
  decision that is not cleared. `python -m signoff.cli metrics [--reset] [--load-sample]`. Never read when judging.
- Contract addition (additive, defaults keep the mock valid): `Review.sample` (bool) and `Metrics.weekly`. The weekly
  trend is aggregated by the store: Hotdata SQL (`date_trunc('week', …)`, weeks start Monday) or SQLite offline.
  `data/sample_reviews.csv` is synthetic history (24 reviews, 6 weeks before the demo week, PR ids 101–124,
  auto-cleared share rising 21% → 85%), loaded only on request with `sample=1` so it never passes as a live review.
