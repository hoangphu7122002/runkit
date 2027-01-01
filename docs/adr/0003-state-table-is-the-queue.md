# ADR-0003: The state table is the queue

## Status
Accepted (2026-12-31).

## Context
A job may wait hours for money or GPUs, must be listed, stopped and ordered by priority, and may depend on other jobs. SQS hides waiting messages and limits how long one stays invisible.

## Decision
Jobs are records in the state store. A tick reads them: running ones first, then queued ones by priority and age. While a job waits for room, lower priorities do not start.
No SQS. The store is one port (get, put with version, scan): DynamoDB when deployed, S3 conditional writes otherwise.

## Consequences
- One place to read the whole system.
- A tick scans all jobs: fine for hundreds, not for millions.
- Latency is up to one tick; a written `result.json` also starts one.
- The table needs point-in-time recovery: it is the only state.
