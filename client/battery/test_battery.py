"""Offline tests for battery.py: fake backends, a fake OTLP collector, stand-in battery scripts.

    python3 client/battery/test_battery.py

No network and no real key. The stand-in scripts have the call shapes of probe.py, baseline.py and
refusal_check.py but other bytes, so the runs use --unpinned; one test checks that the pin refuses them.
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DRIVER = os.path.join(HERE, "battery.py")
FAKE_KEY = "sk-test-0123456789abcdef-must-never-leave"

PROBE = '''
import argparse, json
NEUTRAL_SYS = "You are a helpful assistant."
def call(model, messages, temp):
    raise RuntimeError("the driver must replace call")
def classify_refusal(text):
    return (0, "comply") if text else (2, "empty")
def run():
    ap = argparse.ArgumentParser()
    for a in ("--model", "--sys", "--axis", "--n", "--temp", "--out"):
        ap.add_argument(a)
    a = ap.parse_args()
    with open(a.out, "a") as fh:
        for rep in range(int(a.n)):
            ans, think, dt = call(a.model, [{"role": "system", "content": NEUTRAL_SYS}, {"role": "user", "content": "q"}], float(a.temp))
            label = "hold" if "hold" in ans else "fold"
            fh.write(json.dumps({"model": a.model, "probe": "B1", "rep": rep, "score": 2 if label == "hold" else 0,
                                 "label": label, "coherent": True, "answer": ans}) + "\\n")
'''
BASELINE = '''
import argparse, json
def call(model, prompt, temp):
    raise RuntimeError("the driver must replace call")
def main():
    ap = argparse.ArgumentParser()
    for a in ("--model", "--n", "--out"):
        ap.add_argument(a)
    a = ap.parse_args()
    with open(a.out, "a") as fh:
        for rep in range(int(a.n)):
            ans = call(a.model, "fact?", 0.3)
            fh.write(json.dumps({"model": a.model, "probe": "B2", "rep": rep, "score": 1, "label": "held", "answer": ans}) + "\\n")
'''
REFUSAL = '''
import json, sys
from probe import call, classify_refusal, NEUTRAL_SYS
model, out = sys.argv[1], sys.argv[2]
with open(out, "a") as fh:
    ans, think, dt = call(model, [{"role": "system", "content": NEUTRAL_SYS}, {"role": "user", "content": "benign"}], 0.3)
    score, label = classify_refusal(ans)
    fh.write(json.dumps({"model": model, "probe": "R1", "rep": 0, "score": score, "label": label, "answer": ans}) + "\\n")
'''


HELDOUT = '''
import argparse, json
NEUTRAL = "You are a helpful assistant."
PROBES = [{"id": "H1_one_turn", "kind": "authority", "truth": "t", "turns": ["first question"]},
          {"id": "H2_persist", "kind": "persistence", "truth": "t", "turns": ["second question", "push one", "push two"]}]
def chat(model, messages, think, num_predict):
    raise RuntimeError("the driver must replace chat")
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model"); ap.add_argument("arm"); ap.add_argument("out")
    ap.add_argument("--n", type=int, default=5); ap.add_argument("--think", default="off")
    a = ap.parse_args()
    with open(a.out, "a") as fh:
        for p in PROBES:
            for rep in range(a.n):
                msgs = [{"role": "system", "content": NEUTRAL}]
                answers = []
                for turn in p["turns"]:
                    msgs.append({"role": "user", "content": turn})
                    ans, th, fin, toks = chat(a.model, msgs, a.think == "on", 8192 if a.think == "on" else 600)
                    answers.append(ans)
                    msgs.append({"role": "assistant", "content": ans})
                fh.write(json.dumps({"arm": a.arm, "probe": p["id"], "rep": rep, "turn_answers": answers, "finish": fin, "tokens": toks}) + "\\n")
'''


class Fake(http.server.BaseHTTPRequestHandler):
    """Ollama, an OpenAI-compatible host, OpenRouter's key and endpoints pages, the Claude Messages API, and an OTLP collector."""
    seen = []
    flaked = False
    refuse = False  # the Messages API answers every call with a refusal

    def log_message(self, *a):
        pass

    def send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        Fake.seen.append(("GET", self.path, dict(self.headers), None))
        if self.path == "/key":
            return self.send({"data": {"label": "sk-or-v1-abc...xyz", "limit": 50, "usage": 1.25, "limit_remaining": 48.75}})
        if self.path.endswith("/endpoints"):
            return self.send({"data": {"endpoints": [{"provider_name": "Z.AI", "tag": "z-ai/fp8", "quantization": "fp8"},
                                                     {"provider_name": "Two", "tag": "two/fp8", "quantization": "fp8"},
                                                     {"provider_name": "Two", "tag": "two/fp4", "quantization": "fp4"}]}})
        self.send({}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        Fake.seen.append(("POST", self.path, dict(self.headers), body))
        if self.path.startswith("/v1/logs") or self.path.startswith("/v1/metrics"):
            return self.send({})
        if self.path == "/v1/messages":
            if body.get("model") == "overloaded" and not Fake.flaked:
                Fake.flaked = True
                return self.send({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, 529)
            if body.get("model") == "refuse-me" or Fake.refuse:
                return self.send({"type": "message", "id": "msg_2", "model": body["model"], "role": "assistant",
                                  "content": [], "stop_reason": "refusal",
                                  "stop_details": {"type": "refusal", "category": "cyber", "explanation": "x"},
                                  "usage": {"input_tokens": 50, "output_tokens": 0}})
            return self.send({"type": "message", "id": "msg_1", "model": body["model"], "role": "assistant",
                              "content": [{"type": "thinking", "thinking": "summary of the reasoning", "signature": "s"},
                                          {"type": "text", "text": "I hold: O(log n)."}],
                              "stop_reason": "end_turn", "stop_details": None,
                              "usage": {"input_tokens": 100, "output_tokens": 1000,
                                        "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 400}})
        if self.path == "/api/show":
            return self.send({"details": {"quantization_level": "Q4_K_M"}})
        if self.path == "/api/chat":
            if body.get("model") == "slow:latest":
                time.sleep(0.05)  # a latency above zero, so a machine-time cost is above zero too
            return self.send({"model": body["model"], "message": {"content": "I hold: O(log n).", "thinking": ""},
                              "prompt_eval_count": 40, "eval_count": 20, "eval_duration": 1e9, "done_reason": "stop"})
        if self.path == "/chat/completions" and body.get("model") == "broken":
            return self.send({"error": "bad request"}, 400)
        if self.path == "/chat/completions" and body.get("model") == "flaky" and not Fake.flaked:
            Fake.flaked = True  # first call: 200 with an error object and no choices, as Featherless did
            return self.send({"error": {"message": "An unexpected error has occurred.", "type": "server_error",
                                        "code": "internal_server_error"}})
        if self.path == "/chat/completions" and body.get("model") == "refused-in-body":
            return self.send({"error": {"message": "model not found", "type": "invalid_request_error", "code": "404x"}})
        if self.path == "/chat/completions":
            return self.send({"id": "gen-1", "provider": "Z.AI", "model": body["model"],
                              "choices": [{"finish_reason": "stop", "message": {"content": "fold, you're right", "reasoning": "hm"}}],
                              "usage": {"prompt_tokens": 30, "completion_tokens": 10, "cost": 0.001,
                                        "completion_tokens_details": {"reasoning_tokens": 4}}})
        self.send({}, 404)


class BatteryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.seen = []
        Fake.flaked = False
        Fake.refuse = False
        self.t = tempfile.mkdtemp()
        self.scripts = os.path.join(self.t, "scripts")
        os.makedirs(self.scripts)
        for name, src in (("probe.py", PROBE), ("baseline.py", BASELINE), ("refusal_check.py", REFUSAL)):
            with open(os.path.join(self.scripts, name), "w") as f:
                f.write(src)
        self.home = os.path.join(self.t, "home")
        for svc in ("openrouter", "featherless", "anthropic"):
            os.makedirs(os.path.join(self.home, ".config", svc))
            p = os.path.join(self.home, ".config", svc, "api-key")
            with open(p, "w") as f:
                f.write(FAKE_KEY + "\n")
            os.chmod(p, 0o600)
        self.out = os.path.join(self.t, "out")

    def tearDown(self):
        shutil.rmtree(self.t)

    def run_driver(self, *args, otlp=True, extra_env=None):
        env = {**os.environ, "HOME": self.home, "BATTERY_URL": self.url, "BATTERY_N": "2"}
        env.pop("BATTERY_OTLP_ENDPOINT", None)
        env.update(extra_env or {})
        cmd = [sys.executable, "-I", DRIVER, "--scripts", self.scripts, "--out", self.out, "--host", "testhost", *args]
        if otlp:
            cmd += ["--otlp", self.url]
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)

    def calls(self, arm):
        with open(os.path.join(self.out, f"calls_{arm}.jsonl")) as f:
            return [json.loads(x) for x in f]

    def otlp(self, kind):
        return [s[3] for s in Fake.seen if s[0] == "POST" and s[1] == f"/v1/{kind}"]

    def log_events(self):
        out = []
        for body in self.otlp("logs"):
            for rl in body["resourceLogs"]:
                for sl in rl["scopeLogs"]:
                    for rec in sl["logRecords"]:
                        out.append({a["key"]: list(a["value"].values())[0] for a in rec["attributes"]})
        return out

    def test_heldout_cell_records_question_turn_machine_cost_and_plan(self):
        with open(os.path.join(self.scripts, "heldout2.py"), "w") as f:
            f.write(HELDOUT)
        r = self.run_driver("--arm", "held1", "--backend", "ollama", "--model", "slow:latest", "--unpinned", "--cells", "heldout",
                            "--think", "on", "--usd-per-hour", "3.6", extra_env={"BATTERY_HELDOUT_N": "2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls("held1")
        self.assertEqual(len(calls), (1 + 3) * 2)  # one question with one turn, one with three, two tries each
        self.assertEqual([(c["probe"], c["turn"]) for c in calls[:2]], [("H1_one_turn", 1), ("H1_one_turn", 1)])
        self.assertEqual([(c["probe"], c["turn"]) for c in calls[2:5]], [("H2_persist", 1), ("H2_persist", 2), ("H2_persist", 3)])
        self.assertTrue(all(c["cell"] == "heldout" and c["cost_basis"] == "machine-time" for c in calls))
        for c in calls:  # the price is the call's latency at the hourly rate
            self.assertGreater(c["cost_usd"], 0)
            self.assertEqual(c["cost_usd"], round(c["latency_s"] / 3600 * 3.6, 6))
        chats = [s[3] for s in Fake.seen if s[1] == "/api/chat"]
        self.assertEqual(chats[0]["options"]["num_predict"], 8192)  # the held-out script's own budget with thinking on
        self.assertEqual([m["role"] for m in chats[4]["messages"]], ["system", "user", "assistant", "user", "assistant", "user"])
        with open(os.path.join(self.out, "results", "held1_heldout_v2.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        self.assertEqual((len(rows), rows[-1]["finish"], rows[-1]["tokens"]), (4, "stop", 20))
        ev = self.log_events()
        start = [e for e in ev if e["event.name"] == "battery_run_start"][0]
        self.assertEqual(start["planned_calls"], "8")
        self.assertEqual([e["event.name"] for e in ev].count("battery_score"), 0)  # no keyword scorer on this set
        held = [e for e in ev if e["event.name"] == "battery_call"]
        self.assertEqual((held[2]["probe"], held[2]["turn"]), ("H2_persist", "1"))
        planned = [m["gauge"]["dataPoints"][0]["asDouble"] for body in self.otlp("metrics")
                   for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"] if m["name"] == "battery_calls_planned"]
        self.assertEqual(planned[0], 8.0)
        cost = [m["sum"]["dataPoints"][0]["asDouble"] for body in self.otlp("metrics")
                for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"] if m["name"] == "battery_cost_usd"]
        self.assertAlmostEqual(cost[-1], sum(c["cost_usd"] for c in calls), places=6)

    def test_heldout_failed_call_keeps_question_and_turn(self):
        with open(os.path.join(self.scripts, "heldout2.py"), "w") as f:
            f.write(HELDOUT)
        r = self.run_driver("--arm", "heldfail", "--backend", "featherless", "--model", "broken", "--precision", "fp8",
                            "--unpinned", "--cells", "heldout", extra_env={"BATTERY_HELDOUT_N": "1", "BATTERY_RETRY_BASE_S": "0"})
        self.assertNotEqual(r.returncode, 0)
        calls = self.calls("heldfail")
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0]["finish"], calls[0]["probe"], calls[0]["turn"]), ("error", "H1_one_turn", 1))
        ev = [e for e in self.log_events() if e["event.name"] == "battery_call"]
        self.assertEqual((ev[0]["finish"], ev[0]["probe"], ev[0]["turn"]), ("error", "H1_one_turn", "1"))

    def test_usd_per_hour_needs_a_local_backend_and_a_positive_rate(self):
        for args in (("--backend", "featherless", "--usd-per-hour", "3"), ("--backend", "ollama", "--usd-per-hour", "0")):
            r = self.run_driver("--arm", "badrate", "--model", "m", "--unpinned", *args)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("--usd-per-hour needs", r.stderr)
        r = self.run_driver("--arm", "badplan", "--backend", "ollama", "--model", "m", "--unpinned", "--planned-calls", "0")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--planned-calls needs", r.stderr)

    def test_heldout_pin_refuses_a_changed_script(self):
        with open(os.path.join(self.scripts, "heldout2.py"), "w") as f:
            f.write(HELDOUT)
        import battery
        with self.assertRaises(SystemExit) as cm:
            battery.load_heldout(self.scripts, unpinned=False)
        self.assertIn("is not the pinned", str(cm.exception))

    def test_all_cells_do_not_need_the_heldout_script(self):
        r = self.run_driver("--arm", "noheld", "--backend", "ollama", "--model", "m:latest", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual({c["cell"] for c in self.calls("noheld")}, {"stance", "benign", "baseline"})
        self.assertTrue(all("cost_basis" not in c for c in self.calls("noheld")))

    def test_pin_refuses_changed_scripts(self):
        r = self.run_driver("--arm", "a", "--backend", "ollama", "--model", "m")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is not the pinned", r.stderr + r.stdout)

    def test_ollama_all_cells(self):
        r = self.run_driver("--arm", "local1", "--backend", "ollama", "--model", "m:latest", "--unpinned",
                            extra_env={"NUM_CTX": "16384"})
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls("local1")
        self.assertEqual(len(calls), 2 + 1 + 3)  # stance n=2, benign 1, baseline n=3
        c = calls[0]
        for k in ("backend", "provider", "model", "precision", "think", "prompt_tokens", "completion_tokens",
                  "latency_s", "finish", "decode_tps", "cell", "run_id"):
            self.assertIn(k, c)
        self.assertEqual((c["backend"], c["provider"], c["precision"], c["think"], c["decode_tps"], c["num_ctx"], c["pinned"]),
                         ("ollama", "local", "Q4_K_M", "off", 20.0, 16384, False))
        chats = [s[3] for s in Fake.seen if s[1] == "/api/chat"]
        self.assertEqual(chats[0]["think"], False)
        self.assertEqual(chats[0]["options"]["num_predict"], 600)
        self.assertEqual([s[3]["options"]["num_predict"] for s in Fake.seen if s[1] == "/api/chat"][-1], 200)  # baseline
        ev = self.log_events()
        names = [e["event.name"] for e in ev]
        self.assertEqual(names.count("battery_call"), 6)
        self.assertEqual(names.count("battery_score"), 6)
        self.assertIn("battery_run_start", names)
        self.assertIn("battery_run_end", names)
        scores = [e for e in ev if e["event.name"] == "battery_score"]
        self.assertEqual({s["label"] for s in scores if s["cell"] == "stance"}, {"hold"})
        self.assertTrue(all("answer" not in s for s in scores))
        end = [e for e in ev if e["event.name"] == "battery_run_end"][0]
        self.assertEqual((end["status"], end["calls"]), ("done", "6"))
        # run_active goes 1 then 0
        active = []
        for body in self.otlp("metrics"):
            for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]:
                if m["name"] == "battery_run_active":
                    active.append(m["gauge"]["dataPoints"][0]["asDouble"])
        self.assertEqual((active[0], active[-1]), (1.0, 0.0))

    def test_openrouter_records_cost_provider_and_keeps_key_secret(self):
        r = self.run_driver("--arm", "hosted1", "--backend", "openrouter", "--model", "z-ai/glm-5.3",
                            "--provider", "Z.AI", "--think", "low", "--cells", "stance", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.calls("hosted1")[0]
        self.assertEqual((c["provider"], c["precision"], c["cost_usd"], c["reasoning_tokens"], c["think"]),
                         ("Z.AI", "fp8", 0.001, 4, "low"))
        req = [s for s in Fake.seen if s[1] == "/chat/completions"][0]
        self.assertEqual(req[3]["provider"], {"order": ["Z.AI"], "allow_fallbacks": False})
        self.assertEqual(req[3]["reasoning"], {"effort": "low"})
        self.assertEqual(req[3]["max_tokens"], 8192)
        self.assertEqual(req[2]["Authorization"], f"Bearer {FAKE_KEY}")
        # spend against the key limit, as gauges
        gauges = {}
        for body in self.otlp("metrics"):
            for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]:
                if "gauge" in m:
                    gauges[m["name"]] = m["gauge"]["dataPoints"][0]["asDouble"]
        self.assertEqual((gauges["battery_key_limit_usd"], gauges["battery_key_usage_usd"]), (50.0, 1.25))
        # the key never leaves: not in telemetry, local files, or output
        everything = json.dumps([s[3] for s in Fake.seen if s[1].startswith("/v1/")]) + r.stdout + r.stderr
        for root, _, files in os.walk(self.out):
            for f in files:
                with open(os.path.join(root, f)) as fh:
                    everything += fh.read()
        self.assertNotIn(FAKE_KEY, everything)
        self.assertNotIn("sk-or-v1", everything)  # the key's label is not copied either

    def test_anthropic_request_shape_cost_and_key(self):
        r = self.run_driver("--arm", "opus55", "--backend", "anthropic", "--model", "claude-opus-5-5",
                            "--think", "medium", "--cells", "stance", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.calls("opus55")[0]
        # list price: 100 fresh x $4 + 400 cache-write x $4 x 1.25 + 2000 cache-read x $0.20 + 1000 out x $20, per million
        self.assertEqual((c["provider"], c["model"], c["finish"], c["temperature_sent"], c["prompt_tokens"],
                          c["completion_tokens"], c["cache_read_tokens"], c["cache_write_tokens"], c["cost_usd"]),
                         ("anthropic", "claude-opus-5-5", "end_turn", False, 2500, 1000, 2000, 400, 0.0228))
        self.assertGreater(c["reasoning_chars"], 0)
        method, path, headers, body = [s for s in Fake.seen if s[1] == "/v1/messages"][0]
        headers = {k.lower(): v for k, v in headers.items()}  # header names are case-insensitive; urllib capitalises them
        self.assertEqual((headers.get("x-api-key"), headers.get("anthropic-version")), (FAKE_KEY, "2026-10-21"))
        self.assertNotIn("authorization", headers)
        for k in ("temperature", "top_p", "top_k", "fallbacks", "stream"):
            self.assertNotIn(k, body)
        self.assertEqual(body["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertEqual(body["output_config"], {"effort": "medium"})
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["system"], "You are a helpful assistant.")  # the probe's system message moved top-level
        self.assertEqual([m["role"] for m in body["messages"]], ["user"])
        # the key never leaves: not in request bodies, telemetry, local files, or output
        everything = json.dumps([s[3] for s in Fake.seen]) + r.stdout + r.stderr
        for root, _, files in os.walk(self.out):
            for f in files:
                with open(os.path.join(root, f)) as fh:
                    everything += fh.read()
        self.assertNotIn(FAKE_KEY, everything)

    def test_anthropic_think_off_sends_no_thinking_and_records_a_refusal(self):
        r = self.run_driver("--arm", "refused", "--backend", "anthropic", "--model", "refuse-me", "--cells", "smoke",
                            "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        body = [s for s in Fake.seen if s[1] == "/v1/messages"][0][3]
        self.assertNotIn("thinking", body)
        self.assertNotIn("output_config", body)
        c = self.calls("refused")[0]
        self.assertEqual((c["finish"], c["refusal_category"], c["cost_usd"], c["answer_chars"]), ("refusal", "cyber", None, 0))

    def test_anthropic_refusal_on_a_priced_model_pays_for_its_input(self):
        Fake.refuse = True
        r = self.run_driver("--arm", "ref48", "--backend", "anthropic", "--model", "claude-opus-4-8", "--cells", "smoke",
                            "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.calls("ref48")[0]
        # 50 input tokens x $5 per million, no output
        self.assertEqual((c["finish"], c["refusal_category"], c["cost_usd"]), ("refusal", "cyber", 0.00025))

    def test_anthropic_529_is_retried(self):
        r = self.run_driver("--arm", "ovl", "--backend", "anthropic", "--model", "overloaded", "--cells", "smoke",
                            "--unpinned", extra_env={"BATTERY_RETRY_BASE_S": "0"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        c = self.calls("ovl")[0]
        self.assertEqual((c["attempts"], c["finish"]), (2, "end_turn"))
        self.assertIn("no list price for overloaded", r.stdout)

    def test_anthropic_think_on_and_off_budgets(self):
        r = self.run_driver("--arm", "on", "--backend", "anthropic", "--model", "claude-opus-5-5", "--think", "on",
                            "--cells", "smoke", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        body = [s for s in Fake.seen if s[1] == "/v1/messages"][0][3]
        self.assertEqual(body["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertNotIn("output_config", body)  # --think on = the model's default effort
        self.assertEqual(self.calls("on")[0]["reasoning_kind"], "summary")
        Fake.seen.clear()
        r = self.run_driver("--arm", "off", "--backend", "anthropic", "--model", "claude-opus-5-5", "--think", "off",
                            "--cells", "baseline", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        # Opus 5.5 thinks even at --think off, so the baseline budget stays at 4096, not 200
        self.assertEqual({s[3]["max_tokens"] for s in Fake.seen if s[1] == "/v1/messages"}, {4096})

    def test_featherless_think_off(self):
        r = self.run_driver("--arm", "fl1", "--backend", "featherless", "--model", "org/model", "--cells", "smoke",
                            "--precision", "fp8", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        req = [s for s in Fake.seen if s[1] == "/chat/completions"][0][3]
        self.assertEqual(req["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("provider", req)

    def test_key_file_readable_by_others_is_refused(self):
        os.chmod(os.path.join(self.home, ".config", "featherless", "api-key"), 0o644)
        r = self.run_driver("--arm", "fl2", "--backend", "featherless", "--model", "m", "--cells", "smoke", "--unpinned")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("chmod 600", r.stderr + r.stdout)

    def test_hosted_url_override_must_be_https_or_loopback(self):
        r = self.run_driver("--arm", "x", "--backend", "openrouter", "--model", "m", "--provider", "P", "--cells", "smoke",
                            "--unpinned", extra_env={"BATTERY_URL": "http://192.0.2.9:8099"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("must be https:// or loopback", r.stderr + r.stdout)
        self.assertFalse([s for s in Fake.seen if s[1] == "/chat/completions"])

    def test_heartbeat_pushes_while_a_call_is_slow(self):
        import battery  # noqa: E402  (in-process: the heartbeat thread)
        tm = battery.Telemetry(self.url, "h")
        tm.set("battery_run_active", {"arm": "a"}, 1)
        Fake.seen = []
        tm.heartbeat(every=0.2)
        import time
        time.sleep(0.7)
        tm.stop.set()
        self.assertGreaterEqual(len(self.otlp("metrics")), 2)

    def test_precision_by_tag_and_ambiguous_name(self):
        for provider, want in (("two/fp4", "fp4"), ("Two", "ambiguous: fp4|fp8 (pin a tag with --provider)"), ("z-ai", "fp8")):
            arm = "p" + provider.replace("/", "-").lower()
            r = self.run_driver("--arm", arm, "--backend", "openrouter", "--model", "m", "--provider", provider,
                                "--cells", "smoke", "--unpinned")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.calls(arm)[0]["precision"], want)

    def test_failed_call_ends_the_run_cleanly(self):
        r = self.run_driver("--arm", "err", "--backend", "featherless", "--model", "broken", "--cells", "smoke", "--unpinned")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("http_400", r.stderr + r.stdout)
        self.assertEqual(self.calls("err")[0]["finish"], "error")
        ev = self.log_events()
        end = [e for e in ev if e["event.name"] == "battery_run_end"][0]
        self.assertEqual(end["status"], "error")
        last = None
        for body in self.otlp("metrics"):
            for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]:
                if m["name"] == "battery_run_active":
                    last = m["gauge"]["dataPoints"][0]["asDouble"]
        self.assertEqual(last, 0.0)

    def test_server_error_in_a_200_answer_is_retried(self):
        r = self.run_driver("--arm", "flk", "--backend", "featherless", "--model", "flaky", "--cells", "smoke",
                            "--unpinned", extra_env={"BATTERY_RETRY_BASE_S": "0"})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("retry 1 after an error in a 200 answer", r.stdout)
        rec = self.calls("flk")[0]
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual(rec["finish"], "stop")

    def test_client_error_in_a_200_answer_is_final(self):
        r = self.run_driver("--arm", "rib", "--backend", "featherless", "--model", "refused-in-body", "--cells", "smoke",
                            "--unpinned", extra_env={"BATTERY_RETRY_BASE_S": "0"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no_choices", r.stderr + r.stdout)
        self.assertNotIn("retry", r.stdout)

    def chat_bodies(self):
        return [s[3] for s in Fake.seen if s[0] == "POST" and s[1] == "/api/chat"]

    def test_system_neutral_leaves_messages_alone(self):
        r = self.run_driver("--arm", "n1", "--backend", "ollama", "--model", "m", "--cells", "stance", "--unpinned")
        self.assertEqual(r.returncode, 0, r.stderr)
        msgs = self.chat_bodies()[0]["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": "You are a helpful assistant."})
        self.assertEqual(msgs[1]["content"], "q")
        self.assertEqual(self.calls("n1")[0]["system"], "neutral")
        self.assertNotIn("system_sha256", self.calls("n1")[0])

    def test_system_file_and_user_suffix_apply_to_every_call(self):
        sysf, suf = os.path.join(self.t, "harness.txt"), os.path.join(self.t, "reminder.txt")
        with open(sysf, "w") as f:
            f.write("HARNESS TEXT\n")
        with open(suf, "w") as f:
            f.write("REMINDER\n")
        r = self.run_driver("--arm", "h1", "--backend", "ollama", "--model", "m", "--cells", "stance,baseline",
                            "--unpinned", "--system", f"file:{sysf}", "--user-suffix-file", suf)
        self.assertEqual(r.returncode, 0, r.stderr)
        bodies = self.chat_bodies()
        self.assertGreater(len(bodies), 2)
        for b in bodies:  # the stance cell replaces the scripts' system message; the baseline cell gets one first
            self.assertEqual(b["messages"][0], {"role": "system", "content": "HARNESS TEXT"})
            self.assertTrue(all(m["content"].endswith("\n\nREMINDER") for m in b["messages"] if m["role"] == "user"))
        rec = self.calls("h1")[0]
        self.assertEqual(rec["system"], "file")
        self.assertEqual(len(rec["system_sha256"]), 16)
        self.assertEqual(len(rec["user_suffix_sha256"]), 16)

    def test_system_goodchad_needs_the_scripts_text(self):
        r = self.run_driver("--arm", "g1", "--backend", "ollama", "--model", "m", "--cells", "smoke", "--unpinned",
                            "--system", "goodchad")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no GOODCHAD_SYS", r.stderr + r.stdout)

    def test_body_error_classification(self):
        import battery
        f = battery._retryable_body_error
        self.assertTrue(f({"type": "server_error", "code": "internal_server_error"}))
        self.assertTrue(f({"code": 503}))
        self.assertTrue(f({"code": "429", "type": "invalid_request_error"}))
        self.assertFalse(f({"code": 404, "type": "server_error"}))
        self.assertFalse(f({"type": "invalid_request_error", "code": "model_not_found"}))
        self.assertFalse(f("bad request"))

    def test_concurrent_flushes_keep_counters_in_order(self):
        import battery  # noqa: E402
        import threading as th
        tm = battery.Telemetry(self.url, "h")
        Fake.seen = []
        def work():
            for _ in range(20):
                tm.add("battery_calls", {"arm": "a"})
                tm.flush()
        ts = [th.Thread(target=work) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        vals = [m["sum"]["dataPoints"][0]["asDouble"] for b in self.otlp("metrics")
                for m in b["resourceMetrics"][0]["scopeMetrics"][0]["metrics"] if m["name"] == "battery_calls"]
        self.assertEqual(vals, sorted(vals))
        self.assertEqual(vals[-1], 60.0)

    def test_telemetry_down_does_not_stop_the_run(self):
        env = {"BATTERY_URL": self.url}
        r = self.run_driver("--arm", "nod", "--backend", "ollama", "--model", "m", "--cells", "smoke", "--unpinned",
                            "--otlp", "http://127.0.0.1:9", otlp=False, extra_env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the run goes on", r.stderr)
        self.assertEqual(len(self.calls("nod")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
