# Deploy

Shared AWS account: everything here is named `rkgw-*`, and a plan must never change or delete anything else.

1. Commit. Build from the commit, not from files being edited: `python scripts/build_lambda.py` (pinned packages: `scripts/lambda.lock`).
2. `python scripts/put_config.py --dry-run`, then without it: accounts, keys and the chat go to SSM `/rkgw/config`. It prints names only.
3. `cd terraform/live/rkgw && terraform init && terraform plan -out=rkgw.plan`. Read it: **0 to destroy**.
4. `terraform apply rkgw.plan`, then `put_config.py` once more the first time (it learns the address).
5. `python scripts/live_gateway.py`: a real job, killed and resumed by the Lambdas alone (about $0.15).

The Terraform state is local (`terraform/live/rkgw/terraform.tfstate`, not in git, no secrets in it). Lost: `terraform import` the 30 or so resources, all found by the name `rkgw-*`.

Cost: about $0.20 a month idle, up to $3 with ten jobs running all the time and the page open all day (estimate of 2026-12-31, prices of Singapore).
