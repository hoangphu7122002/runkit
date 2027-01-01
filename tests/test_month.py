"""The bill of a month."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest
from test_api import S, g  # noqa: F401  (fixture)

from rk.adapters.modal import modal_sandbox_provider as M
from rk.core.cost.rules.month import bounds


def test_bounds():
    now = datetime(2026, 12, 31, 16, tzinfo=timezone.utc).timestamp()
    m, a, b = bounds("", now); assert (m, a.isoformat()[:10], b.isoformat()[:10]) == ("2026-12", "2026-12-01", "2027-01-01")
    for bad in ("2027-01", "2026-13", "12-2026", "x"):
        with pytest.raises(ValueError): bounds(bad, now)


def test_month_adds_accounts_and_projects_and_names_nobody(g):  # noqa: F811
    g.api.credit = {"acct-a": 20, "acct-b": 25}
    g.handle("POST", "/jobs", {}, {"spec": S(project="p"), "id": "x"}); g.clock.t += 600; g.handle("POST", "/jobs/x/stop")
    s, m = g.handle("GET", "/cost/month"); assert s == 200
    assert (m["used_usd"], m["credit_usd"], m["current"]) == (15, 60, True) and [a["used"] for a in m["accounts"]] == [10, 5]
    assert m["parts"] == [{"name": "L4", "usd": 15}] and m["days"][0][1] == 15 and m["projects"][0]["project"] == "p" and m["projects"][0]["jobs"] == 1
    assert "acct-" not in json.dumps(m) and all(p["usd_per_hour"] > m["base_usd_per_hour"] for p in m["prices"])
    assert g.handle("GET", "/cost/month", {"month": "nope"})[0] == 400


def test_a_silent_account_is_shown_and_not_kept(g):  # noqa: F811
    g.api.down = {"acct-b"}
    m = g.handle("GET", "/cost/month")[1]; assert m["accounts"][1]["used"] is None and m["credit_usd"] == 30
    g.api.down = set(); assert g.handle("GET", "/cost/month")[1]["credit_usd"] == 60


@pytest.mark.parametrize("day,kinds", [(1, ["h"]), (31, ["d", "h"])])
def test_modal_reads_whole_days_by_day_and_today_by_hour(monkeypatch, day, kinds):
    now, asked = datetime(2026, 12, day, 15, 20, tzinfo=timezone.utc), []
    class Now(datetime):
        @classmethod
        def now(cls, tz=None): return now
    row = NS(interval_start=now, description="rk-pool", cost_by_resource={"L4": 1.5, "Network Egress": 9, "CPU": .5})
    bill = NS(summary=lambda c: NS(metered_cost=20, adjustments={"Free Storage": -10, "Network Egress Allowance": -1, "Credits": -9}),
              report=lambda start, end, resolution: asked.append(resolution) or [row])
    monkeypatch.setattr(M, "datetime", Now); monkeypatch.setattr(M.modal.Workspace, "from_context", lambda client: NS(billing=bill))
    p = M.ModalSandboxProvider([M.Account("a", "i", "s")]); p._clients["a"] = object()
    s = p.spending("a", datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert asked == kinds and (s.used, s.free) == (9, 11) and s.parts == {"L4": 1.5 * len(kinds), "CPU": .5 * len(kinds)}


def test_one_project_counts_only_its_own_runs(g):  # noqa: F811
    for i, (p, gpu) in enumerate((("p", ["L4"]), ("q", ["H100"]), ("p", []))):
        g.handle("POST", "/jobs", {}, {"spec": S(project=p, gpu=gpu), "id": f"x{i}"}); g.clock.t += 1800; g.handle("POST", f"/jobs/x{i}/stop")
    m, q = g.handle("GET", "/cost/month", {"project": "p"})[1], g.handle("GET", "/cost/month", {"project": "q"})[1]
    assert {j["id"] for j in m["jobs"]} == {"x0", "x2"} and {x["name"] for x in m["parts"]} == {"L4", "CPU only"} and "credit_usd" not in m
    assert m["used_usd"] == pytest.approx(sum(j["usd"] for j in m["jobs"]), abs=.01) == sum(d[1] for d in m["days"]) and q["used_usd"] > m["used_usd"]
    g.handle("POST", "/jobs", {}, {"spec": S(project="p"), "id": "run"}); assert g.handle("GET", "/cost/month", {"project": "p"})[1]["running"] == 1
    assert g.handle("GET", "/cost/month", {"project": "none"})[1]["jobs"] == []


def test_metered_cost_is_spread_over_the_runs_and_months(g):  # noqa: F811
    g.handle("POST", "/jobs", {}, {"spec": S(project="p"), "id": "x"}); now = g.clock.t
    r, v = g.j.store.get("jobs/x"); old = now - 40 * 86400
    g.j.store.put("jobs/x", {**r, "state": "succeeded", "usd": 6, "billed": True, "history": [{"run": "x-1", "usd": 1, "at": old}, {"run": "x-2", "usd": 2, "at": now}]}, v)
    m = g.handle("GET", "/cost/month", {"project": "p"})[1]; assert m["used_usd"] == 4 and m["jobs"][0]["billed"]


def test_models_follow_the_project(g):  # noqa: F811
    g.m.listing = lambda: [{"model": "a/b"}, {"model": "c/d"}]
    g.handle("POST", "/jobs", {}, {"spec": S(project="p"), "id": "x"}); r, v = g.j.store.get("jobs/x"); g.j.store.put("jobs/x", {**r, "spec": {**r["spec"], "models": ["a/b"]}}, v)
    assert [m["projects"] for m in g.handle("GET", "/models")[1]["models"]] == [["p"], []]
    assert [m["model"] for m in g.handle("GET", "/models", {"project": "p"})[1]["models"]] == ["a/b"] and g.handle("GET", "/models", {"project": "q"})[1]["models"] == []
