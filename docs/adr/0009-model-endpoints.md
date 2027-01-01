# 0009: Models that answer requests

Date: 2027-01-01. Research: owner's notes `research_rk_serve` (Modal, Bedrock, SageMaker, front doors).

## Decision
- **A web function on Modal per model, not a sandbox.** It starts on a request, keeps one address, and its CPU and RAM cost a third. One container at most; asleep it costs nothing.
- **A front of our own** (`apps/front`, Lambda `rkgw-front`, path `/v1/*`). It checks the app's key, counts, forwards, and hides the account. It holds no Modal account token, only tokens that open endpoints.
- **Waiting for a sleeping model.** Modal holds a request 150 s, then answers 303 with a second address for the same answer; the front follows. `stream: true`: 200 at once and a comment every 10 s. Otherwise 503 with `Retry-After: 60` after 50 s, which OpenAI clients obey.
- **Three limits on money.** Dollars a day per model (from the requests, because the bill comes later), requests a day per key, and the guard that moves an endpoint off an account under $1.
- **vLLM starts without compiling** (`--enforce-eager`): compiling was half of a start.

## Measured, OpenAI Python client, from asleep to the answer
| Model | GPU | Compiling | Not compiling |
|---|---|---|---|
| Qwen3-4B, stream | L4 | 207 s | 150 s |
| bge-m3, default retries (they alone wait 60 s) | T4 | 157 s | 113 s |

One run each. Awake: a tool call 2.8 s, three short embeddings 1.6 s, both with the start of the client. The 150 s is also the moment of Modal's redirect: whether the answer was ready earlier is not checked.

## Taken from others
One key per app as a cost line (Bedrock). A table of models that answers `/v1/models` without waking anything (Bedrock). A clear "not ready" that clients retry (SageMaker fails the request instead). Replacing an endpoint under the same name.

## Not taken
- SageMaker itself: the smallest GPU in Singapore is about $1 an hour with 25 idle minutes per wake. Bedrock's import of own models: not in Singapore.
- Two models on one GPU: vLLM serves one per process. GPU snapshots (14 to 26 s starts): still alpha at Modal.

## Later
Bulk work goes through jobs, not here. A paid model on Bedrock as an always-awake second backend. LoRA adapters as names of their own.
