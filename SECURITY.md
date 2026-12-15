# Security

Signoff is a hackathon project and every item in `data/` is sample data. This page covers how the code
handles secrets and untrusted input, and what Snyk found when we scanned the repo.

## Secrets

- Configuration comes from `.env`, which is gitignored. `.env.example` lists the variable names only.
- No keys or tokens are in the code or the commit history.
- Before a checkpoint transcript goes to the LLM, its author line (name and email) is stripped.
- The checkpoint excerpts in `data/checkpoints/` are written by hand from Entire's default view, never copied
  from the `--full` transcript.

## Untrusted input

- **Subprocesses.** Entire and Snyk run with fixed argument lists, never `shell=True`, and with timeouts.
- **Checkpoint IDs.** An ID must be a 26-character ULID or a 12-character hex ID before it reaches the Entire CLI.
- **Fixture names.** Names from `data/prs.json` are checked against a pattern and must resolve inside
  `data/fixtures/`.
- **LLM output.** It is validated with pydantic. Evidence IDs that are not in the Cognee recall results are
  dropped, and the verdict rules are enforced in code, not left to the model.
- **Reviewer names.** They are limited to letters, digits, `. _ @ -` and spaces, up to 60 characters.
- **Network calls.** Every call (LLM, Hotdata) has a timeout. The LLM base URL must be https, except
  localhost.
- **SQL.** The local metrics store uses constant SQL with bound parameters.
- **No `eval`, `exec` or `pickle`.**
- **Errors.** Failures are raised as `SignoffError` with a readable message, so users never see a stack trace.

## Snyk scan results

Scanned on 2026-12-15 with Snyk CLI 1.1309.1, on the committed tree (no `.env`, `.cache/` or `.venv/`).

| Scan | Result |
|---|---|
| Snyk Code (SAST) | **0 issues** at any severity, 21 Python files |
| Snyk Open Source | 176 dependencies, 17 known issues, all transitive through `cognee`; no license issues |
| AI-BOM | [docs/aibom.cdx.json](docs/aibom.cdx.json) (CycloneDX 1.6): model `gpt-6-luna`, service `openai`, library `litellm` |
| Snyk Secrets, AI-BOM policy test | Not available on our Snyk plan |

### The 17 dependency issues

None has a fixed version except gunicorn, so none can be resolved by upgrading. gunicorn's fix (27.0.0) is
blocked by cognee's `gunicorn<24` pin.

| Package | Issues | Where the flaw is | Exposure in Signoff |
|---|---|---|---|
| orjson 3.13.0 | 2 critical, 1 high, 1 medium | `dumps()` / `loads()` buffer handling | Used inside cognee on our own seed data and sign-offs, not on user uploads. No patched version yet |
| litellm 1.113.5 | 3 high, 2 medium, 1 low | LiteLLM proxy server: SSO, JWT and team-key auth | Not reachable: cognee uses litellm as a client library; we never run the proxy |
| httpx 0.29.0 | 1 high, 1 medium | Decompressing response bodies | Responses come only from OpenAI and Hotdata |
| gunicorn 23.0.0 | 1 medium | HTTP request smuggling | Not reachable: we never start gunicorn |
| pyyaml 6.0.5 | 1 medium | CPU use on hostile YAML | We parse no untrusted YAML |
| loguru 0.7.3 | 1 medium | ReDoS in colour markup parsing | Only our own log messages |
| pillow 13.0.0 | 1 medium | Integer overflow in `ImageMath` | We do no image processing |
| setuptools 84.2.1 | 1 medium | Package discovery during builds | Build time only |

We will upgrade when fixed versions ship, especially for orjson.

## Re-run the scans

```bash
snyk code test
snyk test --file=requirements.txt --package-manager=pip --command=.venv/bin/python
snyk aibom --json-file-output=docs/aibom.cdx.json
```
