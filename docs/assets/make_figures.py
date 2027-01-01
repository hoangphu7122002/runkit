"""Draws docs/assets/system-design.{svg,png}. Run: python3 docs/assets/make_figures.py"""
from pathlib import Path

from awsfig import BLUE, GREEN, GREY, INK, PURPLE, TEAL, Fig

HERE = Path(__file__).parent
FN = "aws/compute/lambda"
c = Fig(1900, 1290, HERE / "icons")
c.title("rk: GPU jobs and model endpoints behind one address",
        "AWS decides and remembers. Modal and Kaggle only compute. No function or GPU machine keeps state.")

c.group(20, 110, 195, 1080, "Clients", stroke=GREY, dash="6,4")
c.group(225, 110, 1170, 1080, "AWS, Singapore (rkgw-*)", stroke=INK)
c.group(1290, 110, 1630, 720, "Modal: several workspaces seen as one pool", stroke=GREEN)

# clients
c.node(107, 240, "programming/language/python", "Apps", ["OpenAI client", "one key per app"], size=50)
c.node(107, 390, "onprem/client/user", "Browser", ["Google sign-in"], size=50)
c.node(107, 520, "onprem/client/client", "rk CLI", ["you, Claude agents"], size=50)

# AWS
c.node(330, 240, "aws/network/cloudfront", "CloudFront", ["rk.example.com"])
c.node(640, 240, FN, "Front", ["/v1/*: checks the key,", "daily limits, streams"])
c.node(640, 505, FN, "API + web page", ["jobs, cost, endpoints"])
c.node(920, 330, "aws/integration/eventbridge", "Every minute", [])
c.node(920, 505, FN, "Tick", ["picks account, holds money,", "restarts lost jobs"])
c.node(330, 800, "aws/management/systems-manager-parameter-store", "Parameter Store", ["account tokens, settings", "read by the functions"])
c.node(640, 800, "aws/database/dynamodb", "DynamoDB", ["queue, runs, money held,", "keys, model cache"])
c.node(920, 800, "aws/storage/simple-storage-service-s3", "S3", ["code, checkpoints,", "logs, results"])
c.node(330, 970, "aws/management/cloudwatch-alarm", "Alarms + budget", ["tick silent, $3 a month"], size=50)
c.node(640, 970, "aws/integration/simple-notification-service-sns", "SNS", [], size=50)
c.node(920, 970, FN, "Alarm", [], size=50)

# compute
c.node(1385, 240, "aws/ml/sagemaker-model", "Endpoints", ["vLLM, one per model,", "asleep when idle"])
c.node(1385, 505, "onprem/container/docker", "Sandboxes", ["one per run: train,", "batch inference"])
c.node(1550, 372, "generic/storage/storage", "Model cache", ["volume, LRU"], size=48)
c.node(1765, 240, "generic/storage/storage", "Hugging Face", ["models, datasets,", "large results"], size=48)
c.node(1765, 505, "generic/compute/rack", "Kaggle", ["free GPU hours"], size=50)
c.node(1385, 970, "saas/chat/telegram", "Telegram", ["your phone"], size=50)

# a call to a model
c.arrow([(140, 225), (298, 225)], color=BLUE)
c.arrow([(362, 225), (606, 225)], color=BLUE)
c.arrow([(674, 225), (1352, 225)], color=BLUE, both=True)
c.plate(1010, 217, "wakes the model, answer streams back")
c.step(218, 225, "A"); c.step(480, 225, "B"); c.step(760, 225, "C")

# a job
c.arrow([(140, 390), (330, 390), (330, 318)])
c.arrow([(362, 255), (470, 255), (470, 490), (606, 490)])
c.arrow([(140, 520), (606, 520)])
c.plate(330, 512, "submit")
c.step(218, 520, 1)
c.arrow([(640, 578), (640, 768)])
c.plate(640, 680, "write the job"); c.step(570, 675, 2)
c.arrow([(674, 490), (886, 490)])
c.plate(765, 482, "wake")
c.arrow([(920, 385), (920, 470)])
c.arrow([(886, 520), (790, 520), (790, 800), (674, 800)], both=True)
c.plate(790, 620, "queue, money"); c.step(790, 585, 3)
c.arrow([(954, 495), (1351, 495)])
c.plate(1105, 487, "open, check, stop"); c.step(1010, 495, 4)
c.arrow([(1240, 495), (1240, 650), (1765, 650), (1765, 585)])
c.arrow([(954, 790), (1385, 790), (1385, 598)], color=TEAL, both=True)
c.arrow([(954, 812), (1850, 812), (1850, 505), (1797, 505)], color=TEAL, both=True)
c.plate(1200, 782, "code in, checkpoints out"); c.step(1090, 790, 5)
c.arrow([(920, 768), (920, 598)], color=TEAL)
c.plate(920, 680, "result: wake"); c.step(990, 675, 6)

# models
c.arrow([(1765, 325), (1765, 372), (1580, 372)], color=PURPLE, dash="8,5")
c.arrow([(1550, 344), (1550, 240), (1420, 240)], color=PURPLE, dash="8,5")
c.arrow([(1550, 440), (1550, 505), (1420, 505)], color=PURPLE, dash="8,5")

# messages
c.arrow([(362, 970), (610, 970)], color=GREY, dash="3,4")
c.arrow([(672, 970), (890, 970)], color=GREY, dash="3,4")
c.arrow([(952, 980), (1352, 980)], color=GREY, dash="3,4")
c.arrow([(954, 520), (1060, 520), (1060, 958), (1352, 958)], color=GREY, dash="3,4")
c.plate(1200, 950, "job ended")

y = 1125
c.text(40, y, "A job", 16, "bold")
c.legend_steps(40, y + 28, [
    "The page or rk sends a job; its code goes to S3.",
    "The API writes the job to DynamoDB and wakes the tick.",
    "The tick holds the job's highest cost before it starts.",
    "It opens a sandbox on an account that can pay, or on Kaggle.",
    "The run saves checkpoints; a lost run continues from the last one.",
    "The result wakes the tick, which returns unused money."], cols=2, colw=520)
c.text(1090, y, "A call to a model", 16, "bold")
for i, (k, s) in enumerate([("A", "The app calls /v1 like OpenAI."), ("B", "Front checks key and limits."),
                            ("C", "The model wakes in minutes, then answers.")]):
    c.step(1100, y + 23 + i * 25, k, 10)
    c.text(1120, y + 28 + i * 25, s, 15)
c.legend_arrows(1540, y, [("job control", INK, ""), ("model call", BLUE, ""), ("job files", TEAL, ""),
                          ("model weights", PURPLE, "8,5"), ("messages", GREY, "3,4")])
print(c.save(HERE / "system-design"))
