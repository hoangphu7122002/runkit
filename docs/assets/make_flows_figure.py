"""Draws docs/assets/flows.{svg,png}. Run: python3 docs/assets/make_flows_figure.py"""
from pathlib import Path

from awsfig import GREEN, GREY, INK, ORANGE, TEAL, Fig

HERE = Path(__file__).parent
FN = "aws/compute/lambda"
c = Fig(1800, 1210, HERE / "icons")
c.title("rk flows: many steps, one file",
        "Step Functions keeps the order and waits. The gateway still picks the machine and holds the money. Dashed orange = option, can be off.")

c.group(20, 110, 200, 1000, "Clients", stroke=GREY, dash="6,4")
c.group(225, 110, 1400, 1000, "AWS, Singapore (rkgw-*)", stroke=INK)
c.group(1470, 110, 1770, 800, "GPU and heavy CPU", stroke=GREEN)
c.group(1180, 145, 1375, 365, "option: ECS (on)", stroke=ORANGE, dash="6,4")
c.group(245, 650, 655, 860, "option: SQS (off)", stroke=ORANGE, dash="6,4")

c.node(110, 420, "onprem/client/client", "rk, web page", ["start, approve, stop"], size=50)
c.node(110, 720, "programming/language/python", "Other projects", ["many jobs at once"], size=50)
c.node(330, 420, FN, "API", ["checks price", "and parameters"])
c.node(570, 420, "aws/integration/step-functions", "Step Functions", ["one machine per flow,", "versions, waits for free"])
c.node(820, 420, FN, "Flow", ["starts one step,", "asks for approval"])
c.node(1070, 230, FN, "Light", ["count, merge, compare,", "up to 30 min"])
c.node(1278, 230, "aws/compute/fargate", "Fargate Spot", ["longer or more memory"])
c.node(820, 730, "aws/database/dynamodb", "DynamoDB", ["job queue, flow state,", "limits per project"])
c.node(1070, 560, FN, "Tick", ["every minute + events:", "picks place, holds money,", "stops jobs of a dead flow"])
c.node(1278, 840, "aws/storage/simple-storage-service-s3", "S3", ["code, checkpoints,", "results of every step"])
c.node(330, 730, "aws/integration/simple-queue-service-sqs", "Job intake", ["+ queue for failures"])
c.node(570, 730, FN, "Intake", ["same job, once"])
c.node(1620, 300, "onprem/container/docker", "Modal sandboxes", ["1 to 40 shards at once,", "resume after a stop"])
c.node(1620, 560, "generic/compute/rack", "Kaggle", ["free GPU hours"], size=50)
c.node(110, 905, "saas/chat/telegram", "Telegram", ["your phone"], size=46)

c.arrow([(142, 420), (297, 420)]); c.step(222, 420, 1)
c.arrow([(363, 420), (537, 420)]); c.plate(455, 411, "start"); c.step(415, 420, 2)
c.arrow([(603, 420), (786, 420)]); c.plate(715, 411, "step + token"); c.step(645, 420, 3)
c.arrow([(820, 385), (820, 230), (1036, 230)]); c.plate(915, 221, "function"); c.step(820, 305, 4)
c.arrow([(820, 232), (820, 172), (1278, 172), (1278, 197)], color=ORANGE, dash="6,4")
c.arrow([(820, 506), (820, 697)]); c.plate(820, 610, "job"); c.step(820, 645, 5)
c.arrow([(1036, 580), (940, 580), (940, 730), (853, 730)], both=True); c.plate(935, 700, "queue, money")
c.arrow([(1103, 545), (1440, 545), (1440, 300), (1587, 300)]); c.plate(1362, 536, "open, check, stop", 13.5); c.step(1180, 545, 6)
c.arrow([(1440, 545), (1590, 545)])
c.arrow([(1653, 300), (1745, 300), (1745, 840), (1311, 840)], color=TEAL, both=True)
c.plate(1560, 831, "code in, results and checkpoints out"); c.step(1380, 840, 7)
c.arrow([(1278, 318), (1278, 807)], color=TEAL)
c.arrow([(1070, 318), (1070, 470), (1278, 470)], color=TEAL, head=False)
c.arrow([(1245, 840), (1090, 840), (1090, 665)], color=TEAL); c.plate(1172, 831, "result: wake")
c.arrow([(1036, 545), (570, 545), (570, 508)]); c.plate(700, 536, "step done"); c.step(620, 545, 8)
c.arrow([(142, 720), (297, 720)], color=ORANGE, dash="6,4")
c.arrow([(363, 730), (537, 730)], color=ORANGE, dash="6,4")
c.arrow([(603, 730), (787, 730)], color=ORANGE, dash="6,4")
c.arrow([(1050, 665), (1050, 905), (142, 905)], color=GREY, dash="3,4"); c.plate(600, 896, "done, failed, please approve")

y = 1045
c.text(40, y, "One flow", 16, "bold")
c.legend_steps(40, y + 28, [
    "You start a flow with parameters, from rk or the page.",
    "The API refuses it when its highest price is above the limit.",
    "Step Functions hands over one step and a token, then waits.",
    "Small CPU work runs in the Light function, or on Fargate.",
    "GPU work becomes jobs in the queue, split by measured speed.",
    "The tick opens machines where money and limits allow.",
    "Every shard writes to S3; a lost one continues alone.",
    "The tick answers the token: the next step starts."], cols=2, colw=560)
c.legend_arrows(1470, y, [("control", INK, ""), ("files", TEAL, ""), ("option", ORANGE, "6,4"), ("messages", GREY, "3,4")])
print(c.save(HERE / "flows"))
