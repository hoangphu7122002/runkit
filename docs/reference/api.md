# Gateway API

JSON in and out. On AWS: Lambda Function URL, header `Authorization: Bearer <key>` on every path except `GET /` (the page) and `GET /health`.
The web page may use a Google session instead: a cookie from `/auth/login`, plus the header `X-Rk: 1` (`src/rk/apps/api/google_sign_in.py`). `GET /auth/me` says `{google, email}`; `POST /auth/logout` ends it.
Errors: `{"error": "..."}` with 400 (bad input), 401, 404. No answer ever names an account.

| Call | Body or query | Answer |
|---|---|---|
| GET /capacity | | `{credit_usd, held_usd, settling_usd, reserve_usd, holds: [{job, usd}], usd, largest_job_usd, gpus, quota?: {gpu, hours_left, largest_job_hours, runs_free}}`; `credit_usd` is what is left; minus `held_usd` (running), `settling_usd` (finished, not billed yet) and `reserve_usd` it gives `usd`, free for new jobs. POST /jobs and /resume answer 400 when one attempt can cost more than any account has left; money that is only held makes a job wait. `quota` (free hours of the week) only when Kaggle is set up, never part of `usd` |
| GET /catalog | | `{gpus: [{name, usd_per_hour}], images: ["train-torch:v1"]}` |
| GET /jobs | `?project=&open=1&archived=1&limit=100` | `{jobs: [Job], held_usd}` newest first; `held_usd`: money reserved by the running jobs of all projects; jobs that ended over 14 days ago only with `archived=1` |
| POST /jobs | `{spec: Spec, id?}` | Job; the same id twice is the same job |
| GET /jobs/<id> | | Job plus `spec`, `gpu_util` (% now, only while it runs) and `gpu_peak_mb` |
| POST /jobs/<id>/stop | | Job |
| POST /jobs/<id>/resume | `{hours?}` | Job: a finished job runs on from its last checkpoint |
| POST /jobs/<id>/rerun | `{change?: {field: value}, id?}` | a new Job with the same code |
| GET /jobs/<id>/log | `?bytes=20000&attempt=` | `{attempt, text, done}` |
| GET /jobs/<id>/outputs | | `{files: [{path, bytes}]}` |
| POST /quote | `{spec}` | `{max_usd, max_total_usd, usd_per_hour, fits_now, quota_hours?, refused?, twin: {id, state, at}/null}`; `twin`: a job that does the same work and was not a failure; `quota_hours`: hours it would take from the weekly quota; `refused`: why a GPU of the list cannot take it |
| POST /cost/measure | `{spec, gpus: ["L4:2","L40S"], seconds?: 120}` (`:2` = two of them; else `spec.count`) | `{measured: {"L4": job id}}`: short real runs |
| POST /cost/compare | `{spec, measured}` | `{options: [{gpu, state, hours, usd, hold_hours, hold_usd, quota_hours?, fits_now, gpu_util, gpu_peak_mb, why?}], cheapest, pending, capacity}` |
| GET /cost/month | `?month=2026-12` (default: this month, UTC) | `{month, start, end, as_of, current, used_usd, credit_usd, free_usd, accounts: [{n, used, credit}], days: [[day, usd]], parts: [{name, usd}], apps: [{name, usd}], projects: [{project, usd, jobs, estimated}], prices: [{gpu, usd_per_hour}], base_usd_per_hour}`: what Modal metered, up to 5 minutes old. `accounts` have numbers, not names; `used: null` = no answer. `free_usd`: storage and network inside the free allowance, not in `used_usd`. `projects`: our jobs by the month they were sent; `estimated`: how many are not metered yet |
| GET /cost/month | `?project=clas&month=` | one project, from the cost of its runs: `{month, project, used_usd, running, days, parts, jobs: [{id, name, state, usd, billed}], prices, ...}`. Running jobs count when a run ends |
| GET /models | `?project=` | `{models: [{model, gb, copies, in_use, last_used, pinned, projects}]}`; `projects`: whose jobs listed the model |
| GET /models/find | `?q=qwen3` (3 letters or more) | `{models: [name]}` from Hugging Face, most downloaded first |
| GET /models/look | `?model=Qwen/Qwen3-4B` | `{model, exists: true/false/null, gb, ready}`; null: Hugging Face did not answer; ready: in our cache |
| POST /models/pin | `{model, on: true}` | `{copies}` |
| GET /endpoints | | `{endpoints: [{id, model, kind, gpu, idle_minutes, max_usd_day, args, state: on/waiting, downloaded, awake, waking, usd_per_hour, today: {requests, errors, wakes, tokens_in, tokens_out, usd}, speed: {first_s, whole_s, tokens_s: {p50, p95, n}, start_s}}]}`; `usd` is our estimate. `speed`: last 100 answers of today while awake (`first_s` streams, `whole_s` the others); `start_s`: the last wait for a sleeping model |
| POST /endpoints | `{spec: {model, kind: chat/embed, gpu, idle_minutes, max_usd_day, args}}` | the endpoint; the same model again changes it |
| POST /endpoints/<id>/stop | | `{}` |
| GET /keys | | `{keys: [{id, app, created, requests_day, requests_today}]}` |
| POST /keys | `{app, requests_day?}` | `{id, app, key, requests_day}`: the key is shown only here |
| POST /keys/<id>/drop | | `{}` |
| GET /limits | | `{limits: {project: {gpus, usd_month}}}` |
| POST /limits | `{project, gpus?, usd_month?}` | all limits; null = none |
| GET /flows | `?project=` | `{catalog: [{name, about, params, max_usd, steps, chart}], flows: [Flow]}` |
| POST /flows | `{flow, params, id?, project?, version?, max_usd?}` | Flow. A job in `params` is a whole spec, or the id of a job whose code and settings are used. The same id again is the same run |
| GET /flows/<id> | | Flow with `params`, `results` and `chart` (the steps as in the flow file, branches nested; null for runs before 1 January 13:00) and `steps: [{name, kind, state, started, ended, done, failed, total, usd, hours, items}]` |
| POST /flows/<id>/stop, /retry | | Flow |
| POST /flows/<id>/approve | `{yes: true/false}` | Flow |
| POST /tick | | `{job id: state}` |

Job: `{id, name, project, state, reason, attempt, created, ended, usd, billed, max_usd, max_total_usd, image, gpu, count, hours, command, priority, depends_on, history: [{run, reason, exit, usd, at}], progress?: {done, total, rate, eta_s}, started?}`.
`ended` is null until the job is finished. `started`: when the current run began, for running jobs and in GET /jobs/<id>; null before its first sign of life.
Flow: `{id, flow, project, version, state: running/succeeded/failed/stopped, reason, round, created, ended, usd, max_usd, needs_you?}`.
Times are Unix seconds. States: queued, running (reason `starting` or `downloading models...` before the command runs), succeeded, failed, cancelled. `billed: true`: usd is what Modal metered, else our estimate.
`max_usd`: one attempt at its full time limit. `max_total_usd`: cost so far plus every attempt still allowed; the most it can cost.
Values in `env` are stored and shown in clear: no secrets there.
Spec: the fields of `src/rk/core/job/model/job_spec.py`. GPU `KAGGLE-T4` in the list allows Kaggle; a job that no account can ever run is a 400 with the reason.

## Calling a model
`https://rk.example.com/v1`, OpenAI-compatible, with a key of `rk key new APP` (not the gateway key): `/v1/models`, `/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/embeddings`. A sleeping model: docs/adr/0009.
Errors have the OpenAI form. Codes: `invalid_api_key` 401, `model_not_found` 404, `wrong_endpoint` 400, `daily_limit` 429, `model_starting` 503 (try again), `no_credit` 503, `upstream` 502.
