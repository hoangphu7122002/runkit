# The gateway on one machine

![rk local](../assets/localhost.png)

```
rk local [--demo] [--port 8765] [--at-once 2]
```
From a clone: `make setup`, then `make local`.

## Your own repo
`rk local` prints `RK_API`, `RK_KEY` and `RK_LOCAL`. Set them in a second terminal, in a git repo:
```
rk init                 # writes gpu.yaml: set the command
rk go --no-trial        # no file: the first profile
rk ps ; rk log -f JOB ; rk pull JOB
rk flow run evaluate --set jobs='[a,b]' --set key=score
```
`gpu`, `cpu` and `memory_gib` are only noted: a job uses what the machine has. `image` is ignored: the command finds your own `python` and packages.

## Good to know
- Everything is in `~/.rk-local` (another place: `RK_LOCAL`). Stop `rk local` and delete the folder to start again.
- Jobs run as you, without isolation. The server listens on 127.0.0.1 only and wants the key in `~/.rk-local/key`; the page gets it by itself.
- Stop `rk local`: jobs go on, and it finds them again. An open flow counts as stopped; Retry keeps its finished parts.
- Money is a practice budget of $30 with list prices, so that limits and refusals can be tried. Nothing is billed.
- Model names in `models` are looked up on Hugging Face and downloaded into your own cache at first use.
- Not here: model endpoints, containers, Kaggle, Telegram.
