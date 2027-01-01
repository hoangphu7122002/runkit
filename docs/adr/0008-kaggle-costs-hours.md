# ADR-0008: Kaggle is an account that costs hours

## Status
Accepted (2026-12-31).

## Context
Kaggle gives two T4 for free: 30 h a week, 12 h per session, 2 GPU sessions at once. It is not Modal: images are its own, there is no volume, no secret store, a push of the same name starts a second session, and a kernel can wait for hours in a queue. Its kernel source is stored at Kaggle.

## Decision
**Opt-in by GPU name.** A job goes to Kaggle only when `KAGGLE-T4` is in its `gpu` list. No new field: the list already is the order of preference, and `count` (1 or 2) keeps its meaning. First in the list: Kaggle first. Anywhere else: after Modal.

**Terms per account.** `SandboxProvider.terms` says what an account runs and whether it costs dollars or hours; the pure rule `offer(terms, spec)` gives the job as that account would run it, or the reason why not. `AccountView.hours_left` marks a quota account; dollars and hours are never added or compared. A run there costs $0. `capacity` and `quote` report hours in fields of their own.
A job that only Kaggle could take, and cannot, is refused at submit. A job with another choice skips Kaggle; `quote` says why.

**Two providers, one door.** `CompositeSandboxProvider` sends each call to the provider that has the account. Without Kaggle settings it is not even built.

**One run, one private kernel**, named `rk<owner>-<run id>`; `find` looks for a pushed version of that name.
- Before a push we look; a version number above 1 after it means two sessions, and the kernel is deleted.
- Kaggle's API has no usable cancel (it wants a session id that no call returns), so a stop deletes the kernel. The session lives on for some seconds; therefore a grant carries `latest.json` as it was, with links to match.
- After 6 h in the queue (`RK_KAGGLE_WAIT_HOURS`) the kernel is deleted, Kaggle rests for an hour and the job takes its next choice. This does not count as a try.

**Links instead of keys.** The kernel source is `kernel_main.py` plus one presigned GET link. The object behind it holds the worker, the settings of the run, GET links for its inputs and checkpoints, and a POST form that writes only under `pool/jobs/<job>/`. All links die 12 h after the launch, the session limit; hence at most 11 h per job, and queue time + hours <= 12. The job's output goes to S3 only, not into Kaggle's log.
STS was the other way: it needs a new IAM right, and a Lambda role can only hand out one hour. A link dies with the credentials that signed it, so the Lambdas need the lasting key of the bucket user (`signer_*` in SSM).
Left out for want of a safe way: `hf_repo`, private Hugging Face models, W&B keys other than through `env` (which travels behind the link, not in the source).

**Kaggle's image.** Torch, CUDA and numpy stay Kaggle's; the other top-level packages of the requested image are installed at start at the versions of its lock. vLLM images are refused.

**One account.** The terms forbid more than one active account per person, so wiring takes exactly one.

## Consequences
- Torch differs from Modal's: compare results of one place only.
- A run cannot delete old checkpoints; the gateway does it when the run has ended.
- Dollar jobs never ask Kaggle anything, so its outages do not touch them. The tick's sweep does ask.
- `bf16` is only caught in the command line. In code the T4 emulates it, slowly.
- Whoever can read the private kernel within 12 h can write into that one job's folder, and read its inputs and `env`. The link also shows the id of the AWS key, which is not a secret.
