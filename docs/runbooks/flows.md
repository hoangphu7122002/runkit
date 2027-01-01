# Flows

![Flows](../assets/flows.png)

One picture per flow: [batch-infer](../assets/flows/batch-infer.png), [evaluate](../assets/flows/evaluate.png), [sweep](../assets/flows/sweep.png), [submit](../assets/flows/submit.png).

A flow is a list of steps. `rk flow catalog` shows the shared ones.

## Run one, in the folder of a project
```
rk flow run batch-infer --set job=embed --set target_minutes=15
rk flow run evaluate --set jobs='[track-a, track-b:configs/x.yaml]' --set key=ndcg --set at_least=0.5
rk flow ls
rk flow show RUN
rk flow approve RUN      # or reject
rk flow retry RUN        # finished parts are kept
rk flow stop RUN         # its jobs stop too
```
A job is a profile of `gpu.yaml`, or `profile:experiment.yaml`. What you type often goes into `flows/<name>.yml` of the project, then `rk flow run <name>`:
```yaml
use: submit@1            # a version, or nothing for the newest
with: {jobs: [track-a, track-b], pack: pack}
max_usd: 15
```

On the page: Flows, New flow. There a job is one that ran before: its code and settings are used again.

## Auto split
The job of `batch-infer` takes item i when `i % RK_SHARDS == RK_SHARD`, prints its progress, and writes `out/part-<shard>.jsonl`. A trial of 90 seconds measures the speed, then: shards = hours of work / `target_minutes`. With `partial_outputs: [out]` a shard goes on where its machine died. `key` and `expect` let the merge prove that every item is there once.

## Limits of a project
`rk limits reteco --gpus 20 --usd-month 50`. Jobs above it wait; other projects are not held up. Without numbers the limit is gone.

## A new flow
1. Write `flows/<group>/<name>.yml`. Kinds: `job` (split, tolerate, inputs, env, only), `function` (with, place, minutes, memory_gib), `check`, `approve`, `parallel`. `$param` and `$step.key` stand for values. A parameter is a default value, or `{type: job|jobs|text|number, default, help}`; `help` is what the page shows.
2. `rk flow build`, `make check`.
3. Terraform plan and apply.

A new CPU function: `src/rk/apps/light/functions.py`, with `@function("name")`; then deploy.

What a step gives: a job `jobs`, `outputs`, `count`, `failed`; `merge` `file`, `rows`; `metrics` `best`, `best_part`, `all`; `count` `rows`.

## When something hangs
`rk flow show RUN` names what is waited for. The AWS console has the picture: Step Functions, `rkgw-flow-<name>`, execution `<run>-r<round>`. Logs: `/aws/lambda/rkgw-flow`, `/aws/lambda/rkgw-light`, `/ecs/rkgw-light`.
