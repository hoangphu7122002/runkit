# ADR-0001: One pool hides the accounts

## Status
Accepted (2026-12-31).

## Context
Compute credit is split over several Modal accounts. Code that knows the accounts has to repeat the money rules in every place, and users have to pick one by hand.

## Decision
`PoolManager` is the only use case that chooses an account. Its `start`, `check`, `stop`, `quote` and `capacity` take and return no account name. Job records, API answers and the page never show one.
Choice: among accounts with the money and the GPUs free, the one that holds most of the job's models, then the one with the least free money.
An account out of credit rests until the next month (UTC).

## Consequences
- Adding or removing an account needs no code change.
- One account is a valid pool.
- A job cannot span accounts, so the largest job is bounded by one account.
- Debugging an account needs its Modal dashboard.
- The model cache and `rk shell` know accounts too, below the same door.
