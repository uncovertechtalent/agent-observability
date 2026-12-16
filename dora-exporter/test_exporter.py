"""Offline tests of the dora exporter.

    python3 dora-exporter/test_exporter.py

No network and no gh. dora.py is stood in by a fake. With DORA_PY=/path/to/dora.py (the pinned
copy the Dockerfile fetches) one more case runs the real calculations over small fixture exports,
so a change in dora.py's record shape or targets shows here.
"""

import importlib.util
import json
import os
import re
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
REAL_DORA = os.environ.get("DORA_PY", "")
work = tempfile.mkdtemp()
os.environ["STATE_FILE"] = os.path.join(work, "state.json")
spec = importlib.util.spec_from_file_location("exporter", os.path.join(HERE, "exporter.py"))
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)
real_run_dora = ex.run_dora
NOW = 1797415200.0  # 2026-12-16 10:00 UTC

RECORD = {
    "deployment_frequency": {"deploys": 4, "per_week": 0.9, "bot_deploys": 1},
    "lead_time_hours": {"median": 2.0, "p75": 3.0, "p90": 4.0, "n": 3},
    "change_failure_rate": {"deploys_measured": 4, "failed_runs": 1, "raw_pct": 25, "change_caused_pct": 0,
                            "by_cause": {"change": 0, "infra": 0, "pin-drift": 0, "unknown": 1},
                            "failures": [{"sha": "abc123abc123", "cause": "unknown", "at": "2026-12-01T10:00:00Z",
                                          "note": "free text"}]},
    "restore_hours": {"episodes": [{"hours": 1.5, "cause": "unknown", "idle": False},
                                   {"hours": 2.0, "cause": "unknown", "idle": False}],
                      "change_caused": {"median": None, "n": 0}, "idle": {"n": 0, "total_hours": 0},
                      "still_red_since": None},
}
calls = []


def fake(args, token=""):
    calls.append((args, token))
    out = args[args.index("--export-out" if "--export" in args else "--out") + 1]
    with open(out, "w") as f:
        json.dump([{"metric": "change_failure_pct", "target": 15.0}, {"metric": "change_failure_by_cause", "target": ""}]
                  if "--export" in args else RECORD, f)
    return ""


# Weeks start on Monday, the last one ends today and is marked partial; the current window is 30 days.
current, weeks = ex.windows(date(2026, 12, 16))
assert current == (date(2026, 11, 16), date(2026, 12, 16))
assert len(weeks) == 13 and all(s.weekday() == 0 for s, _, _ in weeks)
assert weeks[-1] == (date(2026, 12, 14), date(2026, 12, 16), True) and weeks[-2][2] is False
assert ex.windows(date(2026, 12, 20))[1][-1][2] is True, "on Sunday the week is still running"
assert ex.windows(date(2026, 12, 21))[1][-1] == (date(2026, 12, 21), date(2026, 12, 21), True)
assert ex.windows(date(2026, 12, 21))[1][-2] == (date(2026, 12, 14), date(2026, 12, 20), False)

# The token: the owner's file wins, then the owner's variable, then GITHUB_TOKEN for its own owner only.
ex.TOKEN_DIR, ex.TOKEN, ex.TOKEN_OWNER = work, "fallback", "uncovertechtalent"
assert ex.token_for("uncovertechtalent") == "fallback"
assert ex.token_for("someone-else") == ""
assert ex.token_for("../etc") == ""
with open(os.path.join(work, "uncovertechtalent"), "w") as f:
    f.write("from-file\n")
assert ex.token_for("uncovertechtalent") == "from-file"

# Before the first success there is nothing but the error counter.
assert set(re.findall(r"^(dora_\w+)", ex.render(), re.M)) == {"dora_refresh_errors_total"}

# A refresh: one gather with the token, then offline runs without one.
ex.run_dora = fake
for repo, workflow in ex.REPOS:
    assert ex.refresh(repo, workflow, NOW)
gathers = [(a, t) for a, t in calls if "--gather" in a]
assert [a[a.index("--repo") + 1] for a, _ in gathers] == [r for r, _ in ex.REPOS]
assert all(t == "from-file" for _, t in gathers) and all(t == "" for a, t in calls if "--gather" not in a)
assert all("--causes" in a for a, _ in calls), "each repository ships a causes file"
for repo, _ in ex.REPOS:  # every shipped entry is one dora.py accepts, keyed by a full commit SHA
    with open(os.path.join(HERE, "causes", repo.split("/")[1] + ".json")) as f:
        for sha, entry in json.load(f)["by_sha"].items():
            assert re.fullmatch(r"[0-9a-f]{40}", sha) and entry["cause"] in ("change", "infra", "pin-drift", "unknown")
            assert isinstance(entry["idle"], bool) and entry["note"]
text = ex.render()
assert 'dora_change_failures{repo="cto-powersuit",cause="unknown"} 1' in text
assert 'dora_change_failure_raw_pct{repo="machinebehavior.io"} 25' in text
assert 'dora_restore_episodes{repo="cto-powersuit",cause="unknown",idle="false"} 2' in text
assert 'dora_restore_episode_hours{repo="cto-powersuit",cause="unknown",idle="false"} 3.5' in text
assert 'dora_default_target{metric="change_failure_pct"} 15.0' in text
assert 'period="2026-12-14 (part)"' in text
assert "dora_restore_hours{" not in text, "no change-caused episode, so no recovery time (not a zero)"
assert "free text" not in text and "from-file" not in text
assert f'dora_last_success_timestamp_seconds{{repo="cto-powersuit"}} {int(NOW)}' in text
assert len(re.findall(r"^# TYPE dora_weekly_change_failure_pct ", text, re.M)) == 1
assert len(set(re.findall(r"^(dora_\w+\{.*\}) ", text, re.M))) == len(re.findall(r"^dora_", text, re.M))


# A list that hit gh's row limit marks the history as incomplete.
def full(args, token=""):
    fake(args, token)
    return "warning: workflow runs hit the 500-row limit; older ones in the window may be missing."


assert 'dora_export_truncated{repo="cto-powersuit"} 0' in text
ex.run_dora = full
assert ex.refresh(*ex.REPOS[0], NOW)
assert 'dora_export_truncated{repo="cto-powersuit"} 1' in ex.render()
ex.run_dora = fake
assert ex.refresh(*ex.REPOS[0], NOW)


# GitHub fails: the last good values and their success time stay, the error counter moves.
def broken(args, token=""):
    raise RuntimeError("gh: HTTP 502")


ex.run_dora = broken
assert not ex.refresh(*ex.REPOS[0], NOW + 90000)
after = ex.render()
assert f'dora_last_success_timestamp_seconds{{repo="cto-powersuit"}} {int(NOW)}' in after
assert 'dora_refresh_errors_total{repo="cto-powersuit"} 1' in after
assert 'dora_change_failure_raw_pct{repo="cto-powersuit"} 25' in after
# Due again after the retry delay, not at once; a fresh success is not due for a day.
assert not ex.due("cto-powersuit", NOW + 90060) and ex.due("cto-powersuit", NOW + 90000 + ex.RETRY)
assert not ex.due("machinebehavior.io", NOW + 3600) and ex.due("machinebehavior.io", NOW + ex.REFRESH)

# A restart reads the saved values.
ex.state.clear()
ex.load_state()
assert set(ex.state) == {"cto-powersuit", "machinebehavior.io"}
assert 'dora_change_failure_raw_pct{repo="cto-powersuit"} 25' in ex.render()
# Values saved under another dora.py are dropped, so their shape cannot break a scrape.
saved_dora = ex.DORA_PY
ex.DORA_PY = os.path.join(HERE, "exporter.py")
ex.state.clear()
ex.load_state()
assert ex.state == {}
ex.DORA_PY = saved_dora
with open(ex.STATE_FILE, "w") as f:
    f.write("{broken")
ex.state.clear()
ex.load_state()
assert ex.state == {}

# A failing dora.py run does not put the token in the message.
ex.run_dora, ex.DORA_PY = real_run_dora, os.path.join(work, "echo.py")
with open(ex.DORA_PY, "w") as f:
    f.write("import os, sys\nprint('bad credential ' + os.environ['GH_TOKEN'], file=sys.stderr)\nsys.exit(2)\n")
try:
    ex.run_dora([], "s3cret-token")
    raise SystemExit("FAIL: a failing dora.py run passed")
except RuntimeError as e:
    assert "bad credential ***" in str(e) and "s3cret" not in str(e)

print("ok: exporter")

if REAL_DORA:
    with open(REAL_DORA) as f:
        assert "500-row limit" in f.read(), "dora.py's warning changed: the exporter would miss a truncated list"
    ex.DORA_PY = REAL_DORA
    ex.CAUSES_DIR = os.path.join(HERE, "causes")
    sha = "034dca09ca13dfcc5c7bcbfca9e67f6f40a16786"

    def fixture(args, token=""):
        if "--gather" in args:
            d = args[args.index("--exports") + 1]
            name = args[args.index("--repo") + 1].split("/")[1]
            os.makedirs(d)
            prs = [{"number": 1, "author": {"login": "a"}, "mergedAt": "2026-12-13T22:00:00Z",
                    "mergeCommit": {"oid": sha}},
                   {"number": 2, "author": {"login": "a"}, "mergedAt": "2026-12-13T22:20:00Z",
                    "mergeCommit": {"oid": "f" * 40}}]
            runs = [{"databaseId": i, "name": "checks", "event": "push", "status": "completed", "headBranch": "main",
                     "conclusion": c, "headSha": s, "createdAt": f"2026-12-13T22:{m:02d}:00Z",
                     "updatedAt": f"2026-12-13T22:{m + 3:02d}:00Z"}
                    for i, (c, s, m) in enumerate((("failure", sha, 0), ("success", "f" * 40, 21)))]
            for suffix, body in (("prs.json", prs), ("runs.json", runs), ("releases.json", [])):
                with open(os.path.join(d, f"{name}-{suffix}"), "w") as f:
                    json.dump(body, f)
            with open(os.path.join(d, f"{name}-first.txt"), "w") as f:
                f.write("1 2026-12-13T21:00:00Z\n2 2026-12-13T20:20:00Z\n")
            args = [a for a in args if a != "--gather"]
            args[args.index("--repo") + 1] = name
        return real_run_dora(args)

    ex.run_dora = fixture
    data = ex.collect("uncovertechtalent/cto-powersuit", "checks", date(2026, 12, 16), "")
    cur = data["current"]
    assert cur["deployment_frequency"]["deploys"] == 2 and cur["lead_time_hours"]["median"] == 1.5
    assert cur["change_failure_rate"]["change_caused_pct"] == 50 and cur["restore_hours"]["change_caused"]["median"] == 0.4
    assert data["targets"] == {"deployment_frequency_per_week": 1.0, "lead_time_median_h": 168.0,
                               "change_failure_pct": 15.0, "restore_median_h": 24.0}
    spec_b = importlib.util.spec_from_file_location("build", os.path.join(HERE, "..", "grafana", "build.py"))
    build = importlib.util.module_from_spec(spec_b)
    spec_b.loader.exec_module(build)
    assert build.DORA_TARGETS == data["targets"], "the dashboard draws other targets than dora.py's defaults"
    # 2026-12-13 is a Sunday, the last day of the week of the 7th: that week counts both merges.
    week = next(w["record"] for w in data["weeks"] if w["period"] == "2026-12-07")
    assert week["deployment_frequency"] == dict(week["deployment_frequency"], deploys=2, per_week=2.0)
    # Sunday and Monday runs: a merge late on Sunday counts, and a one-day running week does not fail.
    monday = ex.collect("uncovertechtalent/cto-powersuit", "checks", date(2026, 12, 14), "")
    assert monday["weeks"][-1]["period"] == "2026-12-14 (part)"
    assert monday["weeks"][-1]["record"]["deployment_frequency"]["deploys"] == 0
    sunday = ex.collect("uncovertechtalent/cto-powersuit", "checks", date(2026, 12, 13), "")
    assert sunday["weeks"][-1]["record"]["deployment_frequency"]["deploys"] == 2
    ex.state["cto-powersuit"] = {"success": NOW, "data": data}
    assert 'dora_restore_hours{repo="cto-powersuit"} 0.4' in ex.render()
    print("ok: exporter with the real dora.py")
