# ADR-0006: Stateless processes and the write order

## Status
Accepted (2026-12-31).

## Context
A Lambda, a terminal or a sandbox can die between any two calls. Money and GPUs must not be booked twice or lost.

## Decision
No process keeps truth. Records change by compare-and-swap. A launch writes in this order:
1. `runs/<id>`: account, launching.
2. `accounts/<name>`: the hold.
3. Models ready, then create the Sandbox named `<id>`.
4. `runs/<id>`: running, sandbox id.
The next tick finds a half-done launch by name, adopts it, or declares it never started after 90 s. The sweep frees holds and stops sandboxes that no record points at.
An account that does not answer is no proof that its runs died.

## Consequences
- Any process can be replaced at any moment.
- A new step in a launch needs a test that dies after it.
- Two gateways with separate state on the same accounts do not see each other's holds.
