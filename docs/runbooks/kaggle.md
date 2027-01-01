# Kaggle

Free GPU hours for small jobs. Why it works this way: `docs/adr/0008`.

## Send a job
```yaml
train:
  gpu: [KAGGLE-T4, L4]     # Kaggle first, else Modal. [KAGGLE-T4] alone: waits for Kaggle, never costs money
  count: 1                 # or 2, both T4
  max_hours: 3             # at most 11
```
`rk go`, `rk log`, `rk stop`, `rk resume`, `rk pull` work as always. `rk capacity` shows the hours left. For a first try use `rk go --no-trial`: a trial waits in Kaggle's queue too.

## What fits
| Works | Does not, and is refused |
|---|---|
| `train-torch`, `train-trl`, `infer-embed` (torch is Kaggle's) | `infer-vllm*` |
| `checkpoint_store: s3`, up to 5 GB | `checkpoint_store: volume` |
| public models downloaded by the command | `models`, `hf_repo` |
| 16 GB per T4, fp16 | `bf16`, `flash_attention_2` in the command |
| 4 CPU cores, 29 GiB RAM | more, or over 11 h |

Run ids over 43 characters do not fit into a kernel name. `rk shell` does not work there.

## Set up
1. One Kaggle account, phone verified, with an API token (Settings, API, `KGAT_...`).
2. Laptop without a deployed gateway: `KAGGLE_USERNAME` and `KAGGLE_API_TOKEN` in the environment.
3. Deployed: `.venv/bin/python scripts/put_config.py --kaggle-env FILE --kaggle-user NAME`, deploy, new Lambda containers (`operate.md`).
4. Check: `.venv/bin/python scripts/live_kaggle.py --kaggle-env FILE` (own state, some minutes of quota).

## Rules of Kaggle
- One active account per person, else a ban: https://www.kaggle.com/terms.
- Machine learning work only: no services, no endpoints, no crypto, no "compute farming": https://www.kaggle.com/aup.
- Quota resets on Saturday 00:00 UTC.

## When something is off
| You see | Do |
|---|---|
| `starting` for a long time | Kaggle's queue; after 6 h the job moves on. `RK_KAGGLE_WAIT_HOURS` in the environment of the scheduler changes that |
| `no GPU hours of the weekly quota left...` | wait for Saturday, or add a Modal GPU to the list (`rk rerun` with a change) |
| `Kaggle: Maximum batch GPU session count...` | a session you started by hand counts too |
| `Kaggle: ...` anything else | Kaggle's own words: often the phone check, or too many new notebooks |
| `start_failed` | the kernel's log on kaggle.com shows one line with the reason |
| `platform_error` | Kaggle ended the session; the job starts again from its checkpoint |
| `no lasting AWS key to sign links with` | run `put_config.py --kaggle-env` where the AWS key of the bucket user is set |

Finished kernels stay on kaggle.com as `rk....-<run>`, private, with a dead link in them. Delete them there at will.
