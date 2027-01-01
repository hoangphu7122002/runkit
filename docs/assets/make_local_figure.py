"""Draws docs/assets/localhost.{svg,png}. Run: python3 docs/assets/make_local_figure.py"""
from pathlib import Path

from awsfig import GREEN, GREY, INK, TEAL, Fig

HERE = Path(__file__).parent
PY, BOX, DISK = "programming/language/python", "generic/compute/rack", "generic/storage/storage"
RED = "#b3261e"
c = Fig(1800, 900, HERE / "icons")
c.title("rk local: the same gateway on your machine", "No AWS, no Modal, no account. The rules, the page and the worker are the same code; only the edges are replaced.")
c.group(20, 120, 200, 640, "You", stroke=GREY, dash="6,4")
c.group(240, 120, 1760, 640, "Your machine, http://127.0.0.1:8765, open to nobody else", stroke=INK)
c.group(280, 190, 830, 600, "one process: rk local", stroke=GREEN, dash="6,4")
c.group(1290, 190, 1720, 600, "your own processes, 2 at once", stroke=GREEN, dash="6,4")
c.node(110, 280, "onprem/client/user", "Browser", ["the page"], size=50)
c.node(110, 490, "onprem/client/client", "rk", ["second terminal"], size=50)
c.node(400, 385, PY, "Page + API", ["jobs, flows, cost"])
c.node(690, 290, PY, "Scheduler", ["every 2 seconds"])
c.node(690, 490, PY, "Flow walker", ["same flow files,", "waits for your approval"])
c.node(1050, 270, DISK, "state.db", ["SQLite: queue, runs,", "flow state"])
c.node(1050, 490, DISK, "s3/", ["a folder: code, logs,", "checkpoints, results"])
for y, t, s, col in ((260, "Job A", "worker + your command", INK), (385, "Job B", "killed", RED), (510, "Job B again", "goes on from its checkpoint", INK)):
    c.icon(1400, y, BOX, 46)
    c.text(1434, y - 2, t, 16, "bold", color=col)
    c.text(1434, y + 17, s, 14, color=col if col == RED else "#37474f")
c.arrow([(142, 280), (220, 280), (220, 385), (366, 385)])
c.arrow([(142, 490), (220, 490), (220, 385)], head=False)
c.arrow([(434, 385), (560, 385), (560, 290), (656, 290)])
c.arrow([(560, 385), (560, 490), (656, 490)])
c.arrow([(724, 270), (1016, 270)], both=True)
c.arrow([(724, 310), (880, 310), (880, 385), (1250, 385)], head=False)
c.plate(1100, 403, "start, watch, stop", 14.5)
c.arrow([(1250, 385), (1372, 385)])
c.arrow([(1250, 385), (1250, 260), (1372, 260)])
c.arrow([(1400, 412), (1400, 482)], color=RED, dash="6,4")
c.arrow([(1084, 490), (1210, 490), (1210, 560), (1330, 560), (1330, 510), (1372, 510)], color=TEAL, both=True)
c.text(40, 695, "What replaces what", 18, "bold")
for i, (a, b, d) in enumerate((("DynamoDB", "one SQLite file", "same compare-and-swap"), ("S3", "a folder", "same keys"), ("Modal sandbox", "a process", "no isolation: runs as you"),
                               ("Step Functions", "a walker in the process", "open flows stop on restart, retry keeps finished parts"), ("Telegram", "lines in the terminal", ""))):
    y = 725 + 29 * i
    c.text(40, y, a, 15.5); c.arrow([(190, y - 5), (235, y - 5)]); c.text(255, y, b, 15.5, "bold"); c.text(470, y, d, 15, color="#37474f")
c.text(1000, 695, "Not in this version", 18, "bold")
c.text(1000, 725, "Model endpoints, GPU containers and real prices.", 15.5)
c.text(1000, 752, "The GPU name of a job is only noted: it uses what your machine has.", 15.5)
c.text(1000, 779, "macOS and Linux. On Windows use WSL.", 15.5)
print(c.save(HERE / "localhost"))
