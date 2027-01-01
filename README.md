# runkit (`rk`)

A personal GPU job gateway. One command or one page sends training, batch inference and evaluation jobs to serverless GPUs, keeps an eye on the money, and continues a job from its checkpoint when a machine is lost. It also serves open models behind an OpenAI-compatible address.

![Jobs](docs/assets/screenshots/jobs.png)

## What it does

- **Jobs.** `rk go` packs the repo, tries the job for a moment, shows the highest price, and runs it. A lost machine is replaced and the job goes on from its last checkpoint.
- **Money first.** The highest cost is held before a machine opens. A job that the budget cannot pay is refused at submit.
- **Flows.** Many steps in one short YAML file, run by AWS Step Functions: parallel jobs, automatic split by measured speed, checks, and a step that waits for your approval.
- **Model endpoints.** Chat and embedding models with vLLM, one key per app, daily limits. A model starts when an app calls it and sleeps when idle.
- **Stateless.** State lives in DynamoDB and S3 only. Any function or GPU machine can die at any point.

## Try it on your machine

No AWS, no Modal, no account. Needs [uv](https://docs.astral.sh/uv/), on macOS or Linux (Windows: WSL).

```
uvx --from git+https://github.com/hoangphu7122002/runkit rk local --demo
```

Open http://127.0.0.1:8765. The demo sends one job and two flows; the flow `submit` waits for your approval on the page. To see a job resume, kill its process while it runs: the next try goes on from its checkpoint.

![The page of rk local](docs/assets/screenshots/local.png)

![rk local](docs/assets/localhost.png)

Your own repo: `rk local` prints three variables for a second terminal, then `rk init`, `rk go`, `rk flow run ...` work as with the cloud. Jobs run as you, without isolation, so send only code you trust. More in [`docs/runbooks/local.md`](docs/runbooks/local.md).

## Architecture in the cloud

AWS decides and remembers, Modal and Kaggle only compute.

![System design](docs/assets/system-design.png)

## Flows

A flow file is compiled to one Step Functions machine, with versions. While a job runs or an approval is open, the machine waits at no cost.

![Flow architecture](docs/assets/flows.png)

### The four flows

**[`batch-infer`](flows/inference/batch-infer.yml)**: embedding or labelling much data. A trial on Modal measures the speed, the work is split, a lost shard resumes alone.

![batch-infer](docs/assets/flows/batch-infer.png)

**[`evaluate`](flows/eval/evaluate.yml)**: score runs side by side, pass only when the best number is high enough.

![evaluate](docs/assets/flows/evaluate.png)

**[`sweep`](flows/eval/sweep.yml)**: many settings on a little data, then only the best one on everything.

![sweep](docs/assets/flows/sweep.png)

**[`submit`](flows/submit/submit.yml)**: tracks of a competition side by side, one checked file, then a person decides.

![submit](docs/assets/flows/submit.png)

`evaluate` as a file:

```yaml
name: evaluate
max_usd: 20
steps:
  - name: run
    job: $jobs                      # one or more jobs, side by side
  - function: metrics               # a small CPU step, on Lambda or Fargate
    with: {parts: $run.outputs, file: $file, key: $key}
  - name: good-enough
    check: $metrics.best >= $at_least
```

The page draws the steps before the start, and shows their state while they run:

![A running flow](docs/assets/screenshots/flow-run.png)

![A new flow](docs/assets/screenshots/new-flow.png)

## Model endpoints

![Endpoints](docs/assets/screenshots/endpoints.png)

Screenshots show the development page over made-up data (`make dev-web`: no cloud account, no cost).

## Tried for real

- A GPU job was killed on the deployed gateway and continued from its checkpoint without help.
- 1,200 items were split into 5 jobs, one machine was killed: it went on from item 70 of 240, and all 1,200 rows were merged once each.
- Data parallel training on 1, 2 and 4 L4: 201, 354 and 712 samples a second.
- Not tried live: Fargate Spot interruptions, the SQS intake, GPU jobs inside a flow, the `sweep` flow.

It was built for one operator. Roles for several users do not exist yet.

## Quick start in the cloud

Needs a set-up pool (`docs/runbooks/operate.md`). In the repo you want to run:

```
uv tool install 'rk[gateway] @ git+https://github.com/hoangphu7122002/runkit'   # once
export RK_BUCKET=<bucket>             # or in ~/.config/rk/gateway.env
rk init                                       # writes gpu.yaml: set the command
rk go exp.yaml                                # trial, price, confirm, run (no file: first profile)
rk cost exp.yaml                              # compare GPUs: hours, dollars, fits?
rk ps                                         # open jobs and money left
rk log -f <job>                               # follow the log
rk pull <job>                                 # outputs into rk-out/<job>/
make -C ~/runkit dev-web                # the web page over fakes
```

## Commands

| Command | Does |
|---|---|
| `rk local [--demo]` | the whole gateway on this machine |
| `rk init` | write `gpu.yaml` in this repo |
| `rk go [exp.yaml ...]` | `make smoke` if present, trial, confirm, run; `--profile`, `--gpu`, `--hours`, `--priority`, `--no-trial`, `-y`, `--wait` |
| `rk cost [exp.yaml]` | measure on several GPUs |
| `rk ps [-a]` | jobs and money left |
| `rk results` | finished jobs and their cost |
| `rk log [-f] <job>` | log of a job |
| `rk stop <job>...` | stop |
| `rk resume <job> [--hours H]` | run on from the last checkpoint |
| `rk rerun <job>` | same code and settings, new job |
| `rk flow [ls, run, show, approve, retry, stop]` | many steps in order, see `docs/runbooks/flows.md` |
| `rk limits <project> --gpus N --usd-month D` | limits of a project |
| `rk pull <job> [path]` | download outputs; asks from 20 MB |
| `rk shell <job>` | shell in a running job (laptop with Modal tokens) |
| `rk models [--pin M] [--unpin M]` | cached models |
| `rk capacity` | money and GPUs left |
| `rk watch [--once]` | tick from this terminal |
| `rk images` | list the images; `rk images <name ...>` or `--all` builds and publishes to every account |
| `rk run --name N -- <cmd>` | capture a local run |

## Limits

- A job lives in one account: its cost must fit the monthly budget of that account, 1 to 8 GPUs, 10 GPUs per account at once.
- At most 24 h per run. Longer work needs checkpoints and `rk resume`.
- A non-zero exit or a time-out is not retried. Preemption and platform errors are, up to `max_attempts` (3).
- Checkpoints on S3: up to 5 GiB each. Bigger: `checkpoint_store: volume`, which resumes on the same account only.
- Code bundle: 100 MB, git-tracked and new files, never `.env`, keys or `secrets/`.
- A GPU idle for 15 minutes stops the run (`idle_minutes: 0` turns it off).
- Prices are a table in `core/job/model/job_spec.py`; CPU and RAM used above the request are billed on top.

## `rk run`

Capture every run: `rk run --name <name> [--repo <repo>] -- <any command>`.

Writes `~/rk-runs/<id>/` (override with `RK_RUNS_DIR`): `manifest.json` (git commit, branch, dirty flag, command, host, allow-listed env), `git.diff` (uncommitted changes), `requirements.freeze.txt`, `run.log` (stdout+stderr), `gpu.csv` (nvidia-smi every 10 s) and `gpu_peak_mem_mb` in the manifest. Then uploads the folder to `s3://$RK_BUCKET/<repo>/runs/<id>/`, pings healthchecks.io (`HC_PING_URL`: `/start`, `/<exit code>`) and sends a Telegram message (exit 137 = likely OOM). The exit code of your command is returned unchanged.

Healthchecks (optional, generic): put `HC_API_KEY=<read-write project API key>` in `healthchecks.env`; `rk run` then creates (or reuses, by name `<repo>/<name>`) a check by itself, sets its grace to `--max-hours` (default 6) and pings `/start` + the exit code. No check needs to be created by hand. The free plan has 20 checks, so keep `--name` stable per kind of job (the timestamp is already in the run id) or pass `--check`.

Secrets are read from `~/.config/rk/{telegram,aws_s3}.env` or `~/secrets/` (KEY=VALUE, never committed). Missing credentials just skip upload/alerts.

Install: `uv tool install ~/runkit` (Mac, box). In a Modal image add `pip_install("boto3")` and the package, and pass the secrets with a `modal.Secret`.

Tests of the whole repo: `make setup`, then `make check`.

## License

MIT, see [`LICENSE`](LICENSE). Not covered by it: the IBM Plex fonts inside the page (SIL Open Font License 1.1), and the product icons in the pictures, which belong to their owners.
