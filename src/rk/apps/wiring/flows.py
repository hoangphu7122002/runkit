"""flows/**/*.yml -> Flow. On AWS the parsed files travel in the zip as one JSON (scripts/build_lambda.py): no YAML reader there."""
from __future__ import annotations

import json
from pathlib import Path

from ...core.flow.model.flow import Flow, FlowError, parse

PACKED = Path(__file__).parents[1] / "flow" / "flows.json"


def read(folder: Path) -> dict[str, Flow]:
    import yaml
    out = {}
    for f in sorted(folder.glob("**/*.yml")):
        try:
            flow = parse(yaml.safe_load(f.read_text()), str(f.relative_to(folder)))
        except yaml.YAMLError as e:
            raise FlowError(f"{f.name}: not valid YAML: {e}") from None
        if flow.name in out:
            raise FlowError(f"{f.name}: a flow named {flow.name} exists already")
        out[flow.name] = flow
    return out


def packed() -> dict[str, Flow]:
    return {d["name"]: Flow(**d) for d in json.loads(PACKED.read_text())} if PACKED.exists() else {}
