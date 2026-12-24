"""Offline test of the guards in finops_public(): what stays out of the public FinOps cut.

    python3 grafana/test_build.py

No Grafana and no network. Each case plants one fault in what finops() returns and expects the
build to stop with the named assertion; the unchanged cut must pass.
"""

import importlib.util
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("build", os.path.join(HERE, "build.py"))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
real_finops = build.finops


def panel(d, title):
    return next(p for p in d["panels"] if p["title"] == title)


def plant(edit):
    def finops():
        d = real_finops()
        edit(d)
        return d
    return finops


def refuses(edit, needle):
    build.finops = plant(edit)
    try:
        build.finops_public()
    except AssertionError as e:
        assert needle in str(e), f"stopped for another reason: {e}"
        return
    finally:
        build.finops = real_finops
    raise SystemExit(f"FAIL: the cut passed with a planted fault ({needle})")


cut = build.finops_public()
assert cut["uid"] == "finops-public" and cut["templating"]["list"] == []
titles = {p["title"] for p in cut["panels"]}
for dropped in ("Top resources this month", "Fixed costs entered", "Resources this month", "Savings Plans and Reserved Instances"):
    assert dropped not in titles, f"FAIL: {dropped} is in the public cut"
for kept in ("One bill", "Plan price this month", "List price through the month against the plan",
             "Cache hit ratio, month to date", "Cache hit ratio per day"):
    assert kept in titles, f"FAIL: {kept} is not in the public cut"

# Only the Claude plan item may be read from the fixed-cost series.
refuses(lambda d: panel(d, "AWS, month to date")["targets"][0].update(expr="sum(fixed_cost_month_usd)"),
        "reads a fixed cost other than the Claude plan")
refuses(lambda d: panel(d, "AWS, month to date")["targets"][0].update(expr='max(fixed_cost_month_usd{item="GitHub"})'),
        "reads a fixed cost other than the Claude plan")
# A kept panel that is renamed in finops() leaves the cut loudly.
refuses(lambda d: panel(d, "One bill").update(title="One bill (renamed)"), "panels not found")
# A kept panel that shows labels without naming them.
refuses(lambda d: panel(d, "AWS, month to date")["targets"][0].update(format="table", expr="aws_cost_mtd_usd"),
        "shows labels without naming them")
# The words of the dropped panels never reach the JSON.
refuses(lambda d: panel(d, "AWS, month to date").update(description="Per resource, from the Resources row."), "in the public JSON")
refuses(lambda d: panel(d, "AWS, month to date").update(description="Entered in fixed-costs.json."), "in the public JSON")
# The plan line of the chart must not use a Grafana time variable (a public dashboard does not interpolate it).
chart = panel(cut, "List price through the month against the plan")
assert not any("__to" in t.get("expr", "") or "__from" in t.get("expr", "") for t in chart["targets"]), "FAIL: time variable in a public query"

print("ok: the public FinOps cut passes and refuses 6 planted faults")


# ---- Chain Traveler traffic (public): one site, counts only
import copy

ct = build.chaintraveler_traffic_public()
assert ct["uid"] == "chaintraveler-traffic-public" and ct["templating"]["list"] == []
ct_titles = {p["title"] for p in ct["panels"]}
for kept in ("App opens", "Timetable checks", "Timetable downloads", "Countries", "Crawlers and scripts", "Read this first"):
    assert kept in ct_titles, f"FAIL: {kept} is not in the Chain Traveler cut"
for dropped in ("Referrers", "Top pages"):
    assert dropped not in ct_titles, f"FAIL: {dropped} is in the Chain Traveler cut"


def ct_refuses(edit, needle):
    d = copy.deepcopy(ct)
    edit(d)
    try:
        build.check_site_public(d, build.CT_SITE)
    except AssertionError as e:
        assert needle in str(e), f"stopped for another reason: {e}"
        return
    raise SystemExit(f"FAIL: the Chain Traveler cut passed with a planted fault ({needle})")


ct_refuses(lambda d: panel(d, "App opens")["targets"][0].update(expr='sum(count_over_time({job="site-traffic"} [$__range]))'), "not fixed to chaintraveler.app")
ct_refuses(lambda d: panel(d, "App opens")["targets"][0].update(expr='sum(count_over_time({job="site-traffic", site=~"$site"} [$__range]))'), "not fixed to chaintraveler.app")
ct_refuses(lambda d: panel(d, "App opens")["targets"][0].update(expr='sum(count_over_time({job="site-traffic", site="chaintraveler.app", site=~".*"} [$__range]))'), "a site variable or a pattern")
ct_refuses(lambda d: panel(d, "Countries")["targets"][0].update(expr='sum by (referrer) (count_over_time({job="site-traffic", site="chaintraveler.app"} | json [$__range]))'), "reads referrer or User-Agent")
ct_refuses(lambda d: d["templating"]["list"].append({"name": "site"}), "template variables")
ct_refuses(lambda d: panel(d, "Read this first")["options"].update(content="Traffic of machinebehavior.io too."), "in the JSON")
ct_refuses(lambda d: panel(d, "Read this first")["options"].update(content="Top referrer hosts."), "in the JSON")
# Every query of the cut is the Chain Traveler stream, and none uses a Grafana time variable that a public dashboard does not fill.
for p in ct["panels"]:
    for t in p.get("targets", []):
        assert "__from" not in t["expr"] and "__to" not in t["expr"], f"FAIL: {p['title']} uses a time variable a public dashboard does not interpolate"

print("ok: the Chain Traveler public cut passes and refuses 7 planted faults")


# ---- DORA metrics (public): the numbers of two public repositories, nothing about the house
dora = build.dora_metrics_public()
assert dora["uid"] == "dora-metrics-public" and dora["templating"]["list"] == [] and not dora.get("annotations")
assert dora["title"].startswith("DORA metrics (DevOps Research and Assessment)")
dora_titles = {p["title"] for p in dora["panels"]}
for kept in ("Read this first", "Deployment frequency", "Change lead time", "Recovery time, change-caused",
             "Idle red time", "Change failures by cause per week", "Data age"):
    assert kept in dora_titles, f"FAIL: {kept} is not in the public DORA cut"
for dropped in ("Failed merge runs, last 30 days", "Failed refreshes, 7 days", build.DORA_INTERNAL_ROW):
    assert dropped not in dora_titles, f"FAIL: {dropped} is in the public DORA cut"
assert not any(band in json.dumps(dora) for band in ("Elite", "High performer", "Medium performer", "Low performer"))


def dora_refuses(edit, needle):
    d = copy.deepcopy(dora)
    edit(d)
    try:
        build.check_dora_public(d)
    except AssertionError as e:
        assert needle in str(e), f"stopped for another reason: {e}"
        return
    raise SystemExit(f"FAIL: the DORA cut passed with a planted fault ({needle})")


def query(d, expr):
    panel(d, "Deploys")["targets"][0].update(expr=expr)


dora_refuses(lambda d: d["templating"]["list"].append({"name": "repo"}), "template variables")
dora_refuses(lambda d: d.update(annotations={"list": [{"name": "deploys"}]}), "annotations")
dora_refuses(lambda d: query(d, 'max by (sha) (dora_failed_merge_run_info)'), "not public")
dora_refuses(lambda d: query(d, 'dora_deploys{repo="cto-powersuit"}'), "without naming them")
dora_refuses(lambda d: query(d, 'max by (instance) (dora_deploys)'), "shows the labels")
dora_refuses(lambda d: query(d, 'max(dora_deploys{repo="$repo"})'), "Grafana variable")
dora_refuses(lambda d: query(d, 'max(dora_deploys{repo="cto-powersuit"}) or up'), "more than one public series")
dora_refuses(lambda d: query(d, 'max(dora_deploys) or {job="node"}'), "more than one public series")
dora_refuses(lambda d: panel(d, "Deploys").update(description="Served by the container on the house host."), "in the public JSON")
dora_refuses(lambda d: panel(d, "Deploys").update(description="Read from 192.0.2.1."), "in the public JSON")
dora_refuses(lambda d: panel(d, "Deploys").update(description="By pull request author."), "in the public JSON")

print("ok: the DORA public cut passes and refuses 11 planted faults")


# ---- Site audience: the browser classes are the ones site-infra's stats/site_visits.py writes
aud = build.site_audience()
exprs = {p["title"]: [t["expr"] for t in p["targets"]] for p in aud["panels"] if p.get("targets")}
heat = exprs["People, and what they send"] + exprs["Machines"]
assert not any(f'visitor="{v}"' in e for v in ("robot", "scanner") for e in exprs["People, and what they send"]), "FAIL: robots set the readers' scale"
assert [next((v for v in ("reader", "possible", "robot", "scanner") if f'visitor="{v}"' in e), "bot") for e in heat] == \
    ["reader", "possible", "bot", "bot", "bot", "bot", "bot", "robot", "scanner"], "FAIL: heatmap rows"
assert [(p["options"]["color"]["min"], p["options"]["color"].get("max")) for p in aud["panels"] if p["type"] == "heatmap"] == [(0, None), (0, 60)], \
    "FAIL: small counts are drawn invisible"
assert len(set(heat)) == len(heat), "FAIL: two heatmap rows count the same thing"
assert [t for t, es in exprs.items() if any('agent="human"' in e for e in es)] == \
    ["Browsers that loaded a stylesheet, script or font, per hour (the old Human row)"], "FAIL: another panel counts unsorted browsers"
# A line as site_visits.py writes it (site-infra pull request 21): every field a panel reads must be in it, and first must be compared as Loki prints it.
line = {"path": "/map/", "country": "NL", "referrer": "reddit.com", "first": True, "why": "outside link", "id": "x"}
for title, es in exprs.items():
    for e in (e for e in es if "site-visits" in e):
        used = {f for f in re.findall(r"\| (\w+)=", e) + re.findall(r"[ (]\.(\w+)", e) + re.findall(r"sum by \((\w+)\)", e)
                if f not in ("source", "section")}
        assert used <= set(line), f"FAIL: {title} reads a field the job does not write: {used - set(line)}"
        assert ("| json" in e) == bool(used), f"FAIL: {title} parses lines it does not need, or reads a field without parsing: {e}"
        assert "first=" not in e or 'first="true"' in e, "FAIL: first is compared with something Loki never prints"
assert [t for t, es in exprs.items() if any('visitor="owner"' in e for e in es)] == ["Own page views"], "FAIL: own visits leak"
other = heat[6]
assert "visitor:" not in other and "vault-reference-pack" in other and "meta-webindexer" in other, "FAIL: Other bot leaves out the wrong names"
print("ok: the audience dashboard counts sorted browsers and keeps the owner's visits apart")
