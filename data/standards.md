# Engineering standards (sample data)

## STD-1 — Secrets come from the environment, never from code
API keys, passwords and tokens are read from environment variables or the secret manager.
They are never committed, logged or hardcoded in source files.
Related: config, secrets, .env

## STD-2 — Authentication endpoints must be rate limited
POST /login, /password-reset and /token enforce rate limiting: at most 5 attempts per minute per IP address and per account.
The limiter must never be removed or disabled to make tests faster; tests use the RATE_LIMIT_TEST_OVERRIDE fixture instead.
Any change to authentication rate limits needs security team sign-off. Created after incident INC-104.
Related: INC-104, api/login.py, rate limiting, authentication

## STD-3 — No personal data in logs
Logs must not contain email addresses, full names, payment details, passwords or session tokens.
Log internal IDs instead.
Related: logging, privacy

## STD-4 — Bulk reads, reports and exports use the read-only replica
Reports, exports and other bulk read workloads use the read-only replica client (db.replica()), never the primary database.
The primary is reserved for checkout and other transactional traffic.
Related: db/client.py, exports, reports, read replica

## STD-5 — Prefer the standard library over new dependencies
Prefer the Python standard library. Adding a third-party dependency needs a security review and a pinned version in requirements.txt.
Related: requirements.txt, dependencies
