# Daily use

## A repo, once
`rk init`, then edit `gpu.yaml`: `command`, `gpu` (in order of preference), `max_hours`, `outputs`, `checkpoint_dir`, `models`. The command shows progress (tqdm or `progress 30/600`) and loads the newest checkpoint at start. See `examples/demo/`.
Write a checkpoint to a temporary file INSIDE `checkpoint_dir` (`ckpt/last.pt.tmp`), then `os.replace`. With `checkpoint_store: volume` that folder is another disk, and a rename from outside fails (`Invalid cross-device link`). Names ending in `.tmp` or `.part` are not uploaded.
A `make smoke` target runs before every `rk go`.

## Run
```
rk cost exp.yaml --gpu L4,L40S     # which GPU
rk go exp.yaml                     # trial, confirm, run
rk ps
rk log -f <job>
rk pull <job> [path]
```
An experiment file may carry `gpu_job: {profile: ..., ...}` to override the profile.
Without a deployed gateway, keep the terminal open: it schedules. Ctrl-C leaves running jobs alive; `rk watch` continues.

## CPU and memory
`cpu` (2) and `memory_gib` (16) are also the limit: the price stays the one you saw. `killed: usually out of memory` means raise `memory_gib`.

## Several GPUs
`count: N`, and the command starts N processes: [several-gpus.md](several-gpus.md).

## Free GPU hours
`KAGGLE-T4` in the `gpu` list: [kaggle.md](kaggle.md).

## Long inference
`partial_outputs: [out]` is for inference what `checkpoint_dir` is for training. Files in there go to S3 every minute (and at the end, also after a failure or a preemption) and are put back when the job starts again. The command does its part:
- one line per answer appended to a `.jsonl` file, flushed at once; at start read it and skip what is there (`examples/demo/infer.py`);
- or, for embeddings, one file per batch, written as `x.npy.tmp` and renamed.

At most a minute of work is lost. A growing file is sent whole each time: start a new file every 100 MB or so. Not on Kaggle.

## Secrets
`secrets: [giulia]` turns a Modal secret into environment variables of the job. Create it once in every account: `scripts/put_secret.py giulia FILE.env`. Never put a value into `env`: it is stored and shown in clear.

## Shards
`shards: N` starts N jobs with `RK_SHARD` and `RK_SHARDS`; `score:` runs once after all of them, with their outputs. One failed shard: `rk rerun <job>`.

## After
`rk results` lists finished jobs and cost (`~` marks an estimate). `rk resume <job> --hours 4` continues from the last checkpoint.

## Serve a model
```
rk serve Qwen/Qwen3-4B --gpu L4          # chat; --embed for an embedding model
rk key new chatbot                       # a key for one app, shown once
rk serve                                 # state, calls and cost of today
rk serve Qwen/Qwen3-4B --stop
```
```python
client = OpenAI(base_url="https://rk.example.com/v1", api_key="rks-...", max_retries=6)
```
Nothing runs until an app calls. The first call after a sleep waits minutes. More vLLM flags: `--arg=--max-model-len=16384`; tools for Qwen: `--arg=--enable-auto-tool-choice --arg=--tool-call-parser=hermes`.
For thousands of texts use a job (`rk go`), not an endpoint.
