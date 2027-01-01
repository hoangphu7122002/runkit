# ADR-0002: One run is one Modal Sandbox

## Status
Accepted (2026-12-31).

## Context
Each job sets its own image, command, GPU list and timeout. A deployed Modal Function cannot change its image per call. A Sandbox can, and reports why it ended.

## Decision
Each run is one Sandbox named after the run id and tagged with the owner. The worker script travels in the launch call.
Modal refuses a second Sandbox with the same name, so a launch with no answer is resolved by looking the name up.

## Consequences
- No app to deploy: the worker is always the version that launches it.
- The termination reason drives the retry rule.
- A run ends after 24 h at most.
- Sandbox CPU and RAM cost more than Function CPU and RAM.
