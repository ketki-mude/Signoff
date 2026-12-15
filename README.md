<p align="center">
  <img src="docs/banner.svg" alt="Signoff: review the decisions in an AI-written PR, not the diff. Track 4, AI Code Review and Governance." width="100%">
</p>

# Signoff

**Review the decisions in an AI-written PR, not the diff.**
Agentic AI Hackathon 2.0 · Track 4: AI Code Review and Governance

## Problem

Coding agents now write whole pull requests. A 600-line agent PR usually holds only about six real
decisions: cache this list, use the replica, drop a rate limiter because "tests were slow". Code review
was not built for that.

- **Reviewers read lines, not decisions.** The one risky choice is buried among 600 routine lines.
- **The reasons are lost.** Why the agent chose something lives in its session, which the reviewer never sees.
- **Teams keep re-deciding.** The same pattern is approved by hand on every PR, and an incident from last
  month is forgotten by the next agent.
- **Governance needs evidence.** Auditors ask who approved a change and on what basis; "LGTM" on a diff
  does not answer that.

## Solution

Signoff turns a PR into its decisions and checks each one against what the team already knows.

1. **Extract** the decisions from the coding agent's **Entire** checkpoint, each with the agent's own reason
   and the files and lines it touched.
2. **Check** every decision against team memory in **Cognee**: incidents, support tickets, standards, past
   sign-offs and checkpoints. **Snyk** findings on the same lines are added.
3. **Verdict:** `cleared` (precedent or standard supports it), `conflict` (an incident or standard
   contradicts it) or `new` (no evidence).
4. **A person signs off only the `new` decisions.** Each sign-off is saved to Cognee as precedent, so the
   next PR with the same pattern is cleared with no human time.
5. **Audit record:** what a person approved, what precedent cleared, and what is blocked. Every review is
   logged to **Hotdata**, so the team can see human review time fall week by week.

## Architecture

<p align="center">
  <img src="docs/architecture.svg" alt="How a review flows: an AI-written pull request's Entire checkpoint is read and its decisions extracted. Each decision is checked with live Cognee recall and Snyk findings, and comes out cleared, conflict or new. A person signs off only new decisions, which are saved to Cognee as precedent. Every verdict goes to the audit record and every review is logged to Hotdata." width="100%">
</p>

| Step | Module | What happens |
|---|---|---|
| Extract | `signoff/core.py` `extract()` | `entire checkpoint explain --checkpoint <id> --full` gives the agent's session. An LLM lists 3–8 real decisions, each with its reason and file:line ranges. The author line is stripped first; results are cached by transcript hash. |
| Check | `core.check()` + `signoff/verdicts.py` | One live Cognee recall per decision, then one LLM verdict per decision, in parallel. The verdict rules are then enforced in code. |
| Snyk | `signoff/snyk_io.py` | SARIF from `snyk code test` is mapped to decisions by file and line. A high or critical finding can never be `cleared`. |
| Sign off | `core.sign_off()` | Only `new` decisions, re-checked live first. Stored in Cognee's `signoffs` dataset as precedent `P-<n>` with reviewer, PR, decision and checkpoint, then the graph is refined with `improve()`. |
| Audit | `core.audit()` | Read back from Cognee's own storage, so the audit trail lives in memory, not in a local file. |
| Graph · Ask | `core.graph()`, `core.ask()` | Decision → evidence → related items, and plain-language questions answered from the knowledge graph. |
| Metrics | `signoff/metrics.py` | Every memory-on review is logged to Hotdata; the weekly trend is computed with Hotdata SQL. |

### Verdict rules (enforced in code)

| Verdict | Needs |
|---|---|
| `cleared` | Recalled memory holds a **precedent or standard** that supports the decision |
| `conflict` | Recalled memory holds an **incident or standard** that contradicts it |
| `new` | No relevant evidence. Only these go to a person |

- A high or critical Snyk finding on the decision's lines means it can never be `cleared`.
- Every evidence ID must appear in the recall results. IDs the LLM invents are dropped.
- With memory switched off (`memory=False`), Cognee is skipped and every decision is `new`.
- A precedent approves a pattern: the same choice on another endpoint is covered ("retry the order export 3
  times" clears "retry the invoice export 3 times"); a different choice in the same area is not.
- Checkpoints and tickets are context only: they can never clear or block a decision on their own.

## Demo story

**PR #1 "Add order export endpoint"** (612 lines) has 6 decisions:

| ID | Decision | Verdict | Evidence |
|---|---|---|---|
| PR1-D1 | Cache the order list for 60 s | cleared | P12 (past sign-off) |
| PR1-D2 | Read-only replica client for the export | cleared | STD-4 |
| PR1-D3 | Standard-library `csv` writer | cleared | P03 |
| PR1-D4 | Removed the rate limiter on `/login` ("tests were slow") | **conflict** | INC-104, STD-2, Snyk high |
| PR1-D5 | No pagination, hard-coded `LIMIT 1000` | new | — |
| PR1-D6 | Retry the export job 3 times | new | — |

The reviewer reads 2 decisions instead of 612 lines and signs off D5 and D6. They become precedents P-13 and
P-14 in Cognee. After a process restart, **PR #2 "Add invoice export endpoint"** repeats both patterns and
comes out 4 of 4 cleared, with no human time.

## Partner tools

| Tool | Features we use | Role in Signoff |
|---|---|---|
| **Cognee** | `remember`, `recall` (chunks, ranked across datasets), `improve`, graph completion, per-dataset knowledge graphs, on-disk storage | Load-bearing team memory. Every `check()` recalls live; nothing is precomputed. Five datasets (`incidents`, `tickets`, `standards`, `signoffs`, `checkpoints`), every item stored with its ID so evidence traces to a source. Sign-offs are written back and the graph refined. Memory survives restarts. |
| **Entire** | `entire checkpoint explain --full`, `--json` metadata, `entire search` (semantic search over checkpoints and commits), `entire why` (the commit and checkpoint behind a line), commit ↔ checkpoint trailers | The input: decisions come from the agent's checkpoint, not from the diff. `ask()` adds the agent sessions that Entire search finds to its sources, and `why <file>:<line>` traces a line of code to its commit and checkpoint, then recalls what Cognee remembers about that checkpoint. Signoff was built with Entire on: every milestone commit links to its checkpoint, and one of our own checkpoints is in Cognee, so Signoff can explain how it was built. |
| **Snyk** | Snyk Code (SARIF), Snyk Open Source, AI-BOM, `snyk monitor` | Findings feed the verdicts: a high finding blocks clearing. The repo itself is scanned (Snyk Code: 0 issues) and tracked in the Snyk dashboard; see [SECURITY.md](SECURITY.md). |
| **Hotdata** | REST API: workspaces, databases, CSV `append` loads, SQL `query` with `date_trunc` | Stores one row per review and computes the weekly trend with SQL. Numbers only: metrics are never read when deciding a verdict. Local SQLite mirror when offline. |
| **AIsa** | OpenAI-compatible gateway (`https://api.aisa.one/v1`, chat completions with JSON mode) | With `AISA_API_KEY` set, Signoff's own LLM calls (extracting decisions, verdicts, answers) go through AIsa first. If AIsa refuses (no balance, rate limit, outage), Signoff falls back to OpenAI and the review output says which provider answered. Cognee stays on OpenAI, because its stored embeddings come from OpenAI. |

## Review metrics in Hotdata

Every review with memory on writes one row to Hotdata: PR, time, decisions, cleared, conflict, new and
human time (estimated at 120 s per decision a person must read). Hotdata aggregates the weekly trend with
SQL, so the team can watch precedent take over the routine decisions.

To show a longer trend, `data/sample_reviews.csv` holds **synthetic** history: 24 reviews over the 6 weeks
before the demo. It is loaded only on request (`metrics --load-sample`), and every row carries
`sample=1` in Hotdata, in the local mirror and in the output, so it never passes as a live review.

```
$ python -m signoff.cli metrics --load-sample
Weekly trend, aggregated by Hotdata SQL:

WEEK OF     REVIEWS DECISIONS  CLEARED  AUTO % HUMAN MIN  NOTE
2026-11-02        4        28        6   21.4%        44  sample ####
2026-11-09        4        23        7   30.4%        32  sample ######
2026-11-16        4        23       10   43.5%        26  sample #########
2026-11-23        4        22       14   63.6%        16  sample #############
2026-11-30        4        21       15   71.4%        12  sample ##############
2026-12-07        4        20       17   85.0%         6  sample #################
2026-12-14        2        10        9   90.0%         2  live   ##################
```

The last row is our two live reviews of PR #1 and PR #2 after the sign-offs.

## Scope

**In scope (built and tested)**

- The backend contract the UI uses: `list_prs`, `extract`, `check`, `sign_off`, `audit`, `graph`, `metrics`,
  `ask` (`signoff/core.py`), plus a CLI that runs the whole demo.
- Cognee memory with 5 datasets that survives restarts, and precedent learning from sign-offs.
- Decision extraction from Entire checkpoints, through the live CLI or from sample checkpoint files.
- Snyk findings in verdicts; Snyk scans of this repo.
- Audit record as Markdown, labelled as change-review evidence that supports SOC 2 CC8.1.
- Review metrics in Hotdata with a weekly trend.
- 119 pytest tests; Cognee, the LLM and Hotdata are faked, so the tests need no network.
- Streamlit UI (`app.py`, `ui/`) on the same contract.

**Out of scope for the hackathon**

- Posting verdicts as GitHub PR comments or gating merges in CI.
- Measured reviewer time; we estimate 120 s per decision a person reads.
- A live Snyk scan per PR: PR #1 uses sample Snyk output (the live `snyk code test` path exists).
- Real team data: every incident, ticket, standard and precedent in `data/` is sample data.
- Access control between teams, and expiring or revoking precedents.

## Decision checkpoint

**`01M9XX43SSQ739476V48656JWB`** (commit `5c06235`, M4). After the first human sign-offs, PR #2's
`LIMIT 1000` decision stayed `new` even though Cognee recalled the matching precedent as its closest item. The
verdict prompt read a precedent as approval for one endpoint only. We changed it so a precedent approves a
pattern, then checked both ways: PR #2 became 4 of 4 cleared, and without the precedents PR #1's D5 and D6
are still `new`. An excerpt of this checkpoint is in Cognee's `checkpoints` dataset, so
`ask "How was Signoff built…"` cites it, and Entire search ranks it first for "how does a precedent clear a
decision". `why signoff/verdicts.py:20` traces the pattern rule in the verdict prompt back to this checkpoint:

```
$ python -m signoff.cli why signoff/verdicts.py:20
signoff/verdicts.py:20  A precedent approves a pattern: it also covers the same choice applied to another endpoint,

Commit      5c062352  M4: sign_off() saves human approvals to Cognee as precedents
Checkpoint  01M9XX43SSQ739476V48656JWB  (Claude Code, claude-opus-5-5, 2026-12-15T22:28:13Z)
Team memory (live Cognee recall):
  01M9XX43SSQ739476V48656JWB   [checkpoint] Entire checkpoint 01M9XX43SSQ739476V48656JWB: how Signoff decides that
  P-14                         [precedent] Retry the export job up to three times when it fails.
  P-13                         [precedent] Limit each export query to 1,000 orders without pagination.
```

Each milestone has its own checkpoint, listed in the `Entire-Checkpoint` trailer of its commit.

## Run it

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), an OpenAI API key and, for live checkpoints, the
Entire CLI.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env        # set LLM_API_KEY; HOTDATA_API_KEY is optional
```

Demo from the command line (`python` below means `.venv/bin/python`):

```bash
python -m signoff.cli load                    # reset Cognee memory to the seed files in data/
python -m signoff.cli metrics --reset         # clear the review log
python -m signoff.cli metrics --load-sample   # optional: 6 weeks of synthetic history
python -m signoff.cli review --pr 1 --no-memory   # without memory: 6 new
python -m signoff.cli review --pr 1           # 3 cleared, 1 conflict, 2 new
python -m signoff.cli signoff --pr 1 --decision PR1-D5 --reviewer alice
python -m signoff.cli signoff --pr 1 --decision PR1-D6 --reviewer alice
python -m signoff.cli review --pr 2           # new process, same memory: 4 of 4 cleared
python -m signoff.cli audit --pr 1 --markdown audit_pr1.md
python -m signoff.cli graph --decision PR1-D4
python -m signoff.cli ask "Why can't we remove the rate limiter on /login?"
python -m signoff.cli why signoff/verdicts.py:20   # Entire: commit + checkpoint behind a line; Cognee: what memory holds on it
python -m signoff.cli metrics                 # weekly trend from Hotdata
```

Loading takes about 90 s, a review about 30 s, and a sign-off about 50 s (Cognee stores the precedent and
refines its graph).

Run the tests:

```bash
.venv/bin/python -m pytest -q
```

## Repo layout

| Path | Contents |
|---|---|
| `signoff/core.py` | The contract the UI uses |
| `signoff/memory.py` | Cognee: load seed data, recall, answer, store precedents |
| `signoff/verdicts.py` | Verdict prompt and the rules enforced in code |
| `signoff/entire_io.py`, `snyk_io.py`, `metrics.py`, `llm.py` | Entire CLI, Snyk SARIF, Hotdata metrics, LLM client |
| `signoff/cli.py` | Command-line interface for everything above |
| `data/` | Sample memory (every item has an ID: INC-104, STD-2, P12 …), sample checkpoints, Snyk output, review history, `prs.json` |
| `docs/` | Architecture diagram, banner, Snyk AI-BOM |
| `tests/` | pytest suite |

`CLAUDE.md` holds the full contract and implementation notes.

## Security and governance

- No secrets in code; configuration comes from a gitignored `.env`. Subprocesses use argument lists with
  timeouts, checkpoint IDs are validated before they reach a CLI, and every network call has a timeout.
  Details and Snyk results are in [SECURITY.md](SECURITY.md).
- The audit record supports change-management evidence (SOC 2 CC8.1): who approved which decision, and which
  precedent cleared the rest. It does not by itself establish compliance.
