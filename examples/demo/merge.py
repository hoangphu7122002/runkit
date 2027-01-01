import json
from pathlib import Path

rows = [json.loads(x) for p in sorted(Path("out").glob("part-*.jsonl")) for x in p.read_text().splitlines()]
Path("out/metrics.json").write_text(json.dumps({"answers": len(rows)}))
print("answers:", len(rows))
