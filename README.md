# Signoff

**Review the decisions in an AI-written PR, not the diff.**

Agentic AI Hackathon 2.0 · Track 4: AI Code Review and Governance

A coding agent can write a 600-line pull request that contains only about six real decisions: cache this,
drop that limiter, retry three times. Reviewers still read all 600 lines, and the reasons behind the
decisions sit in the agent's session, out of sight. Signoff reads that session, pulls out the decisions, and
checks each one against what the team already knows. A human only signs off the decisions that are new.
Every sign-off becomes precedent, so each review needs less human time than the last.

## How it works

```mermaid
flowchart LR
    A[Entire checkpoint<br/>agent session] -->|extract| B[Decisions<br/>PR1-D1 … D6]
    B -->|check: live recall| C[(Cognee memory<br/>incidents · tickets · standards<br/>signoffs · checkpoints)]
    S[Snyk findings] --> D
    C --> D{Verdict}
    D -->|cleared| E[Precedent or standard supports it]
    D -->|conflict| F[Incident or standard contradicts it]
    D -->|new| G[Human signs off]
    G -->|saved as precedent P-n| C
    E & F & G --> H[Audit record]
```

1. **Extract.** Read the coding agent's Entire checkpoint (the session transcript) and
   list the real decisions, each with the agent's own reason and the files and lines it touched.
2. **Check.** For each decision, recall team memory from Cognee, live, on every call. An LLM proposes a
   verdict and the rules below are then enforced in code.
3. **Sign off.** A human approves only the decisions that are `new`. The approval is stored in Cognee as a
   precedent, with reviewer, PR, decision and checkpoint.
4. **Audit.** A record of what the human approved, what precedent cleared, and what is blocked.

### Verdict rules (enforced in code, `signoff/verdicts.py`)

| Verdict | Needs |
|---|---|
| `cleared` | Recalled memory holds a **precedent or standard** that supports the decision |
| `conflict` | Recalled memory holds an **incident or standard** that contradicts it |
| `new` | No relevant evidence. Only these go to a human |

- A high or critical Snyk finding on the decision's lines means it can never be `cleared`.
- Every evidence ID must appear in the recall results. IDs the LLM invents are dropped.
- With memory switched off (`memory=False`), Cognee is skipped and every decision is `new`.
- A precedent approves a pattern: the same choice on another endpoint is covered ("retry the order export 3
  times" clears "retry the invoice export 3 times"), a different choice in the same area is not.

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

## Sponsor tools

| Tool | What it does in Signoff |
|---|---|
| **Cognee** | The team memory, and load-bearing: every `check()` calls Cognee recall live; nothing is precomputed. Five datasets (`incidents`, `tickets`, `standards`, `signoffs`, `checkpoints`), each item stored with its ID so evidence maps back to sources. Sign-offs are written back with `remember` and refined with `improve`. `ask()` answers questions with graph completion, and `graph()` shows decision → evidence → related items. Memory is on disk and survives restarts. |
| **Entire** | The input: `entire checkpoint explain --checkpoint <id> --full` gives the agent session that decisions are extracted from. Signoff was built with Entire on: every milestone commit carries an `Entire-Checkpoint` trailer, and an excerpt of one of our own checkpoints is loaded into Cognee, so Signoff can answer how it was built (see below). |
| **Snyk** | Snyk Code findings (SARIF) are mapped onto decisions by file and line; a high finding blocks clearing. The repo itself is scanned with Snyk Code, Snyk Open Source and AI-BOM; see [SECURITY.md](SECURITY.md). |
| **Hotdata** | Stores review metrics (decisions, cleared, conflict, new, human seconds per review) through its REST API, with a local SQLite fallback. Numbers only: metrics are never read when deciding a verdict. |
| **AIsa** | The LLM client is OpenAI-compatible; setting `LLM_BASE_URL` routes it through a gateway such as AIsa. Our demo runs on OpenAI directly. |

## Decision checkpoint

**`01M9XX43SSQ739476V48656JWB`** (commit `5c06235`, M4). After the first human sign-offs, PR #2's
`LIMIT 1000` decision stayed `new` even though Cognee recalled the matching precedent as its closest item. The
verdict prompt read a precedent as approval for one endpoint only. We changed it so a precedent approves a
pattern, then checked both ways: PR #2 became 4 of 4 cleared, and without the precedents PR #1's D5 and D6
are still `new`. An excerpt of this checkpoint is in Cognee's `checkpoints` dataset, so
`ask "How was Signoff built…"` cites it.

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
python -m signoff.cli review --pr 1 --no-memory   # without memory: 6 new
python -m signoff.cli review --pr 1           # 3 cleared, 1 conflict, 2 new
python -m signoff.cli signoff --pr 1 --decision PR1-D5 --reviewer alice
python -m signoff.cli signoff --pr 1 --decision PR1-D6 --reviewer alice
python -m signoff.cli review --pr 2           # new process, same memory: 4 of 4 cleared
python -m signoff.cli audit --pr 1 --markdown audit_pr1.md
python -m signoff.cli graph --decision PR1-D4
python -m signoff.cli ask "Why can't we remove the rate limiter on /login?"
python -m signoff.cli metrics                 # reviews and % cleared without a human
```

Loading takes about 90 s, a review about 30 s, and a sign-off about 50 s (Cognee stores the precedent and
rebuilds its graph).

Run the tests (Cognee, the LLM and Hotdata are faked; no network):

```bash
.venv/bin/python -m pytest -q
```

## Repo layout

| Path | Contents |
|---|---|
| `signoff/core.py` | The contract the UI uses: `list_prs`, `extract`, `check`, `sign_off`, `audit`, `graph`, `metrics`, `ask` |
| `signoff/memory.py` | Cognee: load seed data, recall, answer, store precedents |
| `signoff/verdicts.py` | Verdict prompt and the rules enforced in code |
| `signoff/entire_io.py`, `snyk_io.py`, `metrics.py`, `llm.py` | Entire CLI, Snyk SARIF, Hotdata metrics, LLM client |
| `signoff/cli.py` | Command-line interface for everything above |
| `data/` | Seed memory (every item has an ID: INC-104, STD-2, P12 …), sample checkpoints and Snyk output, `prs.json` |
| `tests/` | pytest suite |

All data in `data/` is sample data. `CLAUDE.md` holds the full contract and implementation notes.

## Governance note

The audit record is labelled as change-review evidence that supports SOC 2 CC8.1 (change management). It
records who approved which decision and which precedent cleared the rest; it does not by itself establish
compliance.
