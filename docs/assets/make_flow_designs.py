"""Draws docs/assets/flows/<flow>.{svg,png}: one system design per shared flow in flows/. Run: python3 docs/assets/make_flow_designs.py"""
from pathlib import Path

from awsfig import GREEN, GREY, INK, ORANGE, SUB, TEAL, Fig

HERE = Path(__file__).parent
RED, PURPLE = "#b3261e", "#6b3fa0"
JOB, FN, S3 = "onprem/container/docker", "aws/compute/lambda", "aws/storage/simple-storage-service-s3"
FARGATE, YOU, TG, SF = "aws/compute/fargate", "onprem/client/user", "saas/chat/telegram", "aws/integration/step-functions"
MID, TOP, BOT, STOP = 370, 175, 585, 668        # heights: main line, state boxes, the lane of failures
END = 1715


class Flow(Fig):
    def __init__(self, name, about):
        super().__init__(1800, 860, HERE / "icons")
        self.name = name
        self.title(name, about)
        self.group(165, 110, 1615, 755, f"Step Functions machine: rkgw-flow-{name}", icon="aws/integration/step-functions")
        self.node(80, MID, YOU, "You", ["rk or page"], size=50)

    def state(self, x0, x1, label, color=INK):
        self.group(x0, TOP, x1, BOT, label, stroke=color, dash="6,4", size=14.5)

    def job(self, x, y, title, sub, color=INK, opacity=1, icon=JOB):
        self.icon(x, y, icon, 44, opacity)
        self.text(x + 32, y - 2, title, 15.5, "bold", color=color)
        self.text(x + 32, y + 16, sub, 13.5, color=color if color != INK else SUB)

    def fan_out(self, x0, bus, xs, ys):
        self.arrow([(x0, MID), (bus, MID)], head=False)
        self.arrow([(bus, min(*ys, MID)), (bus, max(*ys, MID))], head=False)
        for y in ys:
            self.arrow([(bus, y), (xs, y)])

    def fan_in(self, rows, bus, x1, color=TEAL):
        ys = [y for _, y in rows]
        for x, y in rows:
            self.arrow([(x, y), (bus, y)], color=color, head=False)
        self.arrow([(bus, min(*ys, MID)), (bus, max(*ys, MID))], color=color, head=False)
        self.arrow([(bus, MID), (x1, MID)], color=color)

    def line(self, x0, x1, label="", color=INK, y=MID):
        self.arrow([(x0, y), (x1, y)], color=color)
        if label:
            self.plate((x0 + x1) / 2, y - 9, label, 13.5)

    def done(self, x0, words):
        self.node(END, MID, TG, "Telegram", words, size=50)
        self.line(x0, END - 30, color=GREEN)

    def failures(self, causes, retry_x, retry):
        """causes: (x, y from, words). All end in one place: the flow stops. Retry goes back to the step that failed."""
        x0, x1 = 1235, 1590
        for x, y, words in causes:
            join = x < x0 and x != min(c[0] for c in causes)
            self.arrow([(x, y), (x, STOP)] if join else [(x, y), (x, STOP), (x0, STOP)] if x < x0 else [(x, y), (x, STOP - 24)], color=RED, dash="6,4", head=not join)
            self.plate(x, (max(y, BOT) + STOP) / 2 + 2, words, 13.5, RED)
        self.rect(x0, STOP - 24, x1, STOP + 24, stroke=RED, fill="#fdf1f0", rx=8)
        self.text((x0 + x1) / 2, STOP + 5, "Flow stops, its open jobs stop too", 15, "bold", "middle", RED)
        self.arrow([(x1, STOP), (END, STOP), (END, MID + 82)], color=RED, dash="6,4")
        self.plate(END, STOP - 60, "the reason", 13.5, RED)
        self.arrow([(1410, STOP + 24), (1410, 728), (retry_x, 728), (retry_x, BOT + 2)], color=PURPLE, dash="2,4")
        self.plate((retry_x + 1410) / 2, 733, retry, 14, PURPLE)

    def end(self):
        items = [("control", INK, ""), ("files", TEAL, ""), ("good end", GREEN, ""), ("failure", RED, "6,4"), ("retry, when you ask for it", PURPLE, "2,4")]
        for i, (s, color, dash) in enumerate(items):
            x = 165 + i * 230
            self.arrow([(x, 800), (x + 55, 800)], color=color, dash=dash)
            self.text(x + 66, 805, s, 15)
        self.icon(1345, 800, JOB, 34)
        self.text(1370, 805, "Modal sandbox, GPU or CPU", 15)
        return self.save(HERE / "flows" / self.name)


def batch_infer():
    c = Flow("batch-infer", "One job over much data, for embedding or labelling. It measures the speed first, then splits itself.")
    c.state(190, 355, "trial · Modal", GREEN)
    c.node(272, MID, JOB, "Trial", ["Modal, 90 seconds", "of the real job"])
    c.state(400, 565, "plan · Task", ORANGE)
    c.node(482, MID, FN, "Plan", ["N = hours of work", "/ target minutes"])
    c.state(620, 1075, "infer · Map, N Modal sandboxes at once", GREEN)
    ys = [235, 320, 405, 535]
    c.line(112, 238)
    c.line(306, 448, "speed")
    c.fan_out(516, 655, 695, ys)
    c.job(722, ys[0], "Shard 0", "done")
    c.job(722, ys[1], "Shard 1", "machine lost", RED)
    c.job(722, ys[2], "Shard 2", "done")
    c.text(722, 475, "...", 24, "bold", "middle", GREY)
    c.job(722, ys[3], "Shard N-1", "done")
    c.arrow([(850, ys[1]), (898, ys[1])], color=RED, dash="6,4")
    c.job(925, ys[1], "Shard 1", "resumes")
    c.fan_in([(830, ys[0]), (1050, ys[1]), (830, ys[2]), (840, ys[3])], 1058, 1118)
    c.node(1152, MID, S3, "Parts", ["one file", "per shard"])
    c.state(1230, 1450, "merge · Task, one of two", ORANGE)
    c.arrow([(1186, MID), (1262, MID)], color=TEAL, head=False)
    for y in (265, 455):
        c.arrow([(1262, MID), (1262, y), (1306, y)], color=TEAL)
        c.arrow([(1374, y), (1424, y), (1424, MID)], color=TEAL, head=False)
    c.node(1340, 265, FN, "Lambda", ["usual size"])
    c.node(1340, 455, FARGATE, "Fargate Spot", ["very large files"])
    c.arrow([(1424, MID), (1498, MID)], color=TEAL)
    c.node(1532, MID, S3, "Result", ["nothing missing,", "nothing twice"])
    c.done(1566, ["done, cost"])
    c.failures([(900, BOT, "too many shards failed"), (1340, BOT, "items missing")], 700, "only the failed shards run again")
    return c.end()


def evaluate():
    c = Flow("evaluate", "Score one or more runs side by side. The flow passes only when the best number is high enough.")
    c.state(215, 655, "run · Map, one Modal sandbox each", GREEN)
    ys = [240, 370, 500]
    c.fan_out(112, 260, 320, ys)
    for y, t, s in zip(ys, ("Run A", "Run B", "Run C"), ("model or setting A", "model or setting B", "model or setting C")):
        c.job(347, y, t, s)
    c.fan_in([(515, y) for y in ys], 620, 738)
    c.node(772, MID, S3, "Metrics files", ["metrics.json", "of each run"])
    c.state(880, 1060, "metrics · Task", ORANGE)
    c.line(806, 936, color=TEAL)
    c.node(970, MID, FN, "Compare", ["reads one number", "of each, finds", "the best"])
    c.state(1110, 1340, "good-enough · Choice", ORANGE)
    c.line(1004, 1148)
    c.out.append(f'<path d="M1150,{MID} L1225,{MID - 62} L1300,{MID} L1225,{MID + 62} z" fill="#fff" stroke="{ORANGE}" stroke-width="2.2"/>')
    c.text(1225, MID - 3, "best at or", 14.5, "bold", "middle")
    c.text(1225, MID + 16, "above limit?", 14.5, "bold", "middle")
    c.arrow([(1300, MID), (1448, MID)], color=GREEN)
    c.plate(1385, MID - 9, "yes", 14.5, GREEN)
    c.node(1482, MID, S3, "Best run", ["number and", "outputs"])
    c.done(1516, ["passed"])
    c.failures([(560, BOT, "a run failed"), (1225, MID + 62, "no")], 330, "only the failed runs start again")
    return c.end()


def sweep():
    c = Flow("sweep", "Many settings on a little data, then only the best one on everything.")
    c.state(205, 625, "try · Map, Modal, 5 % of the data", GREEN)
    ys = [235, 325, 415, 535]
    c.fan_out(112, 245, 295, ys)
    for y, t, s, col in zip(ys, ("Setting 1", "Setting 2", "Setting 3", "Setting N"), ("has a number", "has a number", "failed: allowed for half", "has a number"), (INK, INK, RED, INK)):
        c.job(322, y, t, s, col)
    c.text(322, 485, "...", 24, "bold", "middle", GREY)
    c.fan_in([(455, ys[0]), (455, ys[1]), (455, ys[3])], 590, 693)
    c.node(727, MID, S3, "Metrics files", ["one number", "per setting"])
    c.state(820, 1000, "metrics · Task", ORANGE)
    c.line(761, 876, color=TEAL)
    c.node(910, MID, FN, "Compare", ["picks the best", "setting"])
    c.state(1055, 1420, "full · Map, Modal, the best one only", GREEN)
    c.line(944, 1120); c.plate(1030, MID - 9, "2 wins", 13.5)
    c.job(1150, 240, "Setting 1", "dropped", GREY, .3)
    c.job(1150, MID, "Setting 2", "on all the data")
    c.job(1150, 500, "Setting N", "dropped", GREY, .3)
    c.arrow([(1300, MID), (1468, MID)], color=TEAL)
    c.node(1502, MID, S3, "Best result", ["outputs of", "the full run"])
    c.done(1536, ["done, cost"])
    c.failures([(520, BOT, "more than half failed"), (1390, BOT, "full run failed")], 320, "finished settings are kept")
    return c.end()


def submit():
    c = Flow("submit", "The tracks of a competition side by side, one checked file, then a person decides. It uploads nothing itself.")
    c.state(205, 540, "tracks · Map, one Modal sandbox each", GREEN)
    ys = [240, 370, 500]
    c.fan_out(112, 245, 295, ys)
    for y, t in zip(ys, ("Track 1", "Track 2", "Track 3")):
        c.job(322, y, t, "its own job")
    c.fan_in([(440, y) for y in ys], 510, 603)
    c.node(637, MID, S3, "Outputs", ["of every track"])
    c.state(725, 905, "package · Modal", GREEN)
    c.line(671, 781, color=TEAL)
    c.node(815, MID, JOB, "Package", ["Modal: packs the", "file, checks it"])
    c.state(960, 1400, "review · Task, waits up to 48 h at no cost", PURPLE)
    c.arrow([(849, MID), (1012, MID)])
    c.node(1046, MID, TG, "Message", ["please look"], size=50)
    c.line(1078, 1158)
    c.node(1190, MID, YOU, "You look", ["on the page"], size=50)
    c.arrow([(1222, MID), (1270, MID)], head=False)
    c.arrow([(1270, 255), (1270, 485)], head=False)
    c.arrow([(1270, 255), (1455, 255), (1455, MID), (1470, MID)], color=GREEN)
    c.plate(1330, 246, "approve", 14.5, GREEN)
    for y, words in ((MID, "reject"), (485, "no answer")):
        c.arrow([(1270, y), (1375, y)], color=RED, dash="6,4", head=False)
        c.plate(1322, y - 9, words, 14.5, RED)
    c.node(1505, MID, S3, "File ready", ["you upload", "it yourself"])
    c.done(1539, ["ready"])
    c.failures([(470, BOT, "a track failed"), (815, BOT, "wrong format"), (1375, MID, "counts as no")], 320, "finished tracks are kept")
    return c.end()


for draw in (batch_infer, evaluate, sweep, submit):
    print(draw())
