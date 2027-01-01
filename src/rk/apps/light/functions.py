"""CPU work that many flows share. A function gets its `with` and a Files; it returns a small dict, big things go to files.

New function: write it here with @function("name"); no change on AWS."""
from __future__ import annotations

import json

FUNCTIONS = {}


def function(name):
    def add(f):
        FUNCTIONS[name] = f
        return f
    return add


def _parts(files, prefixes, end):
    prefixes = [prefixes] if isinstance(prefixes, str) else prefixes
    for p in prefixes:
        found = [k for k in files.list(p) if k.endswith(end)]
        if not found:
            raise ValueError(f"no *{end} in {p}")
        for k in sorted(found):
            yield p, k


@function("count")
def count(w, files, out):
    """Rows of .jsonl files: {items: key or folder}"""
    return {"rows": sum(1 for _, k in _parts(files, w["items"], ".jsonl") for line in files.lines(k) if line.strip())}


@function("merge")
def merge(w, files, out):
    """All rows of the parts in one file. `key`: a field that must be different in every row; `expect`: how many rows there must be."""
    key, expect, seen, n = w.get("key") or "", int(w.get("expect") or 0), set(), 0

    def rows():
        nonlocal n
        for _, k in _parts(files, w["parts"], ".jsonl"):
            for line in files.lines(k):
                if not line.strip():
                    continue
                if key:
                    v = json.dumps(json.loads(line)[key], sort_keys=True)
                    if v in seen:
                        raise ValueError(f"{key}={v} is there twice, again in {k}")
                    seen.add(v)
                n += 1
                yield line.rstrip(b"\r\n") + b"\n"
    dest = out + "merged.jsonl"
    files.write(dest, rows())
    if expect and n != expect:
        raise ValueError(f"{n} rows, expected {expect}")
    return {"file": dest, "rows": n}


@function("metrics")
def metrics(w, files, out):
    """One number from the metrics file of every part, and the highest: {parts, file, key}"""
    rows = {}
    for p, k in _parts(files, w["parts"], w["file"]):
        d = json.loads(b"".join(files.lines(k)))
        if w["key"] not in d:
            raise ValueError(f"{k} has no {w['key']}; it has {', '.join(d)}")
        rows[p] = float(d[w["key"]])
    best = max(rows, key=rows.get)
    return {"best": rows[best], "best_part": best, "all": list(rows.values())}
