"""Feed the DORA metrics (DevOps Research and Assessment) of two repositories to Prometheus.

This is the DevOps Research and Assessment delivery measure, not DORA (EU) 2022/2554.

All calculations are dora.py's, from the CTO Powersuit's `sdlc:dora-metrics` skill, taken
unchanged at a pinned commit (see the Dockerfile). Once a day per repository this exporter
runs it: one `--gather` (through `gh`) over the whole history window, then one offline run
for the current 30 days and one per calendar week, and serves what those runs wrote as
gauges on :9203. Each week is a `period` label, so an instant query draws the history from
the first day, without backfilling Loki or Prometheus.

A failed refresh keeps the last good values (also across restarts) and the time of the last
successful run, so a dashboard shows old data as old. Standard library only, plus `gh`.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The repositories measured, and the workflow on main whose runs count. Both are public.
REPOS = (
    ("uncovertechtalent/cto-powersuit", "checks"),
    ("uncovertechtalent/machinebehavior.io", "Conformity"),
)

HERE = os.path.dirname(os.path.abspath(__file__))
DORA_PY = os.environ.get("DORA_PY", os.path.join(HERE, "dora.py"))
# <name>.json per repository, dora.py's causes format. A repository without one has every failure "unknown".
CAUSES_DIR = os.environ.get("CAUSES_DIR", os.path.join(HERE, "causes"))
STATE_FILE = os.environ.get("STATE_FILE", "/data/state.json")
PORT = int(os.environ.get("PORT", "9203"))
REFRESH = int(os.environ.get("REFRESH_SECONDS", str(24 * 3600)))
RETRY = int(os.environ.get("RETRY_SECONDS", "3600"))
CURRENT_DAYS = 30  # dora.py's default window
WEEKS = 13
TIMEOUT = 900  # one dora.py run; --gather makes one call per merged pull request

# Token files as deploy-exporter reads them: one per owner, mounted read-only (see docker-compose.yml).
TOKEN = os.environ.get("GITHUB_TOKEN", "")
TOKEN_OWNER = os.environ.get("GITHUB_TOKEN_OWNER", "uncovertechtalent")
TOKEN_DIR = os.environ.get("GITHUB_TOKEN_DIR", "")

state = {}  # short repo name -> {"success": epoch, "data": {...}}
errors = {}  # short repo name -> failed refreshes since start
attempts = {}  # short repo name -> epoch of the last attempt
lock = threading.Lock()


def log(*a):
    print(datetime.now(timezone.utc).strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def token_for(owner):
    """The owner's token file (renewed outside, read on every use), else the variables."""
    if TOKEN_DIR and re.fullmatch(r"[A-Za-z0-9-]+", owner):
        try:
            with open(os.path.join(TOKEN_DIR, owner.lower())) as f:
                if tok := f.read().strip():
                    return tok
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"token file of {owner} cannot be read ({type(e).__name__}); using the variables")
    own = os.environ.get("GITHUB_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", owner.upper()))
    if own:
        return own
    return TOKEN if owner.lower() == TOKEN_OWNER.lower() else ""


def run_dora(args, token=""):
    """Run dora.py and return its stderr. The token reaches gh through the environment only."""
    env = dict(os.environ)
    env.pop("GH_TOKEN", None)
    env.pop("GITHUB_TOKEN", None)
    if token:
        env["GH_TOKEN"] = token
    p = subprocess.run([sys.executable, DORA_PY, *args], capture_output=True, text=True, env=env, timeout=TIMEOUT)
    if p.returncode != 0:
        msg = p.stderr.strip()[-500:]
        raise RuntimeError(msg.replace(token, "***") if token else msg)
    return p.stderr


def windows(today):
    """The current window and the calendar weeks (Monday first) up to today."""
    first = today - timedelta(days=today.weekday(), weeks=WEEKS - 1)
    weeks = []
    for i in range(WEEKS):
        start = first + timedelta(weeks=i)
        end = min(start + timedelta(days=6), today)  # dora.py counts both ends: Monday to Sunday is 7 days
        weeks.append((start, end, start + timedelta(days=6) >= today))  # still running, its Sunday included
    return (today - timedelta(days=CURRENT_DAYS), today), weeks


def collect(repo, workflow, today, token):
    """Every number of one repository, straight from dora.py's metrics records."""
    owner, name = repo.split("/")
    current, weeks = windows(today)
    since = min(current[0], weeks[0][0])
    causes = os.path.join(CAUSES_DIR, f"{name}.json")
    causes = ["--causes", causes] if os.path.isfile(causes) else []
    with tempfile.TemporaryDirectory() as tmp:
        exports, series = os.path.join(tmp, "exports"), os.path.join(tmp, "series.json")
        common = ["--workflow", workflow, "--exports", exports, *causes]
        stderr = run_dora(["--gather", "--repo", repo, *common, "--since", since.isoformat(),
                           "--until", today.isoformat(), "--export", "json", "--export-out", series], token)

        def record(start, end):
            out = os.path.join(tmp, "record.json")
            run_dora(["--repo", name, *common, "--since", start.isoformat(), "--until", end.isoformat(),
                      "--out", out])
            with open(out) as f:
                return json.load(f)

        with open(series) as f:
            targets = {r["metric"]: r["target"] for r in json.load(f) if r.get("target") not in ("", None)}
        data = {"current": record(*current), "targets": targets, "truncated": "500-row limit" in stderr,
                "weeks": []}
        for start, end, partial in weeks:
            data["weeks"].append({"period": start.isoformat() + (" (part)" if partial else ""),
                                  "record": record(start, end)})
    return data


def dora_version():
    """The sha256 of dora.py: saved values of another version may have another shape."""
    try:
        with open(DORA_PY, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def load_state():
    try:
        with open(STATE_FILE) as f:
            saved = json.load(f)
        known = {r.split("/")[1] for r, _ in REPOS}
        version = dora_version()
        state.update({k: v for k, v in saved.items()
                      if k in known and "success" in v and "data" in v and v.get("dora") == version})
        log(f"state loaded for {', '.join(sorted(state)) or 'no repository'}")
    except FileNotFoundError:
        log("no state yet")
    except (OSError, ValueError, AttributeError, TypeError) as e:
        log(f"state not loaded: {type(e).__name__}")


def save_state():
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def refresh(repo, workflow, now=None):
    """One refresh. On any failure the previous values and their success time stay."""
    now = time.time() if now is None else now
    owner, name = repo.split("/")
    attempts[name] = now
    try:
        data = collect(repo, workflow, datetime.fromtimestamp(now, timezone.utc).date(), token_for(owner))
    except Exception as e:
        errors[name] = errors.get(name, 0) + 1
        log(f"refresh of {name} failed: {e}")
        return False
    with lock:
        state[name] = {"success": now, "data": data, "dora": dora_version()}
        try:
            save_state()
        except OSError as e:
            log(f"state not saved: {type(e).__name__}")
    log(f"refreshed {name}")
    return True


def due(name, now):
    success = state.get(name, {}).get("success", 0)
    return now - success >= REFRESH and now - attempts.get(name, 0) >= RETRY


def poller():
    while True:
        for repo, workflow in REPOS:
            if due(repo.split("/")[1], time.time()):
                refresh(repo, workflow)
        time.sleep(60)


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def epoch(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def episode_groups(episodes):
    """dora.py's restore episodes counted and summed by cause and idle, nothing recomputed."""
    out = {}
    for e in episodes:
        n, h = out.get((e["cause"], e["idle"]), (0, 0.0))
        out[(e["cause"], e["idle"])] = (n + 1, round(h + e["hours"], 1))
    return out


def render():
    samples = {}

    def add(name, help_, labels, value, kind="gauge"):
        if value is None:
            return
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        samples.setdefault(name, (help_, kind, []))[2].append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    with lock:
        snapshot = dict(state)
    targets = {}
    for repo, _ in REPOS:
        name = repo.split("/")[1]
        r = {"repo": name}
        add("dora_refresh_errors_total", "Failed refreshes since start.", r, errors.get(name, 0), "counter")
        if name not in snapshot:
            continue
        data = snapshot[name]["data"]
        targets.update(data["targets"])
        add("dora_last_success_timestamp_seconds", "When the last successful dora.py run finished.", r,
            int(snapshot[name]["success"]))
        add("dora_export_truncated", "1 if a gh export hit its row limit, so old weeks may be incomplete.", r,
            int(data["truncated"]))

        m = data["current"]
        df, lt = m["deployment_frequency"], m["lead_time_hours"]
        cfr, rt = m["change_failure_rate"], m["restore_hours"]
        add("dora_deploys", "Deploys (merges to main) in the current window.", r, df["deploys"])
        add("dora_deploys_bot", "Deploys by bots in the current window.", r, df["bot_deploys"])
        add("dora_deployment_frequency_per_week", "Deployment frequency per week, current window.", r, df["per_week"])
        for q in ("median", "p75", "p90"):
            add("dora_lead_time_hours", "Change lead time, first commit to merge, current window.",
                {**r, "quantile": q}, lt[q])
        add("dora_change_failure_raw_pct", "Failed merge runs as a share of merge runs, every cause.", r, cfr["raw_pct"])
        add("dora_change_failure_change_caused_pct", "The share classified as change-caused.", r,
            cfr["change_caused_pct"])
        add("dora_change_failure_measured_runs", "Merge runs on main with a result.", r, cfr["deploys_measured"])
        for cause, n in cfr["by_cause"].items():
            add("dora_change_failures", "Failed merge runs by cause; unknown means unclassified.",
                {**r, "cause": cause}, n)
        for f in cfr["failures"]:
            add("dora_failed_merge_run_info", "One failed merge run (internal dashboard).",
                {**r, "sha": f["sha"], "cause": f["cause"], "at": f["at"]}, 1)
        add("dora_restore_hours", "Median recovery time of change-caused, non-idle episodes.", r,
            rt["change_caused"]["median"])
        for (cause, idle), (n, hours) in episode_groups(rt["episodes"]).items():
            lab = {**r, "cause": cause, "idle": str(idle).lower()}
            add("dora_restore_episodes", "Red-to-green episodes of the workflow on main.", lab, n)
            add("dora_restore_episode_hours", "Hours of those episodes, summed.", lab, hours)
        add("dora_idle_red_hours", "Red time while nobody worked the fix, apart from recovery time.", r,
            rt["idle"]["total_hours"])
        add("dora_main_red_since_timestamp_seconds", "Set while main is still red.", r,
            int(epoch(rt["still_red_since"])) if rt["still_red_since"] else None)

        for w in data["weeks"]:
            p = {**r, "period": w["period"]}
            rec = w["record"]
            add("dora_weekly_deploys_per_week", "Deployment frequency per week.", p,
                rec["deployment_frequency"]["per_week"])
            add("dora_weekly_lead_time_median_hours", "Median change lead time.", p, rec["lead_time_hours"]["median"])
            c = rec["change_failure_rate"]
            add("dora_weekly_change_failure_pct", "Change failure rate.", {**p, "rate": "all failed"}, c["raw_pct"])
            add("dora_weekly_change_failure_pct", "Change failure rate.", {**p, "rate": "change-caused"},
                c["change_caused_pct"])
            for cause, n in c["by_cause"].items():
                add("dora_weekly_change_failures", "Failed merge runs by cause.", {**p, "cause": cause}, n)
            add("dora_weekly_restore_hours", "Median change-caused recovery time.", p,
                rec["restore_hours"]["change_caused"]["median"])
            add("dora_weekly_idle_red_hours", "Idle red time.", p, rec["restore_hours"]["idle"]["total_hours"])
    for metric, value in sorted(targets.items()):
        add("dora_default_target", "dora.py's default target (a placeholder, not one a team agreed).",
            {"metric": metric}, value)
    out = []
    for name, (help_, kind, lines) in samples.items():
        out += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}", *lines]
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = render().encode() if self.path.startswith("/metrics") else b"dora-exporter: see /metrics\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    if not os.path.isfile(DORA_PY):
        log(f"dora.py not found at {DORA_PY}")
        return 2
    load_state()
    threading.Thread(target=poller, daemon=True).start()
    log(f"serving :{PORT}/metrics")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
