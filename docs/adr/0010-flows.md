# 0010: Flows, many steps in order

Date: 2027-01-01. Research: owner's notes `research_step_functions`.

## Decision
- **A file per flow in `flows/`, compiled to one Step Functions machine.** `rk flow build` writes the JSON, Terraform creates a machine for every file, every change is a new version, and a run stays on the version it began with. Flows are shared; a project only gives parameters.
- **Step Functions keeps the order and waits. Everything else is ours.** Each state calls one Lambda. The data of a run is in our records, only the run id travels: no 256 KB limit, and the page needs no AWS call to show a run.
- **The tick answers the tokens.** A job, a function or an approval is an item with a token. When it ends the tick answers, and again until the answer is taken. The machines at Modal never see a token.
- **Failed items are answered as done; the next state counts them** against `tolerate`. So nothing that failed looks fine, and one bad item does not end a step.
- **Retry is ours, not Redrive.** A new execution with the same run: finished items answer at once, jobs go on from their checkpoint, a split is never made again.
- **A flow that ends stops its jobs**, also when somebody stops the execution in the AWS console: the tick asks for the state of every open flow.
- **No answer to an approval is a no.** Telegram gets a link, never a button: the page needs the sign-in.

## Places of a function step
`auto`: the Lambda `rkgw-light` up to 20 minutes and 2 GB, else Fargate Spot. Both run `apps/light` and can only reach `pool/` in S3. Fargate has a dollar a month. Work that needs Modal is a job.

## Options (Terraform)
| Switch | Now | Why |
|---|---|---|
| `enable_ecs` | on | costs nothing without a task |
| `enable_sqs` | off | a queue for other programs that send thousands of jobs. The tick does not need one: it reads all state again, and an event that meets a busy tick leaves a mark. An empty queue polled by a Lambda takes about two thirds of the account's free requests |
| AWS Batch | not built | it only starts AWS machines, and repeats our queue and retries |

## Not taken
One machine that interprets every flow (the same picture for all, versions by hand), Lambda durable functions (no picture of the flow), arbitrary graphs (split and join were enough for every case we have).

## Later
Distributed Map above 40 items at once; a flow inside a flow; schedules.
