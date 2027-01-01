# Several GPUs

One job = one machine with `count` GPUs (1 to 8; A10: 4). The command starts one process per GPU itself; `$RK_GPUS` is the count:

```yaml
gpu: [L4]
count: 2
cpu: 4            # cpu and memory_gib are for the whole machine: raise them with count
memory_gib: 16
command: torchrun --standalone --nproc-per-node=$RK_GPUS train.py
```
With TRL or the HF Trainer: the same `torchrun` line, or `accelerate launch --num_processes $RK_GPUS`. Plain `python train.py` uses one GPU well at most, and all are billed; the log warns after 3 minutes when a card did nothing.
Working example: `examples/demo/train_ddp.py` (`--fsdp` for the second kind below).

## Which kind
| Kind | What is split | Use it for |
|---|---|---|
| none, `count: 1` | nothing | everything that fits on one GPU and is not urgent: the cheapest per sample |
| shards (`shards: N`) | the prompts, over N independent jobs | batch inference, embedding |
| DDP (data parallel) | the batch; every GPU has the whole model | training that fits on one GPU but must end sooner |
| FSDP (ZeRO-3 is the same idea) | the batch, the weights and the optimizer | full fine-tuning that does not fit on one GPU |
| tensor or pipeline parallel | each layer, or the list of layers | inference of a model too big for one GPU: vLLM `tensor_parallel_size` |
| sequence, expert parallel; MPI, Slurm | tokens, experts; launchers for many machines | not here |

Order to try when training does not fit: gradient checkpointing, smaller batch, a bigger GPU, QLoRA, then FSDP.
Full fine-tuning with AdamW needs about 12 GB per billion parameters plus activations; LoRA about 2 (estimates).

## More GPUs buy time, not money
Compare before a long run; the number after `:` is the count:
```
rk cost exp.yaml --gpu L4:1,L4:2,L4:4,L40S:1
```
Measured 2026-12-31 with the example (47 M parameters, 32 samples per GPU per step, one run each):

| GPUs | Kind | Samples per second | Against one | GPU dollars per million samples | Memory per GPU |
|---|---|---|---|---|---|
| 1 x L4 | DDP | 201 | 1 | 1.02 | 3.3 GB |
| 2 x L4 | DDP | 354 | 1.76 | 1.16 | 3.3 GB |
| 4 x L4 | DDP | 712 | 3.54 | 1.15 | 3.0 GB |
| 2 x L4 | FSDP | 119 in one run, 280 and 319 in another | 0.6 to 1.6 | 1.3 to 3.5 | 2.3 GB |

FSDP moves the weights at every layer, so the link between the cards decides and machines differ; a model that fits gains nothing from it.

When `count` changes, the batch of one step changes too (per GPU x count x accumulation): adjust accumulation or the learning rate.

## Checkpoints
- DDP: only rank 0 writes. FSDP: `torch.distributed.checkpoint` (`dcp.save`), every rank writes its part.
- A folder `checkpoint-N` is uploaded only with its `trainer_state.json`, a `dcp` folder only with its `.metadata`: both are written last.
- `dcp` checkpoints load on another number of GPUs, and DDP and FSDP can read each other's (tested, see the example).
- Over 5 GB: `checkpoint_store: volume`.

## One process dies or hangs
torchrun ends the others when one dies (tested: the job failed within seconds). A process that hangs leaves the others waiting at 100 % use, so the idle guard does not see it: set `stall_minutes: 20` (longer than your longest evaluation) to stop when the progress bar stands still. Without it the log only warns after 15 minutes.

## Not supported
Several machines for one job: Modal offers that for Functions only, not for the Sandboxes used here. Training over several accounts (DiLoCo and similar): slower to converge and no extra credit.
Sources: `findings_distributed.md` of the research notes.
