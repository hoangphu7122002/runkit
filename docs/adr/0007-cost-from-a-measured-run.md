# ADR-0007: Cost comes from a measured run

## Status
Accepted (2026-12-31).

## Context
Speed of a GPU on a given job cannot be derived from its price. A wrong `max_hours` wastes credit or cuts the job.

## Decision
A measure is a short real run that stops once the progress bar (tqdm or `progress 30/600`) gives a speed. Hours = setup + total / speed. The hold is 1.25 x that, at most 24 h.
`rk go` measures first (the trial), then asks before it starts. The same code, command, GPU and length is not measured twice.

## Consequences
- A job must show progress, else there is no estimate.
- A trial costs a few cents and minutes; `--no-trial` skips it.
- Shards are priced each as the measured command, which is on the high side.
