# Incident note (sample data)

## INC-104 — Credential-stuffing attack on /login after the rate limiter was removed
Date: 2026-03-11. Severity: SEV-1. A change to api/login.py removed the per-IP and per-account rate limiter on POST /login because the integration tests were slow.
Over six hours an attacker replayed about 48,000 leaked username/password pairs; 212 customer accounts were taken over and used to place fraudulent orders.
Root cause: rate limiting on an authentication endpoint was removed without security review. Fix: limiter restored (5 attempts per minute per IP and per account), tests use the limiter's test override, and standard STD-2 was created.
Related: STD-2, TCK-311, api/login.py, rate limiting, authentication
