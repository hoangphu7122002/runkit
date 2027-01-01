# Operate

## Add an account
1. `modal token new --profile <name>` (writes `~/.modal.toml`; every profile with a token is in the pool). Keep the name stable: records use it.
2. In that workspace create the Modal secrets `rk-keys` (S3 access and `RK_BUCKET`) and `hf` (`HF_TOKEN`).
3. `rk images --all` to publish the images.
4. Deployed gateway: `.venv/bin/python scripts/put_config.py`, then start new Lambda containers (below).

## Remove an account
1. Best with no open job. A run still open there counts as lost and starts again on another account; its sandbox may go on until its hours end: stop it in the Modal dashboard.
2. A checkpoint on that account's volume is gone: such a job starts from the beginning.
3. Delete the profile from `~/.modal.toml`, run `put_config.py`, start new containers.

## New Lambda containers
Settings are read once per container. For `rkgw-api` and `rkgw-tick`:
`aws lambda update-function-configuration --function-name <fn> --description "$(date +%s)" --profile my-aws-profile --region ap-southeast-1`

## Build a new image
1. Edit `src/rk/core/image/catalog.py` and give the image a new tag.
2. `rk images <name>`. The first account builds and writes `core/image/locks/<name>-<tag>.txt`; commit it.
3. Deployed gateway: deploy again so it lists the new tag.

## Credit reset
Credit is monthly. An account that ran out rests until the 1st, 00:05 UTC, and returns by itself. `rk capacity` shows what is left. Do not edit the records by hand.

## A stuck job
`rk ps` shows the reason.

| Reason | Do |
|---|---|
| `no account has the money or the GPUs free` | `rk capacity`; wait, or stop it and submit fewer hours or GPUs. A waiting job of higher priority blocks lower ones |
| `downloading models...` | wait; `rk models` |
| `starting` | wait two ticks; a lost launch is retried |
| running, no progress | `rk log -f`, `rk shell`; then `rk stop` and `rk resume` |
| failed | `rk log`; fix, then `rk rerun`, or `rk resume` to keep checkpoints |

With a deployed gateway `rk shell` reads the same state: set `RK_TABLE=rkgw-state` with AWS credentials for the table.

## The tick is down
Signs: a Telegram message `rkgw-tick-errors` or `rkgw-tick-silent`, jobs stay `queued`. Running sandboxes go on and write results to S3; nothing new starts.
1. `aws logs tail /aws/lambda/rkgw-tick --since 30m --profile my-aws-profile --region ap-southeast-1`.
2. To move jobs now: `rk watch` (it calls the API, which takes the same lock).
3. Both Lambdas broken: `aws events disable-rule --name rkgw-tick-every-minute`, then `RK_API= RK_TABLE=rkgw-state rk watch` with AWS credentials for the table. Enable the rule after the fix.

Never leave `RK_API` empty without `RK_TABLE` while a gateway is deployed: the CLI then starts a second state on the same accounts.

## Never above the credit
Modal does not stop at the end of the credit: it charges the card (November 2026: $1.66 on one account). Three guards:
1. **Set by hand, the only hard one:** in each workspace, Usage & Billing (https://modal.com/settings/usage), spend limit $0. Modal then stops work itself. There is no API for it.
2. Before a launch the gateway holds the most a run can cost and leaves $1 of every account untouched (`KEEP_USD`).
3. Every minute it reads the real credit of accounts with running jobs. Under $0.50 (`CUT_USD`) it stops our runs there; they go on from their checkpoint on another account. This is for money spent outside the gateway. It cannot stop work that others started.

## Google sign-in for the web page
1. Google Cloud console → APIs & Services → Credentials → Create OAuth client ID → Web application. Authorized redirect URI: `https://rk.example.com/auth/callback`. Download the JSON.
2. `.venv/bin/python scripts/put_config.py --google <file.json> --google-emails you@example.com`, then start new Lambda containers (above). Delete the JSON.
3. To take somebody off the list: the same command with the new list, then new containers. To end every session at once: change `session_secret` in `/rkgw/config`.

The CLI and agents keep the API key. The page asks for the key only while Google sign-in is not set up. If Google fails: `rk` still works, or take `google_client_id` out of `/rkgw/config` and start new containers.

## Endpoints of models
- A new Modal account: `.venv/bin/python scripts/put_config.py --front` makes its token, then start a new `rkgw-front` container.
- An app gets 503 `no_credit`: `rk serve` says "waits for credit"; it returns by itself with new credit.
- What the container says: Modal dashboard, app `rk-serve-<id>`, or `modal app logs rk-serve-<id>` in that account.

## The address
`https://rk.example.com` is CloudFront in front of the function URL (`terraform/modules/gateway/domain.tf`). It never caches and passes the key on. The CLI uses the function URL itself: it may wait 110 s, CloudFront only 60. The Route 53 zone is shared with other sites: only records under `rk.` are ours.

## Alarms
All go to the Telegram chat of the job messages, through `rkgw-alarm`, which shares no code with the gateway.

| Alarm | Means |
|---|---|
| `rkgw-tick-errors` | 3 failed ticks in 5 minutes. One broken job is enough; the others go on. The log names it |
| `rkgw-tick-silent` | no tick for 10 minutes: nothing starts or ends |
| `rkgw-api-flood` | over 20,000 calls in an hour. Close the address: set `reserved = 0` for `api` in `terraform/modules/gateway/main.tf`, apply. Jobs and ticks go on |
| budget | 80 % of $3 this month |

Try the path: `cloudwatch.set_alarm_state("rkgw-tick-errors", "ALARM", "test")`; it returns to OK by itself.

## Restore the state
The table keeps 35 days, to the second. A restore always makes a NEW table:
1. Stop the ticks: disable the rule `rkgw-tick-every-minute`.
2. `dynamodb.restore_table_to_point_in_time(SourceTableName="rkgw-state", TargetTableName="rkgw-state-2", RestoreDateTime=...)`; wait until it is ACTIVE (minutes).
3. `terraform apply -var table=rkgw-state-2`, then turn on deletion protection and point-in-time recovery for it by hand.
4. Before the rule goes on again: jobs submitted after the restore point are unknown now, and the first tick STOPS their sandboxes. To keep one, wait until it ends; its files are on S3.
5. Enable the rule. `rk ps`, `rk capacity`.
The mark on our sandboxes (`RK_OWNER`) does not follow the table name, so running jobs are recognised.

## Deploy on AWS
See `terraform/README.md`.
