# Structure

Rules, not a file list. Terms: `GLOSSARY.md`. Decisions: `docs/adr/`.

## Layers

`apps -> {services, adapters} -> core`. Imports point inward.

| Layer | Holds | May import |
|---|---|---|
| `core/<module>/` | `model/` types, `rules/` pure functions, `ports/` Protocols | `core` only; no boto3, modal, yaml, urllib |
| `services/<module>/` | `api/` Manager Protocol, `impl/Default*Manager` | `core`, other modules' `api`; no boto3, modal |
| `adapters/<technology>/` | implementations of ports | `core`; never another technology |
| `apps/<app>/` | entry points and controllers | anything inward; adapters only from `wiring` and `cli` |

- IO of a service goes through a port given to its constructor, the clock included.
- `apps/wiring` is the only builder of Managers and picks the adapters.
- `apps/api/controllers` parses, calls a Manager, shapes the answer. CLI, page and Lambda share it.
- `apps/api` uses `apps/tick` for the tick lock and the settings.
- `adapters/kaggle/kernel_main.py` is the source of every kernel: one file, stdlib, no `rk` import. It runs the worker on links.
- `adapters/aws/state_machine.py` turns a flow into the JSON of Step Functions; `adapters/memory/fake_flow_runner.py` walks the same JSON in tests.
- `apps/local` is `rk local`; `apps/wiring/local.py` gives it `adapters/local` (SQLite, a folder, processes) and the flow walker of `adapters/memory`.
- `apps/light` runs in a Lambda or a container with access to S3 only.
- `apps/worker/main.py` runs inside a sandbox as `python -c`: one file, stdlib and boto3, no `rk` import.
- `rk/{cli,runner,manifest,gpu,store,notify}.py` are `rk run`, outside the layers. Only `core` is closed to them; `notify` also serves the Telegram adapter and the tick.

`make imports` checks the import rules (`importlinter.toml`); `tests/test_architecture.py` checks that they cover every package and catch a break.

## Where new code goes

| You add | It goes in |
|---|---|
| a rule with no IO | `core/<module>/rules/` |
| a new seam | `core/<module>/ports/`, one port per file, plus a fake in `adapters/memory/` |
| IO | `adapters/<technology>/`, wired in `apps/wiring/build.py` |
| a use case | `services/<module>/` |
| an API call | `apps/api/controllers/` and `docs/reference/api.md` |
| a CLI command | `apps/cli/commands.py` |
| an image | `core/image/catalog.py`, new tag |
| a flow | `flows/<group>/<name>.yml`, then `rk flow build` |
| a small CPU step of flows | `apps/light/functions.py` |
