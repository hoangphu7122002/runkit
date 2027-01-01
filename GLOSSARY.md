# GLOSSARY

Code and docs use these words with these meanings.

- **Job**: what a user asks for (a `JobSpec`) and its history. Ends succeeded, failed or cancelled. Record `jobs/<id>`.
- **Run**: one attempt of a job, id `<job>-<attempt>`. Record `runs/<run id>`. A retry or a resume is a new run.
- **Sandbox**: the Modal container of one run (or of one model download), named after it. On Kaggle: a kernel.
- **Kernel**: a private Kaggle script with its session. One per run.
- **Pool**: the one door to all accounts (`PoolManager`). Callers never see an account.
- **Account**: one Modal workspace with its token and monthly credit, or the one Kaggle account.
- **Quota**: the free GPU hours of a week on Kaggle. Never added to dollars.
- **Terms**: what an account can run, and whether it costs dollars or quota hours.
- **Offer**: a job as one account would run it, or the reason why it cannot.
- **Hold**: money and GPUs reserved on an account for a live run: `max_hours` x price; on Kaggle `max_hours` of quota.
- **Grant**: the links a run without keys gets: one object on S3, dead after 12 hours.
- **Ledger**: the records `accounts/<name>`: holds, recently settled cost, and the rest-until time.
- **Tick**: one step for every open job, then the orphan sweep.
- **State store**: the small JSON records with compare-and-swap; the only truth. DynamoDB, or S3 when nothing is deployed.
- **Bundle**: the repo's code as a tarball on S3, named by its content; secrets and ignored files are left out.
- **Profile**: a named block of `gpu.yaml`: image, GPU list, hours, command.
- **Trial**: the measure run `rk go` makes first, on the first GPU of the list, before it asks to start.
- **Measure**: a short real run that stops once the speed is known; it gives hours and dollars per GPU.
- **Shard**: one of N independent jobs of one command, told apart by `RK_SHARD` of `RK_SHARDS`.
- **Flow**: a file in `flows/`: steps in order. A **flow run** is one use of it with parameters, record `flows/<id>`, after its end `flowsdone/<id>`.
- **Step**: one line of a flow: job, function, check, approve or parallel.
- **Item**: one thing of a step that runs or waits, record `flowitems/<run>.<step>.<item>`; it holds the token.
- **Token**: what Step Functions waits for. Only the tick and the API answer it.
- **Round**: a flow run started again by `rk flow retry`.
- **Place**: where a function step runs: the light Lambda or Fargate.
- **Split**: shards counted from a measured speed.
- **Warm**: download models into an account's cache on a CPU sandbox, before the GPU starts.
- **Pin**: mark a cached model so eviction never removes it.
- **Orphan**: a live sandbox, a hold or a model mark that no live run record points at.
- **Owner**: the tag on a sandbox that says which gateway made it (the table name, else `s3-state`). A gateway sweeps only its own.
