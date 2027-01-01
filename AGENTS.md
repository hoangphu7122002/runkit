# AGENTS.md: runkit

`rk run` captures a run on this machine. `rk go` and friends run jobs on a pool of Modal accounts, and on Kaggle's free hours when a job allows it. Terms: `GLOSSARY.md`. Layer rules: `docs/structure.md`. Decisions: `docs/adr/`.

## Layout

| Path | Holds |
|---|---|
| `src/rk/core/` | models, rules, ports; no IO |
| `src/rk/services/` | use cases (Managers): job, pool, cache, cost |
| `src/rk/adapters/` | one folder per technology: modal, kaggle, aws, huggingface, telegram, memory (fakes); composite joins providers |
| `src/rk/apps/` | cli, api (controller, Lambda, web page), tick, worker, wiring |
| `src/rk/*.py` | `rk run` capture and the `rk` entry point |
| `scripts/` | build the Lambda zip, write settings to SSM, web page over fakes |
| `terraform/` | AWS stack `rkgw-*` |
| `flows/` | flow files; `rk flow build` compiles them for Terraform |
| `examples/demo/` | a repo with a `gpu.yaml` |

## Work and test

```
make setup    # once
make check    # ruff, import contracts, tests
make dev-web  # web page over fakes
```

Tests use fakes: no credentials, no money. A change of behaviour comes with a test. A new package goes into `importlinter.toml`.

## Rules

- State goes through `StateStore` compare-and-swap. No module keeps truth in memory or on local disk.
- Every write order stays safe to die after (`docs/adr/0006`).
- The API contract is `docs/reference/api.md`: change both together.
- The worker (`apps/worker/main.py`) is one file: stdlib and boto3, no import of `rk`.
- A changed image gets a new tag.

## Never

- Never print, log, commit or bundle a secret. Do not open `.env` files or `~/.modal.toml` to read values.
- Never name an account outside the pool: not in job records, API answers, the page or CLI output.
- Never run a second gateway on the same state, or a second state on the same accounts.
- Never remove an account while a job is open.
- Never put a key or a job's settings into a kernel's source: only the grant link. Never wire a second Kaggle account (`docs/adr/0008`).
- Never spend Modal or AWS money without the owner's word.
