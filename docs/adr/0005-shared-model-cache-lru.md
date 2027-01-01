# ADR-0005: A shared model cache with LRU

## Status
Accepted (2026-12-31).

## Context
Downloading weights on a GPU burns money, and a volume per project stores the same model twice.

## Decision
Each account has one Volume `rk-models` for all projects. An index in the state store holds size, state, last use, users and pin per model.
A missing model is downloaded on a CPU Sandbox before the GPU starts; jobs that ask for it share the download.
Above 700 GB the least recently used models go, down to 550 GB. Models in use, downloading or pinned stay.
The pool prefers an account that already has the model.

## Consequences
- The cache is a copy: losing it costs a download.
- The index, not file times, says what is old.
- Each account keeps its own copy.
- A download that fails 3 times fails the jobs for an hour.
