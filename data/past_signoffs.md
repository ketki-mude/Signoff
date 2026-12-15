# Past sign-offs: human-approved precedents (sample data)

## P03 — Use the stdlib csv module for CSV exports
Reviewer: a.rivera. PR #38, 2025-09-15. Approved: CSV exports are written with Python's standard library csv writer instead of adding pandas.
pandas was rejected as a heavy new dependency for plain row output (see STD-5).
Related: STD-5, csv, exports, dependencies

## P07 — Store uploaded receipts in object storage
Reviewer: j.okafor. PR #55, 2025-12-02. Approved: receipt images go to object storage and the database row keeps only the object key.
Related: uploads, object storage

## P12 — Cache the order list per merchant for 60 seconds
Reviewer: a.rivera. PR #71, 2026-01-28. Approved: cache the order list query result per merchant with a 60-second TTL, invalidated when an order is created or updated.
Fixes slow order list loads for large merchants.
Related: api/orders.py, caching, order list
