01M9XX43SSQ739476V48656JWB

# Entire checkpoint 01M9XX43SSQ739476V48656JWB: how Signoff decides that a precedent applies

Source: `entire checkpoint explain 01M9XX43SSQ739476V48656JWB` (commit 5c06235, "M4: sign_off() saves human
approvals to Cognee as precedents"). Agent: Claude Code. Created 2026-12-15 22:28 UTC.
Files changed: signoff/core.py, signoff/memory.py, signoff/verdicts.py, signoff/cli.py, tests/test_check.py,
tests/test_signoff.py, CLAUDE.md.

## What we tried
sign_off() stores a human approval in Cognee as a precedent (P-13 for PR1-D5 "no pagination, LIMIT 1000",
P-14 for PR1-D6 "retry the export job 3 times"). The first verdict prompt said a precedent clears a decision
only if it is "about this specific choice". After the sign-offs and a restart, PR #2 came out with D4 (retry)
cleared by P-14, but D3 (LIMIT 1000 on the invoice export) still "new".

## What we learned
Cognee recall was right: P-13 was the closest item to PR2-D3 (vector distance 0.32). The LLM verdict was too
literal: "The precedent limits order exports, not invoice export queries." A precedent records a human
approving a pattern, so reading it as approval for one endpoint only defeats the point of saving it.

## What changed
The verdict prompt now says a precedent approves a pattern: the same choice on another endpoint, job or entity
is covered ("retry the order export job 3 times" clears "retry the invoice export job 3 times"), but a
different choice in the same area is not ("cache the order list" does not clear "remove pagination from the
order list"). Checked both ways: PR #2 is now 4 of 4 cleared with no human time, and without P-13/P-14,
PR1-D5 and PR1-D6 still come out "new" ("No recalled item addresses limiting export queries without
pagination").

Related: P-13, P-14, PR2-D3, signoff/verdicts.py, precedent, verdict prompt
