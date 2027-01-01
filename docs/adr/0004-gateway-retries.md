# ADR-0004: The gateway retries, Modal does not

## Status
Accepted (2026-12-31).

## Context
Two parties that retry give two budgets and, at worst, two live runs of one job.

## Decision
A Sandbox runs once. The job rules decide what follows from the termination reason.
- Preempted, platform error, scheduling time-out, memory contention, failed start, lost, never started: a new run, up to `max_attempts`.
- Spend limit: a new run that does not count.
- Exit 0: succeeded. Anything else: failed.
The new run loads the latest checkpoint.

## Consequences
- Every run is in the job's history with its reason and cost.
- A job without checkpoints starts from zero.
- A user's own bug costs one run; `rk resume` or `rk rerun` is deliberate.
