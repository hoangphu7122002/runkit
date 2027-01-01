"""Draws docs/assets/flow-steps.{svg,png}: the steps of each shared flow in flows/. Run: python3 docs/assets/make_flow_steps_figure.py"""
from pathlib import Path

from awsfig import GREEN, GREY, INK, ORANGE, Fig

HERE = Path(__file__).parent
PURPLE = "#6b3fa0"
GPU = (GREEN, "onprem/container/docker", "GPU or CPU machine")
FN = (ORANGE, "aws/compute/lambda", "Lambda")
ANY = (ORANGE, "aws/compute/lambda", "Lambda or Fargate")
YOU = (PURPLE, "onprem/client/user", "a person")
FLOWS = [
    ("batch-infer", ["One job over much data:", "embedding, labelling.", "Splits itself."], [
        ("trial", "Task", GPU, ["90 seconds of the job,", "measures its speed"]),
        ("plan", "Task", FN, ["shards = hours of work /", "target minutes, at most 20"]),
        ("infer", "Map", GPU, ["shards side by side,", "a lost one resumes alone"]),
        ("merge", "Task", ANY, ["joins the parts, finds", "missing and double items"])]),
    ("evaluate", ["Score one or more jobs,", "stop when the best", "number is too low."], [
        ("run", "Map", GPU, ["the jobs side by side, each", "writes metrics.json"]),
        ("metrics", "Task", FN, ["reads one number of each,", "finds the best"]),
        ("good-enough", "Choice", FN, ["best >= at_least?", "no: the flow fails"])]),
    ("sweep", ["Many settings on little", "data, the best one on", "everything."], [
        ("try", "Map", GPU, ["every setting on 5 % of the", "data; half of them may fail"]),
        ("metrics", "Task", FN, ["compares the numbers,", "picks the best setting"]),
        ("full", "Map", GPU, ["only the best setting,", "on all data"])]),
    ("submit", ["Tracks of a competition,", "packed and checked.", "Uploads nothing itself."], [
        ("tracks", "Map", GPU, ["one job per track,", "side by side"]),
        ("package", "Map", GPU, ["gets all outputs, packs the", "file, checks the format"]),
        ("review", "Task", YOU, ["waits up to 48 h at no cost;", "no answer counts as no"])]),
]
W, H, GAP, X0, Y0, ROW = 290, 138, 52, 300, 130, 190
c = Fig(1800, 1060, HERE / "icons")
c.title("The four flows: what each step does, and where",
        "One Step Functions machine per flow. Map = many at once, Task = one and wait for its answer, Choice = yes or no.")
for r, (name, about, steps) in enumerate(FLOWS):
    y = Y0 + r * ROW; mid = y + H / 2
    c.text(40, y + 36, name, 23, "bold")
    for i, line in enumerate(about):
        c.text(40, y + 62 + 20 * i, line, 15, color="#37474f")
    for i, (title, kind, (color, icon, place), lines) in enumerate(steps):
        x = X0 + i * (W + GAP)
        c.rect(x, y, x + W, y + H, stroke=color, fill="#ffffff", sw=2.2, rx=10)
        c.icon(x + 36, y + 38, icon, size=38)
        c.text(x + 66, y + 34, title, 18, "bold")
        c.text(x + 66, y + 54, place, 13.5, color="#37474f")
        c.text(x + W - 14, y + 34, kind, 14, "bold", anchor="end", color=color)
        for k, line in enumerate(lines):
            c.text(x + 16, y + 92 + 20 * k, line, 15)
        end = x + W
        c.arrow([(end + 4, mid), (end + GAP - 6, mid)], color=INK)
    c.text(end + GAP + 4, mid + 5, "done", 16, "bold", color=GREEN)
y = Y0 + 4 * ROW + 8
c.rect(40, y, 1760, y + 124, stroke=GREY, dash="6,4", rx=8)
c.text(60, y + 30, "The same in every flow", 17, "bold")
for i, line in enumerate(["A step fails: the flow stops, its other jobs stop too, and Telegram tells you why.",
                          "Retry: finished parts are kept, only the failed ones run again.",
                          "Before the start: the highest price of all steps is compared with the limit you set."]):
    c.text(60, y + 56 + 23 * i, line, 15)
for i, (color, word) in enumerate([(GREEN, "GPU or CPU machine: Modal, or Kaggle when the job allows it"), (ORANGE, "small CPU work on AWS"), (PURPLE, "waits for a person")]):
    c.rect(1180, y + 42 + 24 * i, 1200, y + 56 + 24 * i, stroke=color, sw=2.4, rx=3); c.text(1210, y + 54 + 24 * i, word, 15)
print(c.save(HERE / "flow-steps"))
