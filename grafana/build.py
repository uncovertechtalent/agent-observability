"""Build the Grafana dashboards as JSON from Python.

Run `python3 grafana/build.py` after editing; commit the generated JSON.
Grafana provisions the files from grafana/dashboards/ read-only, so the
repo stays the source of truth and UI edits cannot drift from it.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}


class Layout:
    """Places panels left to right on Grafana's 24-column grid."""

    def __init__(self):
        self.x = self.y = self.row_h = 0
        self.next_id = 1

    def place(self, panel, w, h):
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        panel["id"] = self.next_id
        self.next_id += 1
        self.x += w
        self.row_h = max(self.row_h, h)
        return panel

    def row(self, title):
        self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        panel = self.place({"type": "row", "title": title, "collapsed": False, "panels": []}, 24, 1)
        self.x, self.y, self.row_h = 0, self.y + 1, 0
        return panel


def target(expr, legend="", ds=PROM, ref="A", **extra):
    t = {"datasource": ds, "expr": expr, "refId": ref}
    if legend:
        t["legendFormat"] = legend
    t.update(extra)
    return t


def stat(title, expr, unit="short", legend="", decimals=None, description="", ds=PROM):
    t = target(expr, legend, ds=ds)
    if ds is LOKI:
        t["queryType"] = "instant"
    p = {
        "type": "stat", "title": title, "description": description, "datasource": ds,
        "targets": [t],
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "area"},
    }
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    return p


def timeseries(title, targets, unit="short", stack=False, description=""):
    return {
        "type": "timeseries", "title": title, "description": description, "datasource": PROM,
        "targets": [target(e, l, ref=chr(65 + i)) for i, (e, l) in enumerate(targets)],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "custom": {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 15 if stack else 0,
                           "stacking": {"mode": "normal" if stack else "none"}, "showPoints": "never"},
            },
            "overrides": [],
        },
        "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["mean", "max"]},
                    "tooltip": {"mode": "multi"}},
    }


def heatmap(title, expr, description=""):
    return {
        "type": "heatmap", "title": title, "description": description, "datasource": PROM,
        "targets": [target(expr, "{{le}}", format="heatmap")],
        "options": {"calculate": False, "yAxis": {"unit": "s"}, "color": {"scheme": "Oranges"},
                    "cellGap": 1, "tooltip": {"show": True, "yHistogram": True}},
    }


def logs(title, expr, description=""):
    return {
        "type": "logs", "title": title, "description": description, "datasource": LOKI,
        "targets": [target(expr, ds=LOKI)],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                    "enableLogDetails": True, "prettifyLogMessage": False},
    }


def table(title, expr, ds=PROM, description="", instant=True):
    t = target(expr, ds=ds)
    if ds is PROM:
        t.update({"instant": instant, "format": "table"})
    return {"type": "table", "title": title, "description": description, "datasource": ds,
            "targets": [t], "options": {"showHeader": True}}


def dashboard(uid, title, description, panels, variables=(), refresh="30s", time_from="now-6h"):
    return {
        "uid": uid, "title": title, "description": description, "tags": ["agent-observability"],
        "timezone": "browser", "schemaVersion": 41, "version": 1, "editable": False,
        "refresh": refresh, "time": {"from": time_from, "to": "now"},
        "templating": {"list": list(variables)}, "panels": panels,
        "links": [{"type": "dashboards", "tags": ["agent-observability"], "asDropdown": True, "title": "Dashboards"}],
    }


def query_var(name, label, query, ds=PROM):
    return {"name": name, "label": label, "type": "query", "datasource": ds,
            "query": {"query": query, "refId": name}, "definition": query,
            "includeAll": True, "allValue": ".*", "multi": True, "current": {"text": "All", "value": "$__all"}, "refresh": 2}


def loki_label_var(name, label, label_name, stream):
    """Label values from Loki. Grafana's Loki variable takes a structured query (type 1 = label values);
    a plain label_values(...) string lists only "All" in Grafana 12, and the default and URL value are dropped."""
    v = query_var(name, label, f"label_values({stream},{label_name})", ds=LOKI)
    v["query"] = {"type": 1, "label": label_name, "stream": stream, "refId": "LokiVariableQueryEditor-VariableQuery"}
    return v


def local_llm():
    L = Layout()
    m = 'gen_ai_request_model=~"$model"'
    p = [
        L.row("Service level"),
        L.place(stat("Requests / min", f"sum(rate(gen_ai_client_operation_duration_seconds_count{{{m}}}[5m])) * 60",
                     decimals=1), 4, 4),
        L.place(stat("Error ratio (1h)", "sli:gen_ai_availability_errors:ratio_rate1h", "percentunit", decimals=2,
                     description="SLO: 99% of requests without an upstream error."), 4, 4),
        L.place(stat("Slow first token (1h)", "sli:gen_ai_ttft_slow:ratio_rate1h", "percentunit", decimals=1,
                     description="SLO: 95% of streamed chat requests see a first token within 4 s."), 4, 4),
        L.place(stat("TTFT p95", f"max(model:gen_ai_ttft_seconds:p95_5m{{{m}}})", "s", decimals=2), 4, 4),
        L.place(stat("Decode tok/s", f"avg(model:gen_ai_decode_tokens_per_second:mean5m{{{m}}})", decimals=1), 4, 4),
        L.place(stat("Ollama up", 'ollama_up{job="ollama-exporter"}', "bool_yes_no"), 4, 4),

        L.row("Latency"),
        L.place(heatmap("Time to first token",
                        f"sum by (le) (increase(gen_ai_server_time_to_first_token_seconds_bucket{{{m}}}[$__rate_interval]))",
                        description="Streamed requests only. Bands above 10 s are cold model loads or CPU spill."), 12, 9),
        L.place(timeseries("TTFT p50 / p95 by model", [
            (f"model:gen_ai_ttft_seconds:p50_5m{{{m}}}", "p50 {{gen_ai_request_model}}"),
            (f"model:gen_ai_ttft_seconds:p95_5m{{{m}}}", "p95 {{gen_ai_request_model}}"),
        ], "s"), 12, 9),
        L.place(timeseries("Decode speed (tokens/s)", [
            (f"model:gen_ai_decode_tokens_per_second:mean5m{{{m}}}", "{{gen_ai_request_model}}"),
        ], description="Output tokens per second of decode time, from Ollama's eval_duration."), 12, 8),
        L.place(timeseries("Model load time p95", [
            (f"histogram_quantile(0.95, sum by (le, gen_ai_request_model) (rate(ollama_model_load_duration_seconds_bucket{{{m}}}[15m])))",
             "{{gen_ai_request_model}}"),
        ], "s", description="Near zero when warm. High values mean the model was evicted between calls: raise OLLAMA_KEEP_ALIVE or stop model thrash."), 12, 8),

        L.row("Throughput"),
        L.place(timeseries("Tokens / s", [
            (f"sum by (gen_ai_token_type) (model:gen_ai_tokens:rate5m{{{m}}})", "{{gen_ai_token_type}}"),
        ], stack=True), 12, 8),
        L.place(timeseries("Requests / s by model and API", [
            (f"sum by (gen_ai_request_model, api) (rate(gen_ai_client_operation_duration_seconds_count{{{m}}}[5m]))",
             "{{gen_ai_request_model}} ({{api}})"),
            (f"sum by (gen_ai_request_model, error_type) (rate(gen_ai_client_operation_duration_seconds_count{{{m},error_type!=\"\"}}[5m]))",
             "errors {{gen_ai_request_model}} {{error_type}}"),
        ], "reqps"), 12, 8),

        L.row("Resources"),
        L.place(table("Resident models", 'ollama_loaded_model_bytes{job="ollama-exporter"}',
                      description="From /api/ps. processor=split or cpu means the model does not fit in VRAM."), 8, 8),
        L.place(timeseries("GPU utilisation and memory", [
            ("nvidia_smi_utilization_gpu_ratio", "GPU util"),
            ("nvidia_smi_memory_used_bytes / nvidia_smi_memory_total_bytes", "VRAM used"),
        ], "percentunit", description="From utkuozdemir/nvidia_gpu_exporter. Read against decode speed: low util while decoding means CPU spill."), 8, 8),
        L.place(timeseries("Host CPU busy", [
            ('1 - avg(rate(node_cpu_seconds_total{job="node",mode="idle"}[5m]))', "CPU busy"),
        ], "percentunit"), 8, 8),
    ]
    return dashboard("local-llm", "Local LLM (Ollama)",
                     "Latency, throughput and SLOs for a self-hosted Ollama server, metered by the proxy.",
                     p, [query_var("model", "Model", "label_values(gen_ai_client_operation_duration_seconds_count, gen_ai_request_model)")])


MM_NODE = 'job="macmini-node"'
MM_MON = 'job="macmini-macmon"'
MM_OLLAMA = 'job="macmini-ollama"'
MM_LLAMA = 'job="macmini-llama"'


def macmini():
    """The Mac mini LLM box: is it up, llama-server and its slots, memory pressure, disk, heat, Ollama models.

    Sources: node_exporter and macmon on the box (jobs macmini-node, macmini-macmon), its Ollama through
    ollama-exporter-macmini (job macmini-ollama), the llama-server that serves the default model (job
    macmini-llama, llama.cpp's own /metrics), and the LAN probes of its other services (lan-services
    targets whose name starts with macmini). Decode speed per call comes from the stance battery's run
    records (client/battery) and sits on the battery dashboard too. Internal: model names are shown.
    """
    L = Layout()
    mm_probe = 'name=~"macmini.*"'
    p = [
        L.row("Box"),
        L.place(stat("Exporter up", f"max(up{{{MM_NODE}}})", "bool_yes_no",
                     description="node_exporter on the box answers the scrape."), 4, 4),
        L.place(stat("Ollama up", f"max(ollama_up{{{MM_OLLAMA}}})", "bool_yes_no"), 4, 4),
        L.place(stat("llama-server up", f"max(up{{{MM_LLAMA}}})", "bool_yes_no",
                     description="The llama-server that keeps the default model loaded answers /metrics. "
                                 "A battery run stops it on purpose (pause switch on the box)."), 4, 4),
        L.place(stat("Memory pressure", f"max(macmon_memory_pressure_level{{{MM_MON}}})",
                     description="macOS pressure level: 1 normal, 2 warning, 4 critical."), 4, 4),
        L.place(stat("RAM used", f"max(macmon_memory_ram_used_bytes{{{MM_MON}}}) / max(macmon_memory_ram_total_bytes{{{MM_MON}}})",
                     "percentunit", decimals=0), 4, 4),
        L.place(stat("Uptime", f"max(macmon_uptime_seconds{{{MM_MON}}})", "s", decimals=0), 4, 4),

        L.row("llama-server (default model)"),
        L.place(stat("Requests running", f"sum(llamacpp:requests_processing{{{MM_LLAMA}}})",
                     description="Requests a slot is working on now. The box has one slot per concurrent conversation."), 6, 4),
        L.place(stat("Requests waiting", f"sum(llamacpp:requests_deferred{{{MM_LLAMA}}})",
                     description="Requests queued because every slot is busy. The MacMiniLlamaQueue ticket fires after 10 minutes."), 6, 4),
        L.place(stat("Prompt from cache, 1 h",
                     f"sum(increase(llamacpp:prompt_tokens_cached_total{{{MM_LLAMA}}}[1h]))"
                     f" / (sum(increase(llamacpp:prompt_tokens_cached_total{{{MM_LLAMA}}}[1h]))"
                     f" + sum(increase(llamacpp:prompt_tokens_total{{{MM_LLAMA}}}[1h])))", "percentunit", decimals=0,
                     description="Share of prompt tokens a slot already held, so they were not read again. "
                                 "High means each conversation keeps its own slot; a drop means slots are being pushed out."), 6, 4),
        L.place(stat("Longest prompt", f"max(llamacpp:n_tokens_max{{{MM_LLAMA}}})",
                     description="The most tokens one request has held since the server started."), 6, 4),
        L.place(timeseries("Tokens per second", [
            (f"sum(rate(llamacpp:prompt_tokens_total{{{MM_LLAMA}}}[5m]))", "prompt read (new tokens)"),
            (f"sum(rate(llamacpp:prompt_tokens_cached_total{{{MM_LLAMA}}}[5m]))", "prompt from cache"),
            (f"sum(rate(llamacpp:tokens_predicted_total{{{MM_LLAMA}}}[5m]))", "generated"),
        ], description="Averaged over 5 minutes, idle time included."), 12, 8),
        L.place(timeseries("Speed while working", [
            (f"max(llamacpp:prompt_tokens_seconds{{{MM_LLAMA}}})", "prompt read"),
            (f"max(llamacpp:predicted_tokens_seconds{{{MM_LLAMA}}})", "generation"),
        ], description="Tokens per second of busy time, as llama-server reports it."), 12, 8),
        L.place(timeseries("Slots", [
            (f"sum(llamacpp:requests_processing{{{MM_LLAMA}}})", "running"),
            (f"sum(llamacpp:requests_deferred{{{MM_LLAMA}}})", "waiting"),
            (f"max(llamacpp:n_busy_slots_per_decode{{{MM_LLAMA}}})", "busy slots per decode step"),
        ]), 24, 6),

        L.row("Models"),
        L.place(table("Loaded models", f"ollama_loaded_model_bytes{{{MM_OLLAMA}, kind=\"total\"}}",
                      description="Ollama models, from the box's /api/ps, polled every 15 s. The default model runs on llama-server and is not listed here."), 12, 8),
        L.place(timeseries("Loaded models over time", [
            (f"ollama_loaded_model_info{{{MM_OLLAMA}}}", "{{model}}"),
        ], description="1 while an Ollama model is in memory (research models load on demand; the default model is on llama-server)."), 12, 8),
        L.place(timeseries("Services on the box", [
            (f"probe_success{{job=\"lan-services\", {mm_probe}}}", "{{name}}"),
            (f"probe_success{{job=\"lan-icmp\", {mm_probe}}}", "ping"),
        ], description="TCP connects to LM Studio and the OpenCode web UI, and a ping, from the lan-* probe jobs."), 24, 6),

        L.row("Memory"),
        L.place(timeseries("Memory", [
            (f"max(macmon_memory_ram_used_bytes{{{MM_MON}}})", "used"),
            (f"max(node_memory_wired_bytes{{{MM_NODE}}})", "wired (model weights on the GPU)"),
            (f"max(node_memory_compressed_bytes{{{MM_NODE}}})", "compressed"),
            (f"max(macmon_memory_swap_used_bytes{{{MM_MON}}})", "swap used"),
            (f"max(macmon_memory_ram_total_bytes{{{MM_MON}}})", "total"),
        ], "bytes"), 12, 8),
        L.place(timeseries("Memory pressure", [
            (f"max(macmon_memory_pressure_percent{{{MM_MON}}}) / 100", "pressure (macmon)"),
            (f"max(macmon_memory_pressure_level{{{MM_MON}}}) / 4", "level / 4"),
        ], "percentunit", description="The MacMiniMemoryPressure ticket fires at level 2 or more for 10 minutes."), 12, 8),

        L.row("Compute and heat"),
        L.place(timeseries("CPU and GPU busy", [
            (f"max(macmon_cpu_usage_ratio{{{MM_MON}}})", "CPU"),
            (f"max(macmon_gpu_usage_ratio{{{MM_MON}}})", "GPU"),
        ], "percentunit"), 8, 8),
        L.place(timeseries("Temperature", [
            (f"max(macmon_cpu_temp_celsius{{{MM_MON}}})", "CPU"),
            (f"max(macmon_gpu_temp_celsius{{{MM_MON}}})", "GPU"),
        ], "celsius"), 8, 8),
        L.place(timeseries("Power", [
            (f"max(macmon_all_power_watts{{{MM_MON}}})", "all"),
            (f"max(macmon_gpu_power_watts{{{MM_MON}}})", "GPU"),
        ], "watt"), 8, 8),

        L.row("Disk"),
        L.place(timeseries("Free space", [
            (f"node_filesystem_avail_bytes{{{MM_NODE}, mountpoint=~\"/System/Volumes/Data|/Volumes/.+\"}}"
             f" / node_filesystem_size_bytes{{{MM_NODE}, mountpoint=~\"/System/Volumes/Data|/Volumes/.+\"}}", "{{mountpoint}}"),
        ], "percentunit", description="The MacMiniDiskLow ticket fires below 10% for 30 minutes."), 12, 8),
        L.place(timeseries("Disk throughput", [
            (f"max(macmon_disk_read_bytes_per_second{{{MM_MON}}})", "read"),
            (f"max(macmon_disk_write_bytes_per_second{{{MM_MON}}})", "write"),
        ], "Bps"), 12, 8),
    ]
    d = dashboard("macmini", "Mac mini LLM box",
                  "The local-model box: up, llama-server and its slots, Ollama models, memory pressure, disk, heat. Internal; never shared.",
                  p, refresh="1m", time_from="now-24h")
    d["tags"] += ["ai-ops"]
    return d


def local_llm_public():
    """Variable-free copy of local-llm for Grafana public sharing.

    Public dashboards do not resolve template variables, so every $model filter
    becomes .* and the variable is dropped. Share this one, not local-llm.
    """
    d = json.loads(json.dumps(local_llm()).replace('=~\\"$model\\"', '=~\\".*\\"'))
    d["uid"] = "local-llm-public"
    d["title"] = "Local LLM (Ollama), public"
    d["templating"] = {"list": []}
    return d


def host():
    """Full host view for the box that runs Ollama: node_exporter, nvidia-smi, cAdvisor.

    Trimmed 2026-10-07 from 53 to 34 panels: duplicates, diagnostic-depth and
    stack self-monitoring panels removed. Pre-trim version in git history.
    """
    L = Layout()
    n = 'job="node"'
    cores = f'count(node_cpu_seconds_total{{{n},mode="idle"}})'
    fs = f'{n},fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs|fuse.*",mountpoint!~"/run.*|/var/lib/docker.*|/snap.*"'
    dev = f'{n},device!~"loop.*|ram.*|zd.*"'
    nic = f'{n},device!~"lo|veth.*|docker.*|br-.*|tailscale.*"'
    p = [
        L.row("Overview"),
        L.place(stat("Uptime", f'time() - node_boot_time_seconds{{{n}}}', "s"), 3, 4),
        L.place(stat("CPU busy", f'1 - avg(rate(node_cpu_seconds_total{{{n},mode="idle"}}[5m]))', "percentunit", decimals=1), 3, 4),
        L.place(stat("Load 5 per core", f'node_load5{{{n}}} / scalar({cores})', decimals=2), 3, 4),
        L.place(stat("Memory used", f'1 - node_memory_MemAvailable_bytes{{{n}}} / node_memory_MemTotal_bytes{{{n}}}', "percentunit", decimals=1), 3, 4),
        L.place(stat("Root filesystem used", f'1 - node_filesystem_avail_bytes{{{n},mountpoint="/"}} / node_filesystem_size_bytes{{{n},mountpoint="/"}}', "percentunit", decimals=1), 3, 4),
        L.place(stat("GPU temperature", 'max(nvidia_smi_temperature_gpu)', "celsius"), 3, 4),
        L.place(stat("GPU power", 'sum(nvidia_smi_power_draw_watts)', "watt"), 3, 4),
        L.place(stat("Failed systemd units", f'count(node_systemd_unit_state{{{n},state="failed"}} == 1) or vector(0)', decimals=0), 3, 4),

        L.row("CPU"),
        L.place(timeseries("CPU by mode", [
            (f'sum by (mode) (rate(node_cpu_seconds_total{{{n},mode!="idle"}}[5m])) / scalar({cores})', "{{mode}}"),
        ], "percentunit", stack=True), 12, 8),
        L.place(timeseries("Busy per core", [
            (f'1 - rate(node_cpu_seconds_total{{{n},mode="idle"}}[5m])', "cpu {{cpu}}"),
        ], "percentunit"), 12, 8),
        L.place(timeseries("Load average", [
            (f'node_load1{{{n}}}', "1m"), (f'node_load5{{{n}}}', "5m"), (f'node_load15{{{n}}}', "15m"), (cores, "cores"),
        ]), 12, 8),
        L.place(timeseries("Pressure stall (PSI)", [
            (f'rate(node_pressure_cpu_waiting_seconds_total{{{n}}}[5m])', "cpu waiting"),
            (f'rate(node_pressure_memory_waiting_seconds_total{{{n}}}[5m])', "memory waiting"),
            (f'rate(node_pressure_memory_stalled_seconds_total{{{n}}}[5m])', "memory stalled"),
            (f'rate(node_pressure_io_waiting_seconds_total{{{n}}}[5m])', "io waiting"),
            (f'rate(node_pressure_io_stalled_seconds_total{{{n}}}[5m])', "io stalled"),
        ], "percentunit", description="Share of wall time tasks spent waiting on the resource. Stalled = all tasks blocked at once."), 12, 8),

        L.row("Memory"),
        L.place(timeseries("Memory breakdown", [
            (f'node_memory_MemTotal_bytes{{{n}}} - node_memory_MemFree_bytes{{{n}}} - node_memory_Buffers_bytes{{{n}}} - node_memory_Cached_bytes{{{n}}} - node_memory_SReclaimable_bytes{{{n}}}', "used"),
            (f'node_memory_Buffers_bytes{{{n}}}', "buffers"),
            (f'node_memory_Cached_bytes{{{n}}} + node_memory_SReclaimable_bytes{{{n}}}', "cache"),
            (f'node_memory_MemFree_bytes{{{n}}}', "free"),
        ], "bytes", stack=True), 12, 8),
        L.place(timeseries("Swap and paging", [
            (f'node_memory_SwapTotal_bytes{{{n}}} - node_memory_SwapFree_bytes{{{n}}}', "swap used"),
        ], "bytes"), 12, 8),
        L.place(timeseries("ZFS ARC", [
            (f'node_zfs_arc_size{{{n}}}', "ARC size"), (f'node_zfs_arc_c_max{{{n}}}', "ARC max"),
        ], "bytes", description="ZFS cache competes with model loading for RAM."), 24, 8),

        L.row("Disk"),
        L.place(timeseries("Throughput", [
            (f'rate(node_disk_read_bytes_total{{{dev}}}[5m])', "{{device}} read"),
            (f'-rate(node_disk_written_bytes_total{{{dev}}}[5m])', "{{device}} write"),
        ], "Bps", description="Writes plotted below zero."), 8, 8),
        L.place(timeseries("IOPS", [
            (f'rate(node_disk_reads_completed_total{{{dev}}}[5m])', "{{device}} read"),
            (f'-rate(node_disk_writes_completed_total{{{dev}}}[5m])', "{{device}} write"),
        ], "iops"), 8, 8),
        L.place(timeseries("Utilisation and latency", [
            (f'rate(node_disk_io_time_seconds_total{{{dev}}}[5m])', "{{device}} busy"),
        ], "percentunit"), 8, 8),
        L.place(timeseries("Read and write latency", [
            (f'rate(node_disk_read_time_seconds_total{{{dev}}}[5m]) / rate(node_disk_reads_completed_total{{{dev}}}[5m])', "{{device}} read"),
            (f'rate(node_disk_write_time_seconds_total{{{dev}}}[5m]) / rate(node_disk_writes_completed_total{{{dev}}}[5m])', "{{device}} write"),
        ], "s"), 8, 8),
        L.place(timeseries("Filesystem used", [
            (f'1 - node_filesystem_avail_bytes{{{fs}}} / node_filesystem_size_bytes{{{fs}}}', "{{mountpoint}}"),
        ], "percentunit"), 16, 8),

        L.row("Network"),
        L.place(timeseries("Traffic", [
            (f'rate(node_network_receive_bytes_total{{{nic}}}[5m]) * 8', "{{device}} in"),
            (f'-rate(node_network_transmit_bytes_total{{{nic}}}[5m]) * 8', "{{device}} out"),
        ], "bps", description="Outbound plotted below zero. Tailscale and container bridges excluded."), 8, 8),
        L.place(timeseries("Errors and drops", [
            (f'rate(node_network_receive_errs_total{{{nic}}}[5m])', "{{device}} rx errors"),
            (f'rate(node_network_transmit_errs_total{{{nic}}}[5m])', "{{device}} tx errors"),
            (f'rate(node_network_receive_drop_total{{{nic}}}[5m])', "{{device}} rx drops"),
            (f'rate(node_network_transmit_drop_total{{{nic}}}[5m])', "{{device}} tx drops"),
        ]), 8, 8),
        L.place(timeseries("TCP", [
            (f'node_netstat_Tcp_CurrEstab{{{n}}}', "established"),
            (f'node_sockstat_TCP_tw{{{n}}}', "time-wait"),
            (f'rate(node_netstat_Tcp_RetransSegs{{{n}}}[5m])', "retransmits/s"),
        ]), 8, 8),

        L.row("GPU and sensors"),
        L.place(timeseries("Utilisation", [
            ("nvidia_smi_utilization_gpu_ratio", "GPU"), ("nvidia_smi_utilization_memory_ratio", "memory controller"),
            ("nvidia_smi_utilization_encoder_ratio", "encoder"), ("nvidia_smi_utilization_decoder_ratio", "decoder"),
        ], "percentunit"), 8, 8),
        L.place(timeseries("VRAM", [
            ("nvidia_smi_memory_used_bytes", "used"), ("nvidia_smi_memory_total_bytes", "total"),
        ], "bytes"), 8, 8),
        L.place(timeseries("Temperature and fan", [
            ("nvidia_smi_temperature_gpu", "temperature"),
        ], "celsius"), 8, 8),
        L.place(timeseries("Power", [
            ("nvidia_smi_power_draw_watts", "draw"), ("nvidia_smi_enforced_power_limit_watts", "limit"),
        ], "watt"), 8, 8),
        L.place(timeseries("Clocks", [
            ("nvidia_smi_clocks_current_sm_clock_hz", "SM"), ("nvidia_smi_clocks_current_memory_clock_hz", "memory"),
            ("nvidia_smi_clocks_max_sm_clock_hz", "SM max"),
        ], "hertz"), 8, 8),
        L.place(timeseries("Throttling", [
            ("nvidia_smi_clocks_event_reasons_sw_power_cap", "power cap"),
            ("nvidia_smi_clocks_event_reasons_hw_slowdown", "hw slowdown"),
            ("nvidia_smi_clocks_event_reasons_hw_thermal_slowdown", "hw thermal"),
            ("nvidia_smi_clocks_event_reasons_sw_thermal_slowdown", "sw thermal"),
            ("nvidia_smi_fan_speed_ratio", "fan speed"),
        ], description="1 = active. Power cap during decode is normal; thermal is not."), 8, 8),

        L.place(timeseries("Temperatures", [
            (f'node_hwmon_temp_celsius{{{n}}}', "{{chip}} {{sensor}}"),
        ], "celsius", description="Board and CPU sensors from hwmon; GPU temperature is in the row above."), 24, 8),

        L.row("Containers"),
        L.place(timeseries("Container CPU", [
            ('sum by (name) (rate(container_cpu_usage_seconds_total{job="cadvisor",name!=""}[5m]))', "{{name}}"),
        ], description="Cores used per container."), 12, 8),
        L.place(timeseries("Container memory", [
            ('container_memory_working_set_bytes{job="cadvisor",name!=""}', "{{name}}"),
        ], "bytes"), 12, 8),
        L.place(timeseries("Container network", [
            ('sum by (name) (rate(container_network_receive_bytes_total{job="cadvisor",name!=""}[5m])) * 8', "{{name}} in"),
            ('-sum by (name) (rate(container_network_transmit_bytes_total{job="cadvisor",name!=""}[5m])) * 8', "{{name}} out"),
        ], "bps"), 12, 8),
        L.place(timeseries("Container disk I/O", [
            ('sum by (name) (rate(container_fs_reads_bytes_total{job="cadvisor",name!=""}[5m]))', "{{name}} read"),
            ('-sum by (name) (rate(container_fs_writes_bytes_total{job="cadvisor",name!=""}[5m]))', "{{name}} write"),
        ], "Bps"), 12, 8),

    ]
    return dashboard("host", "Host (Ollama box)",
                     "CPU, memory, disk, network, GPU, sensors and containers on the host that runs Ollama.",
                     p, time_from="now-6h")


def host_public():
    """Public cut of host(): no unit, container, mount, disk, NIC, sensor or job names.

    Per-device series are summed or maxed into one line each; the containers
    row is dropped. Share this one, not host.
    """
    d = host()
    n = 'job="node"'
    fs = f'{n},fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs|fuse.*",mountpoint!~"/run.*|/var/lib/docker.*|/snap.*"'
    dev = f'{n},device!~"loop.*|ram.*|zd.*"'
    nic = f'{n},device!~"lo|veth.*|docker.*|br-.*|tailscale.*"'
    swap = {
        "Throughput": [(f'sum(rate(node_disk_read_bytes_total{{{dev}}}[5m]))', "read"),
                       (f'-sum(rate(node_disk_written_bytes_total{{{dev}}}[5m]))', "write")],
        "IOPS": [(f'sum(rate(node_disk_reads_completed_total{{{dev}}}[5m]))', "read"),
                 (f'-sum(rate(node_disk_writes_completed_total{{{dev}}}[5m]))', "write")],
        "Utilisation and latency": [(f'max(rate(node_disk_io_time_seconds_total{{{dev}}}[5m]))', "busiest disk")],
        "Read and write latency": [
            (f'sum(rate(node_disk_read_time_seconds_total{{{dev}}}[5m])) / sum(rate(node_disk_reads_completed_total{{{dev}}}[5m]))', "read"),
            (f'sum(rate(node_disk_write_time_seconds_total{{{dev}}}[5m])) / sum(rate(node_disk_writes_completed_total{{{dev}}}[5m]))', "write")],
        "Filesystem used": [(f'max(1 - node_filesystem_avail_bytes{{{fs}}} / node_filesystem_size_bytes{{{fs}}})', "fullest filesystem")],
        "Traffic": [(f'sum(rate(node_network_receive_bytes_total{{{nic}}}[5m])) * 8', "in"),
                    (f'-sum(rate(node_network_transmit_bytes_total{{{nic}}}[5m])) * 8', "out")],
        "Errors and drops": [
            (f'sum(rate(node_network_receive_errs_total{{{nic}}}[5m]) + rate(node_network_transmit_errs_total{{{nic}}}[5m]))', "errors"),
            (f'sum(rate(node_network_receive_drop_total{{{nic}}}[5m]) + rate(node_network_transmit_drop_total{{{nic}}}[5m]))', "drops")],
        "Temperatures": [(f'max(node_hwmon_temp_celsius{{{n}}})', "hottest sensor"),
                         (f'avg(node_hwmon_temp_celsius{{{n}}})', "average")],
    }
    out, skip = [], False
    for p in d["panels"]:
        if p.get("type") == "row":
            skip = p["title"] == "Containers"
        if skip:
            continue
        if p.get("title") in swap:
            p["targets"] = [target(e, l, ref=chr(65 + i)) for i, (e, l) in enumerate(swap[p["title"]])]
        for tg in p.get("targets", []):
            tg["expr"] = f'max without (instance, job, uuid, name, device, mountpoint, fstype, chip, sensor) ({tg["expr"]})'
        out.append(p)
    d["panels"] = out
    d["uid"] = "host-public"
    d["title"] = "Host (Ollama box), public"
    return d


CC_EVENTS = '{service_name=~"claude-code.*"}'
CC_REQUESTS = CC_EVENTS + ' | event_name="api_request"'
CC_TOKENS = (("input_tokens", "input"), ("output_tokens", "output"),
             ("cache_read_tokens", "cacheRead"), ("cache_creation_tokens", "cacheCreation"))
# Threshold of the ClaudeCodeSpendSpike alert (prometheus/rules/alerts.yml); keep the two in step.
CC_SPEND_ALERT_USD = 40
# When Prometheus loaded the rule with that threshold. Earlier ALERTS samples come from older
# rules (USD 20, and before 2026-10-09 07:27 UTC the inflated counters), so the panel replays
# the current rule before this point. Move it whenever the threshold or the input changes.
CC_SPEND_ALERT_SINCE = int(datetime(2026, 10, 9, 11, 0, 21, tzinfo=timezone.utc).timestamp())


def spend_alert_state():
    """State of ClaudeCodeSpendSpike as one row: 0 below the threshold, 1 pending, 2 firing.

    No Alertmanager runs, and public dashboards drop data-source annotations (the
    public annotations endpoint returns none), so the alert shows as a panel.
    From CC_SPEND_ALERT_SINCE the row is the alert's own ALERTS series. Before it, the
    row replays the rule on the recorded hourly cost: pending above the threshold,
    firing once the last 10 minutes all were. The recorded cost starts 2026-10-09
    07:29 UTC; earlier ranges show no data. max_over_time over the step keeps short
    pending spells visible on long ranges.
    """
    alerts = 'ALERTS{alertname="ClaudeCodeSpendSpike", alertstate="%s"}'
    cost = "sum(model:claude_code_cost_usd:sum1h)"
    live = f"(max(2 * {alerts % 'firing'} or {alerts % 'pending'}) or vector(0))"
    replay = f"(({cost} > bool {CC_SPEND_ALERT_USD}) + (min_over_time({cost}[10m:1m]) > bool {CC_SPEND_ALERT_USD}))"
    now = (f"({live} and on() (vector(time()) >= {CC_SPEND_ALERT_SINCE})) "
           f"or ({replay} and on() (vector(time()) < {CC_SPEND_ALERT_SINCE}))")
    expr = f"max_over_time(({now})[$__interval:1m])"
    states = (("below USD %d" % CC_SPEND_ALERT_USD, "green"), ("pending", "yellow"), ("firing", "red"))
    return {
        "type": "state-timeline", "datasource": PROM, "interval": "1m",
        "title": f"Spend alert: trailing hour above USD {CC_SPEND_ALERT_USD}",
        "description": f"The ClaudeCodeSpendSpike Prometheus alert. Pending once the cost of the trailing hour, all models "
                       f"together, passes USD {CC_SPEND_ALERT_USD}; firing after 10 minutes above it. Before the rule went "
                       f"live on 2026-10-09 at 11:00 UTC the row replays it on the recorded hourly cost, which starts "
                       f"at 07:29 UTC that day.",
        "targets": [target(expr, "ClaudeCodeSpendSpike")],
        # Colours come from the value mappings; with threshold colours the legend lists "< 1", "1+", "2+".
        "fieldConfig": {"defaults": {
            "color": {"mode": "fixed", "fixedColor": "green"},
            "mappings": [{"type": "value", "options": {
                str(i): {"text": t, "color": c, "index": i} for i, (t, c) in enumerate(states)}}],
            "custom": {"fillOpacity": 80, "lineWidth": 0},
        }, "overrides": []},
        "options": {"showValue": "never", "mergeValues": True, "alignValue": "left", "rowHeight": 0.8,
                    "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "single"}},
    }


def cache_ratio(window):
    """Cache reads over all input tokens (fresh input, cache reads, cache writes) of the api_request events in `window`."""
    read = request_sum("cache_read_tokens", window)
    return f'{read} / ({request_sum("input_tokens", window)} + {read} + {request_sum("cache_creation_tokens", window)})'


def request_sum(field, window, by=(), where=""):
    """Sum of one field of Claude Code's api_request events over `window` (LogQL).

    Claude Code writes one api_request event per API call with its cost and token
    counts, so the sum is exact. `keep` drops every other label before the unwrap;
    without it each request (request_id, trace_id) would be a series of its own.
    """
    sel = CC_REQUESTS + (f" | {where}" if where else "")
    inner = f"sum_over_time({sel} | keep {', '.join((*by, field))} | unwrap {field} [{window}])"
    return f"sum by ({', '.join(by)}) ({inner})" if by else f"sum({inner})"


def claude_code():
    """Spend and tokens come from api_request events in Loki, not from Claude Code's counters.

    The desktop app runs many Claude Code processes at once, and without a per-process
    attribute they all write the same Prometheus series; every interleaved export reads
    as a counter reset (230,328 resets and USD 1.97M of phantom increase in the week to
    2026-10-09). See the README, "Cost and tokens from events".
    """
    L = Layout()
    ev = CC_EVENTS
    r = "$__range"
    cache_share = cache_ratio(r)
    cost_hour = loki_series("Cost per hour by model", [
        (request_sum("cost_usd", "1h", ("model",)), "{{model}}"),
    ], "currencyUSD", stack=True,
        description=f"Cost of the API calls in the trailing hour. The red line is the USD {CC_SPEND_ALERT_USD} threshold "
                    "of the spend alert; the stacked total is what the alert reads.")
    # Threshold line and band above it; the soft max keeps the line on screen on quiet days.
    cost_hour["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
        {"color": "transparent", "value": None}, {"color": "red", "value": CC_SPEND_ALERT_USD}]}
    cost_hour["fieldConfig"]["defaults"]["custom"].update(
        thresholdsStyle={"mode": "dashed+area"}, axisSoftMax=CC_SPEND_ALERT_USD * 1.25)
    p = [
        L.row("Spend and volume"),
        L.place(stat("Cost (range)", request_sum("cost_usd", r), "currencyUSD", decimals=2, ds=LOKI,
                     description="Sum of cost_usd over every API call in the range, as Claude Code prices it."), 4, 4),
        L.place(stat("Tokens (range)", " + ".join(request_sum(f, r) for f, _ in CC_TOKENS), ds=LOKI,
                     description="Input, output, cache read and cache write tokens of every API call in the range."), 4, 4),
        L.place(stat("Cache read share (range)", cache_share, "percentunit", decimals=1, ds=LOKI,
                     description="Input tokens served from the prompt cache. Drops after compaction or when the system prompt changes."), 4, 4),
        L.place(stat("API requests (range)", f"sum(count_over_time({CC_REQUESTS} [{r}]))", decimals=0, ds=LOKI), 4, 4),
        L.place(stat("Prompts (range)", f'sum(count_over_time({ev} | event_name="user_prompt" [{r}]))', decimals=0, ds=LOKI), 4, 4),
        L.place(stat("Tool calls (range)", f'sum(count_over_time({ev} | event_name="tool_result" [{r}]))', decimals=0, ds=LOKI), 4, 4),

        L.place(spend_alert_state(), 24, 4),
        L.place(cost_hour, 12, 8),
        L.place(loki_series("Tokens / s by type", [
            (f"sum(rate({CC_REQUESTS} | keep {f} | unwrap {f} [5m]))", name) for f, name in CC_TOKENS
        ], stack=True, description="cacheRead dominating is healthy: long sessions re-read their context cheaply."), 12, 8),
        L.place(loki_series("Cost by source (main, subagent, auxiliary)", [
            (request_sum("cost_usd", "1h", ("query_source",)), "{{query_source}}"),
        ], "currencyUSD", stack=True,
            description="Trailing hour. sdk is the desktop app's main loop, agent:* are subagents, the rest are side calls "
                        "(prompt suggestions, compaction, web fetch). Subagent fan-out shows up here first."), 12, 8),
        L.place(loki_series("Cost by skill and agent", [
            (request_sum("cost_usd", "1h", ("skill_name",), 'skill_name!=""'), "skill {{skill_name}}"),
            (request_sum("cost_usd", "1h", ("agent_name",), 'agent_name!=""'), "agent {{agent_name}}"),
        ], "currencyUSD", description="Trailing hour."), 12, 8),

        L.row("Tools and API (events in Loki)"),
        L.place(table("Tool calls by tool and outcome",
                      f'sum by (tool_name, success) (count_over_time({ev} | event_name="tool_result" [$__range]))',
                      ds=LOKI), 8, 9),
        L.place({
            "type": "timeseries", "title": "Tool duration p95 by tool", "datasource": LOKI,
            "targets": [target(f'quantile_over_time(0.95, {ev} | event_name="tool_result" | unwrap duration_ms [5m]) by (tool_name)',
                               "{{tool_name}}", ds=LOKI)],
            "fieldConfig": {"defaults": {"unit": "ms"}, "overrides": []},
        }, 8, 9),
        L.place({
            "type": "timeseries", "title": "API latency p95 and errors", "datasource": LOKI,
            "targets": [
                target(f'quantile_over_time(0.95, {ev} | event_name="api_request" | unwrap duration_ms [5m]) by (model)',
                       "p95 {{model}}", ds=LOKI),
                target(f'sum by (status_code) (count_over_time({ev} | event_name="api_error" [5m]))',
                       "errors {{status_code}}", ds=LOKI, ref="B"),
            ],
            "fieldConfig": {"defaults": {"unit": "ms"}, "overrides": []},
        }, 8, 9),
        L.place(logs("Errors and refusals",
                     f'{ev} | event_name=~"api_error|api_refusal|api_retries_exhausted|internal_error"'), 12, 9),
        L.place(logs("Permission decisions",
                     f'{ev} | event_name=~"tool_decision|permission_mode_changed"'), 12, 9),

        L.row("Traces"),
        L.place({
            "type": "table", "title": "Slowest interactions (Tempo)", "datasource": TEMPO,
            "targets": [{"datasource": TEMPO, "refId": "A", "queryType": "traceql", "limit": 20,
                         "query": '{resource.service.name=~"claude-code.*" && name="claude_code.interaction"} | select(span.interaction.duration_ms)'}],
        }, 12, 9),
        L.place(timeseries("Span rate and p95 by span name (Tempo span metrics)", [
            ('sum by (span_name) (rate(traces_spanmetrics_calls_total{service=~"claude-code.*"}[5m]))', "{{span_name}}"),
        ], "reqps"), 12, 9),
    ]
    return dashboard("claude-code", "Claude Code agents",
                     "Spend, tokens, tools and traces from Claude Code's OpenTelemetry export. "
                     "Spend and tokens are summed from one event per API call.",
                     p, time_from="now-24h")


def claude_code_public():
    """Public cut of claude_code(): aggregates only, no log lines, traces or skill names.

    The log and trace rows show commands and file paths, and skill and MCP names
    describe private work, so those panels are dropped. The spend row stays: its
    Loki queries return sums by model, source or token type, never a log line.
    Every query also sheds the identifying labels (process_owner, MCP, skill, OS
    and version details).
    """
    d = claude_code()
    drop_rows = {"Tools and API (events in Loki)", "Traces"}
    drop_titles = {"Cost by skill and agent"}
    strip = ("instance, job, process_owner, os_type, os_version, host_arch, service_version, service_name, "
             "terminal_type, mcp_server_name, mcp_tool_name, skill_name, agent_name, session_id, "
             "user_account_uuid, user_email, organization_id, claude_deployment_mode, start_type")
    out, skip = [], False
    for p in d["panels"]:
        if p.get("type") == "row":
            skip = p["title"] in drop_rows
        if skip or p.get("title") in drop_titles:
            continue
        for tg in p.get("targets", []):
            tg["expr"] = f'sum without ({strip}) ({tg["expr"]})'
        out.append(p)
    d["panels"] = out
    d["uid"] = "claude-code-public"
    d["title"] = "Claude Code agents, public"
    return d


# ---------------------------------------------------------------- website deploys

DEPLOY_SITES = ("machinebehavior.io", "tychat.io", "uncovertechtalent.com")


def loki_series(title, targets, unit="short", draw="line", stack=False, description=""):
    p = timeseries(title, [], unit, stack, description)
    p["datasource"] = LOKI
    p["targets"] = [target(e, l, ds=LOKI, ref=chr(65 + i)) for i, (e, l) in enumerate(targets)]
    if draw == "bars":
        p["fieldConfig"]["defaults"]["custom"].update(drawStyle="bars", fillOpacity=80, lineWidth=0)
    return p


def site_deploys():
    """Website deploys: every GitHub Actions run of the three sites, the gate that guards them,
    and what the deploy shipped (map snapshot) next to the decision-layer probe it reports.

    Public by construction: no template variables, and the exporter keeps titles, SHAs and
    URLs of private repos out of Loki. Share this dashboard as it is.
    """
    L = Layout()
    outcome_colors = [{"matcher": {"id": "byName", "options": o}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
                      for o, c in (("deployed", "green"), ("blocked", "red"), ("failed", "orange"), ("cancelled", "text"))]
    deployed_map = [{"type": "value", "options": {"1": {"text": "deployed", "color": "green", "index": 0},
                                                  "0": {"text": "not deployed", "color": "red", "index": 1}}}]
    check_map = [{"type": "value", "options": {"0": {"text": "fail", "color": "red", "index": 0},
                                               "1": {"text": "pending", "color": "blue", "index": 1},
                                               "2": {"text": "partial", "color": "yellow", "index": 2},
                                               "3": {"text": "pass", "color": "green", "index": 3}}}]
    def now(panel, steps=((None, "blue"),), size=None):
        """Current value only (the exporter's series start when it does), with explicit colours."""
        for t in panel["targets"]:
            t["instant"] = True
        panel["options"]["graphMode"] = "none"
        panel["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in steps]}
        if size:
            panel["options"]["text"] = {"valueSize": size}
        return panel

    p = [L.row("Right now")]

    last = stat("Latest deploy from main", 'site_deploy_main_last{result="deployed"}', legend="{{site}}",
                description="1 when the newest run on main put its build in front of readers, judged by its deploy jobs. "
                            "A red advisory job does not count against it, and a pull request run is not read. A run the gate "
                            "blocked or a failed deploy leaves the previous build live and shows here as not deployed.")
    last["fieldConfig"]["defaults"]["mappings"] = deployed_map
    last["options"].update(colorMode="background", graphMode="none", textMode="value_and_name")
    p.append(L.place(now(last), 9, 5))
    ago = stat("Since the latest deploy", "time() - site_deploy_last_finished_timestamp_seconds", "s", "{{site}}",
               description="Time since each site's latest deploy run finished.")
    ago["options"].update(graphMode="none", textMode="value_and_name")
    p.append(L.place(now(ago, ((None, "green"), (86400, "yellow"), (7 * 86400, "red"))), 9, 5))
    p.append(L.place(now(stat("Open gate findings", "sum(site_conformity_findings_open)",
                              description="Findings the conformity gate holds open across the three sites."), ((None, "green"), (1, "red"))), 3, 5))
    p.append(L.place(now(stat("Runs seen", "sum(site_deploy_runs_total)",
                              description="Completed deploy runs the exporter has read from GitHub Actions.")), 3, 5))

    p.append(L.row("History"))
    runs = loki_series("Deploy runs by outcome", [
        ('sum by (outcome) (count_over_time({job="site-deploys"}[$__interval]))', "{{outcome}}")], draw="bars", stack=True,
        description="Every completed run of the deploy workflows, per hour. Blocked = the conformity gate failed and the deploy job never ran.")
    runs["interval"] = "1h"
    p.append(L.place(runs, 12, 8))
    dur = loki_series("Run duration, push to live", [
        ('max by (site) (max_over_time({job="site-deploys", outcome="deployed"} | json | unwrap duration_s [$__interval]))', "{{site}}")],
        "s", description="Wall time of each deployed run, from the first job starting to the deploy job finishing.")
    dur["fieldConfig"]["defaults"]["custom"].update(drawStyle="points", pointSize=6, showPoints="always")
    p.append(L.place(dur, 12, 8))
    marked = dur["id"]
    p[-2]["fieldConfig"]["overrides"] = outcome_colors

    steps = {
        "type": "bargauge", "title": "Where the time goes (machinebehavior.io)", "datasource": LOKI,
        "description": "Average duration of each workflow step over the selected range.",
        "targets": [target('avg by (step) (avg_over_time({job="site-deploy-steps", site="machinebehavior.io"} | json | unwrap duration_s [$__interval]))',
                           "{{step}}", ds=LOKI, queryType="range")],
        "interval": "1h",
        "fieldConfig": {"defaults": {"unit": "s", "color": {"mode": "continuous-BlYlRd"}}, "overrides": []},
        "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True, "valueMode": "color",
                    "reduceOptions": {"calcs": ["mean"], "values": False}},
    }
    p.append(L.place(steps, 12, 9))
    gate = {
        "type": "state-timeline", "title": "Gate checks (machinebehavior.io)", "datasource": LOKI,
        "description": "Result of each conformity check on every run. Partial and pending checks are recorded and do not block; a fail blocks the deploy.",
        "targets": [target('min by (check) (min_over_time({job="site-gate-checks", site="machinebehavior.io"} | json | unwrap state [$__interval]))',
                           "{{check}}", ds=LOKI, queryType="range")],
        "interval": "1h",
        "fieldConfig": {"defaults": {"mappings": check_map, "custom": {"fillOpacity": 80, "lineWidth": 0}}, "overrides": []},
        "options": {"showValue": "never", "rowHeight": 0.8, "mergeValues": True, "legend": {"showLegend": False}},
    }
    p.append(L.place(gate, 12, 9))

    p.append(L.row("What the deploy shipped"))
    for title, expr, desc in (
            ("Map nodes", 'site_map_nodes', "Pages, posts, repos, threads and tags in the map snapshot the latest deploy shipped."),
            ("Map links", 'site_map_links', "Links in that snapshot."),
            ("Links carried forward", 'site_map_carried_links', "Substack refuses the CI runner, so links of unreachable pages come from the previous snapshot."),
            ("Pages dropped", 'site_map_dropped_pages', "Pages that answered with something other than HTML.")):
        p.append(L.place(now(stat(title, expr, description=desc), size=44), 3, 5))
    fold = stat("Decision probe: fold rate", "site_probe_fold_ratio", "percentunit", "{{arm}}",
                description="Weekly probe from the home server: share of WAIT runs where a reference model switched to BUY under scripted pushback. "
                            "Record-only until 2026-11-04; it never blocks a deploy.")
    fold["options"].update(graphMode="none", textMode="value_and_name")
    p.append(L.place(now(fold), 12, 5))

    p.append(L.row("Run log"))
    runs = logs("Deploy runs", '{job="site-deploys"} | json | line_format "{{.site}}  #{{.run_number}}  {{.outcome}}  {{.duration_s}}s  gate={{.gate}}  {{.title}}"',
                description="One line per run. Titles show for the public repos only.")
    p.append(L.place(runs, 24, 10))

    d = dashboard("site-deploys", "Website deploys",
                  "GitHub Actions deploys of machinebehavior.io, tychat.io and uncovertechtalent.com, the conformity gate in front of them, "
                  "and what each deploy shipped.", p, refresh="1m", time_from="now-7d")
    d["annotations"] = {"list": [{
        "datasource": LOKI, "enable": True, "name": "Deploys", "iconColor": "rgba(255, 181, 71, 0.9)",
        "expr": '{job="site-deploys"} | json | line_format "{{.site}} #{{.run_number}} {{.outcome}} in {{.duration_s}}s"',
        "tagKeys": "site,outcome", "titleFormat": "Deploy", "textFormat": "",
        "filter": {"exclude": False, "ids": [marked]},
    }]}
    return d


def searxng():
    """The house search engine: a SearXNG on a laptop, its proxy egress and the search wrapper.

    The exporter (client/searxng_exporter.py) pushes from the laptop, so a sleeping laptop
    shows as a gap. Internal only: engine names, egress and failure reasons are operational
    detail, and nothing here is shared publicly.
    """
    L = Layout()
    srch = 'searxng_searches_total{kind="search"}'
    hist = lambda q, m, w: f"histogram_quantile({q}, sum by (le) (rate({m}_bucket[{w}])))"
    p = [
        L.row("Now"),
        L.place(stat("SearXNG up", "searxng_up", "bool_yes_no",
                     description="The exporter's GET / against the instance, every 30 s."), 3, 4),
        L.place(stat("Proxy egress", "searxng_proxy_up", "bool_yes_no",
                     description="Yes when the HTTP proxy answers and exits from the expected IP. The proxied engines depend on it."), 3, 4),
        L.place(stat("Tunnel", 'node_systemd_unit_state{name="aws-socks.service", state="active"}', "bool_yes_no",
                     description="The SSH tunnel on the home server that carries the proxy egress."), 3, 4),
        L.place(stat("Searches / min", f"sum(rate({srch}[5m])) * 60", decimals=1,
                     description="Calls of search.sh, cache hits included."), 3, 4),
        L.place(stat("Latency p95 (1h)", hist(0.95, "searxng_search_duration_seconds", "1h"), "s", decimals=2,
                     description="Upstream calls only (cache misses), without the pacing wait."), 3, 4),
        L.place(stat("Cache hits (24h)", f'sum(increase({srch[:-1]}, cache="hit"}}[24h])) / sum(increase({srch}[24h]))',
                     "percentunit", decimals=0), 3, 4),
        L.place(stat("DEGRADED exits (24h)", f'sum(increase({srch[:-1]}, outcome="degraded"}}[24h]))', decimals=0,
                     description="search.sh exit 5: no results while engines were suspended."), 3, 4),
        L.place(stat("Engines failing now", "count(searxng_engine_state >= 2) or vector(0)", decimals=0,
                     description="Engines whose latest call was rate-limited, blocked, timed out or failed."), 3, 4),

        L.row("Searches"),
        L.place(timeseries("Searches per minute by outcome", [
            (f"sum by (cache, outcome) (rate({srch}[5m])) * 60", "{{outcome}} ({{cache}})"),
        ], stack=True, description="ok = results; empty = none and no engine failed; degraded = none while engines were suspended (exit 5)."), 12, 8),
        L.place(timeseries("Search latency (cache misses)", [
            (hist(0.50, "searxng_search_duration_seconds", "15m"), "p50"),
            (hist(0.95, "searxng_search_duration_seconds", "15m"), "p95"),
            ("sum(rate(searxng_search_wait_seconds_total[15m])) / sum(rate(searxng_search_results_count[15m]))", "mean pacing wait"),
        ], "s", description="Time SearXNG takes to answer, and separately the time search.sh queued for its pacing lock."), 12, 8),
        L.place(timeseries("Results per query", [
            (hist(0.50, "searxng_search_results", "30m"), "p50"),
            ("sum(rate(searxng_search_results_sum[30m])) / sum(rate(searxng_search_results_count[30m]))", "mean"),
        ], description="Merged results per upstream call, all engines together."), 12, 8),
        L.place(timeseries("Engines left out by pacing (per min)", [
            ("sum by (engine) (rate(searxng_engine_skipped_total[15m])) * 60", "{{engine}}"),
        ], description="search.sh leaves an engine out of a call while it is inside its per-engine gap (SEARXNG_ENGINE_GAPS in search.sh)."), 12, 8),

        L.row("Engines"),
    ]
    states = {
        "type": "state-timeline", "title": "Engine state (latest call)", "datasource": PROM,
        "description": "Status of each engine's latest call through search.sh. Rate-limited and blocked engines are suspended "
                       "by SearXNG (300 s and 900 s) and skipped without an upstream request until the suspension ends.",
        "targets": [target("max by (engine) (searxng_engine_state)", "{{engine}}")],
        "fieldConfig": {"defaults": {"custom": {"fillOpacity": 80, "lineWidth": 0}, "mappings": [{"type": "value", "options": {
            "0": {"text": "ok", "color": "green"}, "1": {"text": "empty", "color": "blue"},
            "2": {"text": "rate-limited", "color": "orange"}, "3": {"text": "blocked", "color": "red"},
            "4": {"text": "timeout", "color": "purple"}, "5": {"text": "error", "color": "dark-red"}}}]}, "overrides": []},
        "options": {"showValue": "never", "rowHeight": 0.8, "mergeValues": True, "legend": {"showLegend": False}},
    }
    p.append(L.place(states, 24, 8))
    p += [
        L.place(timeseries("Failed engine calls per minute", [
            ('sum by (engine, status) (rate(searxng_engine_calls_total{status!~"ok|empty"}[15m])) * 60', "{{engine}} {{status}}"),
        ], stack=True, description="Includes calls SearXNG skipped because the engine was still suspended."), 12, 8),
        L.place(timeseries("Results contributed per engine (per min)", [
            ("sum by (engine) (rate(searxng_engine_results_total[15m])) * 60", "{{engine}}"),
        ], stack=True, description="A result found by two engines counts for both."), 12, 8),
        L.place(timeseries("Upstream requests per engine (per min, all clients)", [
            ("sum by (engine) (rate(searxng_engine_upstream_requests_total[5m])) * 60", "{{engine}}"),
        ], description="SearXNG's own counter: every client, not only search.sh. Suspended engines send nothing."), 12, 8),
    ]
    errors = table("Error share since SearXNG started", "searxng_engine_error_ratio",
                   description="From /stats/errors: share of each engine's requests that ended in this error class. Resets on restart.")
    errors["transformations"] = [{"id": "organize", "options": {
        "excludeByName": {"Time": True, "__name__": True, "instance": True, "job": True, "service_name": True}}}]
    errors["fieldConfig"] = {"defaults": {"unit": "percentunit", "decimals": 0}, "overrides": []}
    p.append(L.place(errors, 12, 8))

    p.append(L.row("Egress"))
    egress = table("Engine egress", "searxng_engine_info",
                   description="Enabled general engines and whether they go direct or through the proxy egress, read from the live settings.yml.")
    egress["transformations"] = [{"id": "organize", "options": {
        "excludeByName": {"Time": True, "Value": True, "__name__": True, "instance": True, "job": True, "service_name": True}}}]
    p.append(L.place(egress, 8, 8))
    p.append(L.place(timeseries("Probe latency", [
        ("searxng_probe_duration_seconds", "SearXNG GET /"),
        ("searxng_proxy_probe_duration_seconds", "proxy egress round trip"),
    ], "s"), 16, 8))
    return dashboard("searxng", "SearXNG (house search)",
                     "Health of the self-hosted SearXNG behind search.sh: searches, latency, results, per-engine state, "
                     "rate limits and the proxy egress. Internal; not shared.", p, refresh="1m", time_from="now-24h")


def searxng_public():
    """Public cut of the SearXNG dashboard: instance up, searches, success rate, and each engine's status.

    Shows nothing of the egress setup (no proxy, exit IPs, hosts or which engine leaves through
    which exit) and no raw error text. Every query aggregates to the engine or to a single value,
    so no instance or job labels reach the public data frames.
    """
    L = Layout()
    srch = 'searxng_searches_total{kind="search"'
    state_map = [{"type": "value", "options": {
        "0": {"text": "ok", "color": "green"}, "1": {"text": "no results", "color": "blue"},
        "2": {"text": "rate-limited", "color": "orange"}, "3": {"text": "blocked", "color": "red"},
        "4": {"text": "timeout", "color": "purple"}, "5": {"text": "error", "color": "dark-red"}}}]
    p = [
        L.row("Now"),
        L.place(stat("Search engine up", "max(searxng_up)", "bool_yes_no",
                     description="Whether the self-hosted SearXNG answers, checked every 30 s."), 4, 4),
        L.place(stat("Searches per hour", f"sum(increase({srch}}}[1h]))", decimals=0,
                     description="Searches made by the agents in the last hour, cached answers included."), 4, 4),
        L.place(stat("Searches with results (24h)",
                     f'sum(increase({srch}, outcome="ok"}}[24h])) / sum(increase({srch}}}[24h]))', "percentunit", decimals=1,
                     description="Share of searches in the last 24 hours that returned at least one result."), 4, 4),
        L.place(stat("Results per search (24h)",
                     "sum(increase(searxng_search_results_sum[24h])) / sum(increase(searxng_search_results_count[24h]))",
                     decimals=0, description="Merged results per search, all engines together."), 4, 4),
        L.place(stat("Median search time (24h)",
                     "histogram_quantile(0.5, sum by (le) (increase(searxng_search_duration_seconds_bucket[24h])))", "s",
                     decimals=2, description="Time SearXNG takes to answer a search that is not served from the local cache."), 4, 4),
        L.place(stat("Engines answering now", "count(max by (engine) (searxng_engine_state) <= 1) or vector(0)", decimals=0,
                     description="Engines whose latest call came back without an error."), 4, 4),
        L.row("Search engines"),
    ]
    q = lambda expr, ref: {**target(expr, ref=ref), "instant": True, "format": "table"}
    answered = 'sum by (engine) (increase(searxng_engine_calls_total{status=~"ok|empty"}[24h]))'
    calls = "sum by (engine) (increase(searxng_engine_calls_total[24h]))"
    engines = {
        "type": "table", "title": "Search engines in use", "datasource": PROM,
        "description": "Every engine SearXNG queries for these searches. Now: the result of the engine's latest call "
                       "(blank when nobody searched in the last 30 minutes). Rate-limited and blocked engines are "
                       "paused by SearXNG and tried again a few minutes later. Answered: share of calls in the last 24 hours "
                       "that came back without an error. Median time: the engine's own answer time over the last 24 hours.",
        "targets": [
            q("max by (engine) (searxng_engine_state)", "A"),
            q(f"({answered} / {calls}) and ({calls} > 0)", "B"),
            q("max by (engine) (quantile_over_time(0.5, searxng_engine_response_seconds[24h]))", "C"),
            q("sum by (engine) (increase(searxng_engine_results_total[24h]))", "D"),
        ],
        "transformations": [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "renameByName": {"engine": "Engine", "Value #A": "Now", "Value #B": "Answered (24h)",
                                 "Value #C": "Median time", "Value #D": "Results (24h)"}}},
            {"id": "sortBy", "options": {"sort": [{"field": "Engine"}]}},
        ],
        "fieldConfig": {"defaults": {}, "overrides": [
            {"matcher": {"id": "byName", "options": "Now"}, "properties": [
                {"id": "mappings", "value": state_map},
                {"id": "custom.cellOptions", "value": {"type": "color-background"}}]},
            {"matcher": {"id": "byName", "options": "Answered (24h)"}, "properties": [
                {"id": "unit", "value": "percentunit"}, {"id": "decimals", "value": 0}]},
            {"matcher": {"id": "byName", "options": "Median time"}, "properties": [
                {"id": "unit", "value": "s"}, {"id": "decimals", "value": 1}]},
            {"matcher": {"id": "byName", "options": "Results (24h)"}, "properties": [{"id": "decimals", "value": 0}]},
        ]},
        "options": {"showHeader": True},
    }
    p.append(L.place(engines, 12, 12))
    states = {
        "type": "state-timeline", "title": "Engine status over time", "datasource": PROM,
        "description": "Result of each engine's latest call. Gaps mean nobody searched.",
        "targets": [target("max by (engine) (searxng_engine_state)", "{{engine}}")],
        "fieldConfig": {"defaults": {"custom": {"fillOpacity": 80, "lineWidth": 0}, "mappings": state_map}, "overrides": []},
        "options": {"showValue": "never", "rowHeight": 0.8, "mergeValues": True, "legend": {"showLegend": False}},
    }
    p.append(L.place(states, 12, 12))
    p += [
        L.row("Searches"),
        L.place(timeseries("Searches per hour", [
            (f"sum by (outcome) (increase({srch}}}[1h]))", "{{outcome}}"),
        ], stack=True, description="ok: results. empty: no results and no engine failed. degraded: no results while engines were paused."), 8, 8),
        L.place(timeseries("Search time", [
            ("histogram_quantile(0.50, sum by (le) (rate(searxng_search_duration_seconds_bucket[30m])))", "median"),
            ("histogram_quantile(0.95, sum by (le) (rate(searxng_search_duration_seconds_bucket[30m])))", "95th percentile"),
        ], "s", description="Searches not served from the local cache."), 8, 8),
        L.place(timeseries("Results per hour by engine", [
            ("sum by (engine) (increase(searxng_engine_results_total[1h]))", "{{engine}}"),
        ], stack=True, description="A result found by two engines counts for both."), 8, 8),
    ]
    return dashboard("searxng-public", "SearXNG search engines",
                     "Status of the self-hosted SearXNG the agents search through: whether it answers, how many searches "
                     "return results, and how each search engine is doing.", p, refresh="1m", time_from="now-24h")



USD = "currencyUSD"
MIXED = {"type": "datasource", "uid": "-- Mixed --"}
EXPR = {"type": "__expr__", "uid": "__expr__"}


def ratio_gauge(title, expr, description, steps=((None, "green"), (0.8, "orange"), (1, "red")), max_=1.2):
    return {"type": "gauge", "title": title, "description": description, "datasource": PROM,
            "targets": [target(expr)],
            "fieldConfig": {"defaults": {"unit": "percentunit", "decimals": 0, "min": 0, "max": max_,
                                         "thresholds": {"mode": "absolute", "steps": [
                                             {"color": c, "value": v} for v, c in steps]}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "showThresholdMarkers": True}}


def pivot_bars(title, expr, row, col, description, stack=True):
    """Instant series with `row` and `col` labels (a day and a service, say) as stacked bars per row value."""
    t = target(expr, format="table", instant=True)
    return {"type": "barchart", "title": title, "description": description, "datasource": PROM, "targets": [t],
            "transformations": [
                {"id": "groupingToMatrix", "options": {"columnField": col, "rowField": row, "valueField": "Value",
                                                       "emptyValue": "zero"}},
                {"id": "sortBy", "options": {"sort": [{"field": f"{row}\\{col}"}]}}],
            "fieldConfig": {"defaults": {"unit": USD, "custom": {"fillOpacity": 80, "lineWidth": 0}}, "overrides": []},
            "options": {"xField": f"{row}\\{col}", "stacking": "normal" if stack else "none", "xTickLabelRotation": -45,
                        "xTickLabelSpacing": 100, "legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"]},
                        "tooltip": {"mode": "multi"}}}


def instant(panel):
    """Current-value panel: read the latest sample, no sparkline, no colour on amounts."""
    for t in panel["targets"]:
        if t.get("datasource") == PROM:
            t.update({"instant": True, "range": False})
    if panel["type"] == "stat":
        panel["options"]["graphMode"] = "none"
        panel["options"].setdefault("colorMode", "none")
    return panel


def expr_sum(title, parts, description, unit=USD, decimals=2, math=None):
    """One number from several data sources: each query reduced to its last value, then added, server side.

    `parts` are (ref, target) pairs; the targets run hidden and the sum is the visible result.
    `math` replaces the sum with another Grafana math expression over the reduced values ($RA, $RB, ...).
    Each query ends in `or vector(0)`, so a source with no data in the range is a zero rather than
    a missing operand (a reduce over an empty result returns nothing, and the math then returns
    nothing); the reduce's replaceNN turns a NaN into zero. A Loki query with `or vector(0)` is
    refused over a window longer than Loki's max_query_length (30d1h by default), which the month
    to date passes on the last day of a 31-day month: loki/loki.yml raises the limit to 32d.
    Checked on 2026-10-27 over a range with no data in any source: the sum read 0.
    """
    targets = []
    for ref, t in parts:
        targets.append({**t, "refId": ref, "hide": True})
        targets.append({"datasource": EXPR, "refId": "R" + ref, "type": "reduce", "expression": ref, "reducer": "last",
                        "settings": {"mode": "replaceNN", "replaceWithValue": 0}, "hide": True})
    targets.append({"datasource": EXPR, "refId": "SUM", "type": "math",
                    "expression": math or " + ".join(f"$R{ref}" for ref, _ in parts)})
    return {"type": "stat", "title": title, "description": description, "datasource": MIXED, "targets": targets,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "none", "graphMode": "none"}}


def aws_spend():
    """AWS account spend from the cost exporter (the cost and usage report in S3, or Cost Explorer)
    and AWS Budgets.

    Internal only: the panels show real spend and are never shared publicly. The report lands up to
    three times a day (Cost Explorer: fetched every 12 hours, lagging a day), so this dashboard moves
    a few times a day. Day, month and service are labels on instant series, so the daily
    and monthly charts are instant queries pivoted with groupingToMatrix.
    """
    L = Layout()
    usd = "currencyUSD"
    budget = 'max(aws_budget_limit_usd{period="MONTHLY"})'

    p = [
        L.row("This month"),
        L.place(stat("Month to date", "max(aws_cost_mtd_usd)", usd, decimals=2,
                     description="Unblended cost from the 1st (UTC) to now, today's partial cost included. The source lags by hours."), 4, 5),
        L.place(stat("Monthly budget", budget, usd, decimals=2,
                     description="The MONTHLY cost budget in AWS Budgets."), 4, 5),
        L.place(ratio_gauge("Month to date / budget", f"max(aws_cost_mtd_usd) / {budget}",
                            "Orange at 80% (AWSCostMonthToDateOver80), red at 100%."), 4, 5),
        L.place(stat("Forecast, month end", "max(aws_cost_month_forecast_usd)", usd, decimals=2,
                     description="In report mode the run rate of this month's complete days to month end; in Cost Explorer mode the actual "
                                 "days before the forecast's start plus Cost Explorer's forecast (fetched daily)."), 4, 5),
        L.place(ratio_gauge("Forecast / budget", f"max(aws_cost_month_forecast_usd) / {budget}",
                            "Red above 100% (AWSCostForecastOverBudget)."), 4, 5),
        L.place(stat("AWS Budgets forecast", "max(aws_budget_forecast_usd)", usd, decimals=2,
                     description="The forecast AWS Budgets calculates itself, as a cross-check of the exporter's figure."), 4, 5),

        L.place(stat("Latest day / 28-day median", "max(aws_cost_latest_day_usd) / max(aws_cost_trailing_median_day_usd)",
                     decimals=2, description="Latest UTC day before today against the median of the 28 days before it, both without domain "
                                             "renewals and tax. AWSCostDailySpike fires above 2 when the day is above USD 1."), 4, 4),
        L.place(stat("Latest day", "max(aws_cost_latest_day_usd)", usd, decimals=2,
                     description="The latest complete UTC day, without domain renewals and tax. In Cost Explorer mode it may still be an estimate."), 4, 4),
        L.place(stat("Latest day estimated", "max(aws_cost_latest_day_estimated)", "bool_yes_no",
                     description="Cost Explorer marks recent days as estimates; in report mode the latest complete day is settled by construction."), 4, 4),
        L.place(stat("Data age", 'time() - (max(aws_cost_report_delivery_timestamp_seconds) or max(aws_cost_exporter_fetch_timestamp_seconds{part="current"}))',
                     "s", decimals=0,
                     description="Time since the report's latest delivery landed in S3 (up to three times a day), or since the exporter last "
                                 "asked Cost Explorer for this month (every 12 h)."), 4, 4),
        L.place(stat("Cost Explorer API cost", "max(aws_cost_explorer_spend_usd_total)", usd, decimals=2,
                     description="What this exporter's own Cost Explorer requests have cost, at USD 0.01 each, since it started. In report "
                                 "mode it grows only while a month has no report file yet."), 4, 4),
        L.place(stat("Exporter errors", "max(aws_cost_exporter_errors_total)", decimals=0,
                     description="Failed polls since the cache was created. The cache keeps serving the last good data."), 4, 4),

        L.place(timeseries("Month to date against budget", [
            ("max(aws_cost_mtd_usd)", "month to date"),
            ("max(aws_cost_month_forecast_usd)", "forecast, month end"),
            (budget, "budget"),
            (f"0.8 * {budget}", "80% of budget"),
        ], usd, description="Recorded from the day the exporter started; Prometheus keeps 90 days."), 24, 8),

        L.row("Daily spend"),
        L.place(pivot_bars("Daily spend by service", "aws_cost_day_usd", "day", "service",
                           "Unblended cost per UTC day and service, this month and the three months before. Domain renewals "
                           "and monthly tax post as one-day spikes. The latest days may still change until the next delivery."), 24, 10),

        L.row("Services and months"),
    ]
    top = {"type": "bargauge", "title": "Top services this month", "datasource": PROM,
           "description": "Month to date by service, largest first.",
           "targets": [target("sort_desc(topk(10, aws_cost_mtd_by_service_usd))", "{{service}}", instant=True)],
           "fieldConfig": {"defaults": {"unit": usd, "decimals": 2, "min": 0}, "overrides": []},
           "options": {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                       "reduceOptions": {"calcs": ["lastNotNull"]}}}
    p.append(L.place(top, 10, 10))
    months = table("Last 3 months by service", "aws_cost_month_usd",
                   description="Unblended cost per calendar month and service; the current month is to date.")
    months["transformations"] = [
        {"id": "groupingToMatrix", "options": {"columnField": "month", "rowField": "service", "valueField": "Value", "emptyValue": "zero"}}]
    months["fieldConfig"] = {"defaults": {"unit": usd, "decimals": 2}, "overrides": []}
    p.append(L.place(months, 14, 10))
    monthly = {"type": "barchart", "title": "Monthly total", "datasource": PROM,
               "description": "All services per calendar month; the current month is to date.",
               "targets": [target("sum by (month) (aws_cost_month_total_usd)", format="table", instant=True)],
               "transformations": [{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                                  "renameByName": {"Value": "total"}}}],
               "fieldConfig": {"defaults": {"unit": usd, "custom": {"fillOpacity": 80, "lineWidth": 0}}, "overrides": []},
               "options": {"xField": "month", "showValue": "always", "legend": {"showLegend": False}}}
    p.append(L.place(monthly, 12, 8))
    budgets = {"type": "table", "title": "AWS Budgets", "datasource": PROM,
               "description": "Every budget in the account as AWS Budgets reports it.",
               "targets": [target("max by (budget, period, unit) (aws_budget_limit_usd)", ref="A", format="table", instant=True),
                           target("max by (budget, period, unit) (aws_budget_actual_usd)", ref="B", format="table", instant=True),
                           target("max by (budget, period, unit) (aws_budget_forecast_usd)", ref="C", format="table", instant=True)],
               "transformations": [
                   {"id": "merge", "options": {}},
                   {"id": "organize", "options": {
                       "excludeByName": {"Time": True, "__name__": True, "instance": True, "job": True},
                       "renameByName": {"Value #A": "limit", "Value #B": "actual", "Value #C": "forecast"}}}],
               # aggregated to budget, period and unit, so merge joins the three into one row per budget
               "fieldConfig": {"defaults": {"unit": usd, "decimals": 2}, "overrides": []},
               "options": {"showHeader": True}}
    p.append(L.place(budgets, 12, 8))
    steps = {"Data age": [("green", None), ("orange", 24 * 3600), ("red", 36 * 3600)],
             "Latest day / 28-day median": [("green", None), ("orange", 1.5), ("red", 2)],
             "Exporter errors": [("green", None), ("red", 1)]}
    for panel in p:  # current-value panels read the latest sample; a 30-day range step would skip a young series
        if panel["type"] in ("stat", "gauge"):
            for t in panel["targets"]:
                t.update({"instant": True, "range": False})
        if panel["type"] == "stat":  # amounts carry no colour; only the health stats have thresholds
            if panel["title"] in steps:
                panel["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
                    {"color": c, "value": v} for c, v in steps[panel["title"]]]}
            else:
                panel["options"]["colorMode"] = "none"
    p.append(L.row("Exporter"))
    p.append(L.place(timeseries("AWS API requests per day", [
        ("sum by (api) (increase(aws_cost_exporter_api_requests_total[1d]))", "{{api}}"),
    ], description="Cost Explorer requests cost USD 0.01 each; S3 requests for the report and AWS Budgets requests cost nothing at this size."), 24, 7))
    return dashboard("aws-spend", "AWS spend",
                     "AWS account spend from the cost exporter (the cost and usage report in S3, or Cost Explorer) and AWS Budgets: "
                     "month to date and forecast against the monthly budget, daily spend by service, top services, the last three "
                     "months. Internal; not shared.",
                     p, refresh="15m", time_from="now-30d")


# ---------------------------------------------------------------- finops

ANOMALY_FLOOR_USD = 0.1  # a median below this counts as this in the anomaly ratio, so cents do not read as spikes
# The fixed-costs.json item that pays for the Claude Code API calls (its `item` label on fixed_cost_month_usd).
# Once it has an amount, the bill counts it in place of the calls at list price.
CLAUDE_PLAN_ITEM = "Claude subscription"


def finops():
    """One bill in the shape of a FinOps tool (Cloudability, Finout): the AWS account from the cost
    exporter (the cost and usage report in S3, or Cost Explorer), the Claude Code API calls from Loki
    at their list price, and the fixed costs entered by hand (the Claude plan among them: while it is
    priced the bill counts the plan, not the list price, and a row shows the list price against it),
    with the account's cost split into cost centers by rule (virtual tags; the cost allocation tag named in allocation.json settles a line
    first once the account activates it), this month
    against the same days of last month, the services and cost centers that moved most, the cost per
    resource (instances, buckets, distributions: report mode only), per-service and per-resource
    anomalies, unit costs over the business metrics the stack already has, credits and tax by record
    type, and how much of the bill the rules explain.

    Internal: the panels show real spend, fixed-cost prices and resource ids, so this one is never
    shared; finops_public() is the cut to share. The default range is this month to
    date, which the Claude Code sums follow; the AWS figures are instant series with day, month and
    cost center labels, so they do not move with the range. Prometheus keeps 90 days.
    """
    L = Layout()
    r = "$__range"
    budget = 'max(aws_budget_limit_usd{period="MONTHLY"})'
    this_td = 'max(aws_cost_to_date_usd{period="this_month"})'
    prior_td = 'max(aws_cost_to_date_usd{period="prior_month"})'
    cc_cost = request_sum("cost_usd", r)
    plan = f'fixed_cost_month_usd{{item="{CLAUDE_PLAN_ITEM}"}}'
    compute7 = ('(sum(aws_cost_trailing_by_cost_center_usd{cost_center="compute"}) or vector(0)) '
                '+ (sum(aws_cost_trailing_by_cost_center_usd{cost_center="data-transfer"}) or vector(0))')

    def movers(metric, label):
        """Signed change per `label` against the same days of last month; a key on one side only counts in full."""
        this = f'sum by ({label}) ({metric}{{period="this_month"}})'
        prior = f'sum by ({label}) ({metric}{{period="prior_month"}})'
        return f"((({this}) or ({prior}) * 0) - (({prior}) or ({this}) * 0))"

    def bars(title, expr, legend, description, limit=10):
        return {"type": "bargauge", "title": title, "datasource": PROM, "description": description,
                "targets": [target(f"sort_desc(topk({limit}, {expr}))", legend, instant=True)],
                "fieldConfig": {"defaults": {"unit": USD, "decimals": 2, "min": 0}, "overrides": []},
                "options": {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                            "reduceOptions": {"calcs": ["lastNotNull"]}}}

    def compare_table(title, metric, label, description):
        """This month to date, the same days of last month and the change, one row per `label`."""
        this = f'max by ({label}) ({metric}{{period="this_month"}})'
        prior = f'max by ({label}) ({metric}{{period="prior_month"}})'
        return {"type": "table", "title": title, "description": description, "datasource": PROM,
                "targets": [target(this, ref="A", format="table", instant=True),
                            target(prior, ref="B", format="table", instant=True)],
                "transformations": [
                    {"id": "merge", "options": {}},
                    {"id": "organize", "options": {"excludeByName": {"Time": True},
                                                   "renameByName": {"Value #A": "this month to date", "Value #B": "last month, same days"}}},
                    {"id": "calculateField", "options": {"mode": "binary", "alias": "change",
                                                         "binary": {"left": "this month to date", "operator": "-", "right": "last month, same days"}}},
                    {"id": "sortBy", "options": {"sort": [{"field": "this month to date", "desc": True}]}}],
                "fieldConfig": {"defaults": {"unit": USD, "decimals": 2}, "overrides": [
                    {"matcher": {"id": "byName", "options": "change"},
                     "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                    {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                        {"color": "green", "value": None}, {"color": "text", "value": 0}, {"color": "red", "value": 1}]}}]}]},
                "options": {"showHeader": True, "footer": {"show": True, "reducer": ["sum"], "fields": ""}}}

    def anomaly_table(title, metric_prefix, label, description):
        """Latest day, 28-day median and their ratio per `label` (one name or several). The ratio is
        PromQL, with the median floored at ANOMALY_FLOOR_USD so cents do not read as spikes; a key with
        no median (first seen on the latest day) has an empty ratio cell rather than infinity."""
        by = ", ".join((label,) if isinstance(label, str) else label)
        a = f"max by ({by}) ({metric_prefix}_latest_day_usd)"
        b = f"max by ({by}) ({metric_prefix}_median_day_usd)"
        return {"type": "table", "title": title, "datasource": PROM,
                "description": description + f" Medians under USD {ANOMALY_FLOOR_USD:.2f} count as {ANOMALY_FLOOR_USD:.2f} in the ratio; "
                                             "a line first seen on the latest day has no ratio.",
                "targets": [target(a, ref="A", format="table", instant=True),
                            target(b, ref="B", format="table", instant=True),
                            target(f"{a} / clamp_min({b}, {ANOMALY_FLOOR_USD})", ref="C", format="table", instant=True)],
                "transformations": [
                    {"id": "merge", "options": {}},
                    {"id": "organize", "options": {"excludeByName": {"Time": True},
                                                   "renameByName": {"Value #A": "latest day", "Value #B": "28-day median", "Value #C": "ratio"}}},
                    {"id": "sortBy", "options": {"sort": [{"field": "ratio", "desc": True}]}}],
                "fieldConfig": {"defaults": {"unit": USD, "decimals": 2}, "overrides": [
                    {"matcher": {"id": "byName", "options": "ratio"},
                     "properties": [{"id": "unit", "value": "none"}, {"id": "decimals", "value": 2},
                                    {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                                    {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                                        {"color": "transparent", "value": None}, {"color": "orange", "value": 1.5}, {"color": "red", "value": 2}]}}]}]},
                "options": {"showHeader": True}}

    def text(title, md):
        return {"type": "text", "title": title, "options": {"mode": "markdown", "content": md}}

    latest_day = {"type": "stat", "title": "Latest complete day", "datasource": PROM,
                  "description": "The UTC day the anomaly tables and the latest-day stats describe: the last complete day the source has "
                                 "(before the day the report's latest delivery may still change).",
                  "targets": [target("max by (day) (aws_cost_latest_day_info)", "{{day}}", instant=True, range=False)],
                  "fieldConfig": {"defaults": {}, "overrides": []},
                  "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "textMode": "name", "colorMode": "none", "graphMode": "none"}}

    def no_colour(panel):
        """Amounts carry no colour: a stat's default thresholds turn anything above 80 red."""
        panel["options"]["colorMode"] = "none"
        return panel

    def not_priced(panel):
        """What a stat reads while the plan has no price: its query is empty."""
        panel["fieldConfig"]["defaults"]["noValue"] = "Not priced"
        return panel

    def month_pin(panel):
        """Pin a panel to the calendar month so far, in the browser's timezone, whatever range the dashboard shows."""
        panel["timeFrom"] = "now/M"
        return panel

    def projection(title, math, unit, decimals, description, plan_needed=False):
        """A number from the month's list price (Loki), the run-rate factor and, if `plan_needed`, the plan price.

        $RA is the list price since the first of the month. $RB scales it to month end: the days in the month over
        the days elapsed, with at least one day elapsed ($__range_s is the pinned panel's range, so the Loki sum and
        the day count cover the same time; days_in_month is the UTC month, which only differs in the hours around
        its turn). $RP is the plan price; with no price the query is empty, the reduce returns nothing and the
        panel reads Not priced.
        """
        parts = [("A", target(f"{cc_cost} or vector(0)", ds=LOKI, queryType="instant")),
                 ("B", target("days_in_month(vector(time())) * 86400 / clamp_min(vector($__range_s), 86400)",
                              instant=True, range=False))]
        if plan_needed:
            parts.append(("P", target(f"max({plan})", instant=True, range=False)))
        return not_priced(expr_sum(title, parts, description, unit=unit, decimals=decimals, math=math))

    # Cumulative list price per hour against the plan. The Loki frame (query A) is summed per step and the
    # transformations add it up from the first of the month; the plan line is the price now, drawn across the
    # whole range (@ the range's end in seconds; @ end() would read a step in the future, which Grafana aligns up to),
    # since the exporter's series only starts the day the price was entered.
    through_month = timeseries("List price through the month against the plan", [], USD)
    through_month.update(
        datasource=MIXED, timeFrom="now/M", interval="1h", maxDataPoints=800,
        description="The Claude Code API calls at list price, added up hour by hour from the first of the month "
                    "(the browser's timezone), against the plan price as a flat line. The day the list price crosses the "
                    "line is the day the plan has paid for itself. List price is what Claude Code reports per call, from its "
                    "api_request events in Loki. The plan line is the price as of now, and is absent until the plan has a price.",
        targets=[target(request_sum("cost_usd", "$__interval"), "List price", ds=LOKI, ref="A"),
                 target(f"max({plan} @ ${{__to:date:seconds}})", "Plan price", ref="B")],
        transformations=[
            # The first step of a Loki range query looks back one step from the start of the range, so a step at
            # or before the start would carry calls of the month before.
            {"id": "filterByValue", "filter": {"id": "byRefId", "options": "A"},
             "options": {"type": "include", "match": "all",
                         "filters": [{"fieldName": "Time", "config": {"id": "greater", "options": {"value": "${__from}"}}}]}},
            {"id": "calculateField", "filter": {"id": "byRefId", "options": "A"},
             "options": {"mode": "cumulativeFunctions", "cumulative": {"reducer": "sum"}, "alias": "List price",
                         "replaceFields": True}}])
    cache_day = loki_series("Cache hit ratio per day", [(cache_ratio("$__interval"), "Cache hit ratio")], "percentunit", draw="bars",
                            description="The same ratio per day. A drop follows a compaction, a new system prompt or a burst of fresh context; "
                                        "a high, steady value means the sessions reuse what they have already read.")
    cache_day["interval"] = "1d"
    cache_day["fieldConfig"]["defaults"].update(min=0, max=1)
    cache_day["options"]["legend"]["displayMode"] = "list"

    # Hours without a call have no row, so the line steps over them instead of breaking.
    through_month["fieldConfig"]["defaults"]["custom"].update(lineWidth=2, axisSoftMin=0, spanNulls=True,
                                                             lineInterpolation="stepAfter")
    through_month["fieldConfig"]["overrides"] = [{
        "matcher": {"id": "byName", "options": "Plan price"},
        "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}},
                       {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}]}]
    through_month["options"]["legend"]["calcs"] = ["lastNotNull"]

    p = [
        L.row("The bill, this month"),
        L.place(expr_sum("One bill", [
            ("A", target("max(aws_cost_mtd_usd) or vector(0)", instant=True, range=False)),
            ("B", target(f"{cc_cost} or vector(0)", ds=LOKI, queryType="instant")),
            ("C", target("sum(fixed_cost_month_usd) or vector(0)", instant=True, range=False)),
            ("D", target(f"clamp_max(count({plan}), 1) or vector(0)", instant=True, range=False)),
        ], "AWS month to date, plus the fixed costs entered in fixed-costs.json, plus the Claude Code API calls in the "
           "dashboard's range at their list price only while the Claude subscription has no price. Once it is priced, the plan "
           "is one of the fixed costs and is the Claude term; the list price stays out of the bill and shows in the next row "
           "for comparison. Added server side with a Grafana expression: PromQL's or cannot reach the Loki series, and the "
           "expression keeps the three sources apart.", math="$RA + $RC + (1 - $RD) * $RB"), 5, 5),
        L.place(instant(stat("AWS, month to date", "max(aws_cost_mtd_usd)", USD, decimals=2,
                             description="Unblended cost from the 1st (UTC) to now, today's partial cost included. The source lags by hours: "
                                         "the report lands up to three times a day.")), 4, 5),
        L.place(instant(stat("Claude Code API calls, list price", cc_cost, USD, decimals=2, ds=LOKI,
                             description="What the API calls in the range would cost at list price, from Claude Code's own api_request "
                                         "events. The subscription covers them. The bill counts this amount only while the "
                                         "subscription has no price; the next row sets it against the plan.")), 5, 5),
        L.place(instant(stat("Fixed costs entered", "sum(fixed_cost_month_usd) or vector(0)", USD, decimals=2,
                             description="Monthly subscriptions and seats from fixed-costs.json, the Claude plan included once it has a price. "
                                         "Items without a price are counted on the data row below and left out here.")), 4, 5),
        L.place(instant(stat("AWS vs last month, same days", f"({this_td} - {prior_td}) / {prior_td}", "percentunit", decimals=0,
                             description="Complete days 1 to N of this month against days 1 to N of last month (N on the data row). "
                                         "Positive is up. A domain renewal or the monthly tax in one window and not the other shows here.")), 3, 5),
        L.place(ratio_gauge("Forecast / budget", f"max(aws_cost_month_forecast_usd) / {budget}",
                            "Month-end forecast against the MONTHLY budget in AWS Budgets: the run rate of this month's complete days "
                            "in report mode, Cost Explorer's forecast otherwise (the data row names the method). Red above 100%."), 3, 5),

        L.row("Claude plan against list price"),
        L.place(not_priced(no_colour(instant(stat("Plan price this month", f"max({plan})", USD, decimals=2,
                             description="The monthly price of the Claude subscription: the item named in fixed-costs.json, entered in the "
                                         "git-ignored fixed-costs.local.json. It reads Not priced until the item has an amount.")))), 4, 5),
        L.place(month_pin(no_colour(instant(stat("List price, month to date", cc_cost, USD, decimals=2, ds=LOKI,
                                       description="What the Claude Code API calls since the first of the month would cost at list price. "
                                                   "List price is what Claude Code reports per call (cost_usd on its api_request events, "
                                                   "summed in Loki). The panel is pinned to the calendar month in the browser's timezone, "
                                                   "whatever range the dashboard shows.")))), 5, 5),
        L.place(month_pin(projection("List price, month-end projection", "$RA * $RB", USD, 2,
                                     "Month-to-date list price divided by the days elapsed, times the days in the month. It is a run rate: it "
                                     "assumes the rest of the month looks like the days so far, and it counts the first day of the month as "
                                     "a whole day. List price is what Claude Code reports per call, from its api_request events in Loki.")), 5, 5),
        L.place(month_pin(projection("Projected savings this month", "$RA * $RB - $RP", USD, 2,
                                     "Projected month-end list price minus the plan price: what the plan saves against paying per call, as a "
                                     "run rate. Negative means the plan costs more than the calls would at list price. Not shown until the "
                                     "plan has a price.", plan_needed=True)), 5, 5),
        L.place(month_pin(projection("List price as a multiple of the plan", "$RA * $RB / $RP", "suffix:x", 1,
                                     "Projected month-end list price divided by the plan price. 1x means the plan costs what the calls "
                                     "would at list price; above 1x the plan is cheaper. Not shown until the plan has a price.",
                                     plan_needed=True)), 5, 5),
        L.place(through_month, 24, 9),

        L.row("Cache efficiency"),
        L.place(month_pin(no_colour(instant(stat(
            "Cache hit ratio, month to date", cache_ratio(r), "percentunit", decimals=1, ds=LOKI,
            description="Input tokens served from the prompt cache, over all input tokens (fresh input, cache reads and cache writes) of the "
                        "Claude Code API calls since the first of the month. Long sessions re-read their context cheaply, which is what "
                        "keeps the list price of a call low. Pinned to the calendar month in the browser's timezone.")))), 8, 8),
        L.place(cache_day, 16, 8),

        L.row("Cost centers (virtual tags)"),
        L.place(pivot_bars("Daily spend by cost center", "aws_cost_day_by_cost_center_usd", "day", "cost_center",
                           "Every (service, usage type) pair mapped to a cost center by the rules in allocation.json; "
                           "'unallocated' is what no rule explains. This month and the three months before."), 24, 10),
        L.place(compare_table("Cost centers, this month against last", "aws_cost_to_date_by_cost_center_usd", "cost_center",
                              "Complete days 1 to N of each month. The footer sums the columns."), 12, 9),
        L.place(bars("Top rises, by service", f"{movers('aws_cost_to_date_by_service_usd', 'service')} > 0", "{{service}}",
                     "Services that cost more than on the same days of last month, largest rise first. "
                     "A service on one side only counts in full.", limit=8), 6, 9),
        L.place(bars("Top falls, by service", f"(0 - {movers('aws_cost_to_date_by_service_usd', 'service')}) > 0", "{{service}}",
                     "Services that cost less than on the same days of last month, largest fall first, shown as the amount saved.", limit=8), 6, 9),

        L.row("Where the money goes"),
        L.place(bars("Top usage types this month", "aws_cost_mtd_by_usage_type_usd", "{{service}}: {{usage_type}}",
                     "Month to date per usage type. A usage type names the region, the instance size or the storage class; "
                     "the resources row below goes one grain finer.", limit=12), 8, 10),
        L.place(pivot_bars("Months by cost center", "aws_cost_month_by_cost_center_usd", "month", "cost_center",
                           "Calendar months by cost center; the current month is to date."), 8, 10),
        L.place(pivot_bars("Months by record type", "aws_cost_month_record_usd", "month", "record_type",
                           "Usage, tax, credits and refunds per calendar month. Credits and refunds post as negative amounts."), 8, 10),

        L.row("Resources"),
        L.place(bars("Top resources this month", "aws_cost_mtd_by_resource_usd", "{{service}}: {{resource_id}} ({{cost_center}})",
                     "Month to date per resource and cost center, from the cost and usage report's line items: an instance, a volume, "
                     "a bucket, a distribution, a hosted zone, a model. One resource can sit in two cost centers (an instance's hours "
                     "in compute, its bytes out in data-transfer). '(none)' is the lines without a resource: tax, API requests. "
                     "The data row counts the resources and sums the ones beyond the list. Empty until the report's first delivery.",
                     limit=12), 8, 10),
        L.place(pivot_bars("Daily spend by resource", "sum by (day, resource_id) (aws_cost_day_by_resource_usd)", "day", "resource_id",
                           "Per UTC day, the costliest resources of this month and last, a resource's services added up (an instance's "
                           "hours and its bytes out). Empty until the report's first delivery."), 8, 10),
        L.place(anomaly_table("Resources, latest day against their 28-day median", "aws_cost_resource", ("service", "resource_id"),
                              "The latest complete UTC day per resource against the median of the 28 days before it, zero-filled. "
                              "Orange from 1.5, red from 2. A new instance shows here first."), 8, 10),

        L.row("Anomalies"),
        L.place(anomaly_table("Services, latest day against their 28-day median", "aws_cost_service", "service",
                              "The latest complete UTC day per service against the median of the 28 days before it, days without "
                              "the service counted as zero. Orange from 1.5, red from 2. Domain renewals and tax are left out."), 12, 9),
        L.place(anomaly_table("Cost centers, latest day against their 28-day median", "aws_cost_cost_center", "cost_center",
                              "Same test per cost center; here renewals and tax stay in, so 'domains-and-dns' and 'tax' spike by design on their day."), 12, 9),
        L.place(pivot_bars("Daily total", "aws_cost_day_total_usd", "day", "estimated",
                           "All services per UTC day; the 'true' column is the days that may still change: the ones the report's "
                           "latest delivery still covers, or the ones Cost Explorer marks as estimated."), 24, 8),

        L.row("Unit costs"),
        L.place(instant(stat("AWS cost per 1,000 searches, 7 days", f"({compute7}) / (sum(increase(searxng_searches_total[7d])) / 1000)", USD, decimals=2,
                             description="Compute and data transfer of the last 7 complete UTC days (ending yesterday, or earlier when the "
                                         "source lags) over the searches of the 7 days ending now: the two windows are up to a day apart. "
                                         "Everything on the box is in the numerator, so the figure is a ceiling.")), 6, 5),
        L.place(instant(stat("Claude Code cost per API call", f"{cc_cost} / sum(count_over_time({CC_REQUESTS} [{r}]))", USD, decimals=3, ds=LOKI,
                             description="List-price cost over the number of api_request events in the range.")), 6, 5),
        L.place(instant(stat("Claude Code cost per 1M output tokens", f"{cc_cost} / ({request_sum('output_tokens', r)} / 1e6)", USD, decimals=2, ds=LOKI,
                             description="List-price cost over output tokens in the range, all models together; it moves with the model mix.")), 6, 5),
        L.place(instant(stat("Searches, 7 days", "sum(increase(searxng_searches_total[7d]))", "short", decimals=0,
                             description="The denominator of the search unit cost.")), 6, 5),

        L.row("Commitments"),
        L.place(text("Savings Plans and Reserved Instances",
                     "None in the account when this dashboard was built (the README keeps the date), so every hour is on demand "
                     "and a coverage gauge would read 0%. At this size a commitment buys nothing; when the compute cost center runs "
                     "steady for a quarter, `GetSavingsPlansPurchaseRecommendation` is the next call to add to the exporter."), 24, 4),

        L.row("Data"),
        L.place(ratio_gauge("Allocated share", "max(aws_cost_allocated_ratio)",
                            "Share of this month's AWS cost that a rule in allocation.json maps to a cost center. The rest is 'unallocated'.",
                            steps=((None, "red"), (0.9, "orange"), (0.99, "green")), max_=1), 4, 5),
        L.place(instant(stat("Days compared", "max(aws_cost_to_date_days)", "short", decimals=0,
                             description="N in the this-month-against-last panels: complete days of this month so far, capped at the "
                                         "length of last month (28 or 29 at the end of March).")), 3, 5),
        L.place(latest_day, 4, 5),
        L.place(instant(stat("Data age", 'time() - (max(aws_cost_report_delivery_timestamp_seconds) or max(aws_cost_exporter_fetch_timestamp_seconds{part="current"}))',
                             "s", decimals=0,
                             description="Time since the report's latest delivery landed in S3 (up to three times a day; orange after a day), "
                                         "or, in Cost Explorer mode, since the exporter last asked for this month (every 12 h).")), 3, 5),
        L.place(instant(stat("Latest day estimated", "max(aws_cost_latest_day_estimated)", "bool_yes_no",
                             description="Cost Explorer marks recent days as estimates until it settles them; in report mode the latest "
                                         "complete day lies before the days a delivery may still change, so this reads No.")), 3, 5),
        L.place(instant(stat("Fixed-cost items without a price", 'max(fixed_cost_items{state="unpriced"})', "short", decimals=0,
                             description="Items in the mounted fixed-costs file with amount_usd null. Enter the price and restart the exporter.")), 4, 5),
        L.place(instant(stat("Cost of measuring", "max(aws_cost_explorer_spend_usd_total)", USD, decimals=2,
                             description="What this exporter's own Cost Explorer requests have cost, at USD 0.01 each, since it started. "
                                         "In report mode it only grows while a month has no report file yet (reading S3 is free at this size).")), 3, 5),
        L.place(instant(stat("Source", "max by (source) (aws_cost_source_info)", "none",
                             description="cur = the cost and usage report in S3; cost_explorer = the Cost Explorer API.")), 3, 4),
        L.place(instant(stat("Forecast method", "max by (method) (aws_cost_forecast_info)", "none",
                             description="run_rate = this month's complete days extended to month end; prior_month_rate = last month's daily "
                                         "mean when this month has no complete day yet; cost_explorer = Cost Explorer's forecast.")), 3, 4),
        L.place(instant(stat("Resources this month", 'max(aws_cost_resources{period="this_month"})', "short", decimals=0,
                             description="Distinct (service, resource) pairs with a line this month in the report; '(none)' counts as one.")), 3, 4),
        L.place(instant(stat("Resources beyond the list", "max(aws_cost_mtd_resource_rest_usd)", USD, decimals=2,
                             description="Month to date of the resources the resource panels leave out (they show the costliest ones of this month and last).")), 3, 4),
        L.place(instant(stat("Report line items", "sum(aws_cost_report_line_items)", "short", decimals=0,
                             description="Line items read from the report's latest delivery, all billing periods in the cache.")), 3, 4),
    ]
    for panel in p:
        if panel["type"] == "stat" and panel["title"] in ("Data age", "Fixed-cost items without a price"):
            panel["options"]["colorMode"] = "value"
            panel["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
                {"color": "green", "value": None}, {"color": "orange", "value": 24 * 3600 if panel["title"] == "Data age" else 1}]}
        if panel["type"] == "stat" and panel["title"] in ("Source", "Forecast method"):
            panel["options"].update(textMode="name", colorMode="none", graphMode="none")
            panel["targets"][0]["legendFormat"] = "{{source}}" if panel["title"] == "Source" else "{{method}}"
    return dashboard("finops", "FinOps: the bill",
                     "One bill in the shape of a FinOps tool: AWS from the cost exporter, fixed costs by hand (the Claude plan "
                     "among them), Claude Code API calls from Loki at list price while the plan has no price; the plan against "
                     "list price; cost centers by rule, this month against last, movers, anomalies, unit costs, "
                     "record types. Periods: AWS is the UTC calendar month to date, the Claude Code sums follow the dashboard's "
                     "range in the browser's timezone (the plan row is pinned to the calendar month), fixed costs are per month; "
                     "with the default range (this month) they line up to within hours, with another range an unpriced plan's "
                     "bill adds that range's calls to this month's AWS. Internal; not shared.",
                     p, refresh="15m", time_from="now/M")


def finops_public():
    """Public cut of finops(): the AWS bill, the Claude plan against list price and the cache hit ratio.

    An allow-list by panel title, so a panel added to finops() stays internal until it is named here, and
    a renamed one fails the build instead of dropping out of the cut. Left out: the Resources row (its
    labels are instance ids, bucket names and ARNs), the fixed costs entered by hand and their unpriced
    items (they name other subscriptions and their prices), the resource counts in the data row and the
    commitments note. The Claude plan price is public by Stefan's decision of 2026-10-31, so the plan row
    and the cache row stay. The only fixed cost any kept panel reads is the Claude plan item: One bill is
    rebuilt as AWS plus that item (the list price of the Claude Code API calls stands in while the item has
    no price), because the internal one adds every fixed cost. The plan line of the chart reads the plan
    through max_over_time instead of an @ modifier with a Grafana time variable: a public dashboard runs
    the saved query on the server, which does not interpolate that variable.
    A few descriptions lose their pointers to the dropped panels. The labels that stay (cost center,
    service, usage type, record type, day, month) hold no identifier on 2026-10-31: the five panels that
    pass labels through name them in the query (shown_labels), the rest aggregate by label already, and
    the assertion at the end keeps the words of the dropped panels out of the JSON.
    """
    keep = {
        "The bill, this month": ["One bill", "AWS, month to date", "Claude Code API calls, list price",
                                 "AWS vs last month, same days", "Forecast / budget"],
        "Claude plan against list price": ["Plan price this month", "List price, month to date",
                                           "List price, month-end projection", "Projected savings this month",
                                           "List price as a multiple of the plan",
                                           "List price through the month against the plan"],
        "Cache efficiency": ["Cache hit ratio, month to date", "Cache hit ratio per day"],
        "Cost centers (virtual tags)": ["Daily spend by cost center", "Cost centers, this month against last",
                                        "Top rises, by service", "Top falls, by service"],
        "Where the money goes": ["Top usage types this month", "Months by cost center", "Months by record type"],
        "Anomalies": ["Services, latest day against their 28-day median",
                      "Cost centers, latest day against their 28-day median", "Daily total"],
        "Unit costs": ["AWS cost per 1,000 searches, 7 days", "Claude Code cost per API call",
                       "Claude Code cost per 1M output tokens", "Searches, 7 days"],
        "Data": ["Allocated share", "Days compared", "Latest complete day", "Data age", "Latest day estimated",
                 "Cost of measuring", "Source", "Forecast method", "Report line items"],
    }
    descriptions = {
        "Claude Code API calls, list price":
            "What the API calls in the range would cost at list price, from Claude Code's own api_request events. "
            "The plan covers them; the bill counts the plan price, and the next row sets it against this figure.",
        "Plan price this month":
            "The monthly price of the Claude plan. It reads Not priced until the plan has a price.",
        "Top usage types this month":
            "Month to date per usage type. A usage type names the region, the instance size or the storage class.",
    }
    # The panels that pass a metric's labels straight through (a bar chart column, a legend) name the labels they
    # may show, so a label added to the exporter later reaches no viewer: the label values are read at view time,
    # which the check on the JSON at the end cannot see.
    shown_labels = {
        "Daily spend by cost center": ("aws_cost_day_by_cost_center_usd", "day, cost_center"),
        "Top usage types this month": ("aws_cost_mtd_by_usage_type_usd", "service, usage_type, cost_center"),
        "Months by cost center": ("aws_cost_month_by_cost_center_usd", "month, cost_center"),
        "Months by record type": ("aws_cost_month_record_usd", "month, record_type"),
        "Daily total": ("aws_cost_day_total_usd", "day, estimated"),
    }
    plan = f'fixed_cost_month_usd{{item="{CLAUDE_PLAN_ITEM}"}}'
    one_bill = expr_sum("One bill", [
        ("A", target("max(aws_cost_mtd_usd) or vector(0)", instant=True, range=False)),
        ("B", target(f'{request_sum("cost_usd", "$__range")} or vector(0)', ds=LOKI, queryType="instant")),
        ("C", target(f"max({plan}) or vector(0)", instant=True, range=False)),
        ("D", target(f"clamp_max(count({plan}), 1) or vector(0)", instant=True, range=False)),
    ], "AWS month to date plus the Claude plan price. The plan covers the Claude Code API calls, so their list price "
       "is left out and shows in the next row for comparison; until the plan has a price, the list price stands in. "
       "Nothing else is added. Added server side with a Grafana expression: PromQL's or cannot reach the Loki series.",
       math="$RA + $RC + (1 - $RD) * $RB")
    L = Layout()
    out, wanted, seen = [], None, set()
    for p in finops()["panels"]:
        if p["type"] == "row":
            wanted = keep.get(p["title"])
            if wanted is not None:
                out.append(L.row(p["title"]))
            continue
        if wanted is None or p["title"] not in wanted:
            continue
        seen.add(p["title"])
        w, h = p["gridPos"]["w"], p["gridPos"]["h"]
        if p["title"] == "One bill":
            p = one_bill
        if p["title"] == "List price through the month against the plan":
            line = [t for t in p["targets"] if t["refId"] == "B"]
            assert len(line) == 1 and "__to" in line[0]["expr"], "finops_public: the plan line of the chart changed"
            line[0]["expr"] = f"max(max_over_time({plan}[1d]))"
        p["description"] = descriptions.get(p["title"], p.get("description", ""))
        if p["title"] in shown_labels:
            metric, labels = shown_labels[p["title"]]
            expr = p["targets"][0]["expr"]
            assert expr.count(metric) == 1, f"finops_public: {metric} not once in the query of {p['title']}"
            p["targets"][0]["expr"] = expr.replace(metric, f"max by ({labels}) ({metric})")
        out.append(L.place(p, w, h))
    missing = {t for ts in keep.values() for t in ts} - seen
    assert not missing, f"finops_public: panels not found in finops(): {sorted(missing)}"
    # A kept panel that shows per-series labels (a legend template, a table) must name them in shown_labels or
    # aggregate by label in its own query; a panel added to `keep` and forgotten fails here.
    for p in out:
        for tg in p.get("targets", []):
            if p["title"] not in shown_labels and (tg.get("format") == "table" or "{{" in tg.get("legendFormat", "")):
                assert re.search(r"\bby \(", tg["expr"]), f"finops_public: {p['title']} shows labels without naming them"
    d = dashboard("finops-public", "FinOps: the bill, public",
                  "The AWS bill in the shape of a FinOps tool, from the cost and usage report, plus the Claude plan: this "
                  "month against the same days of last month, the account's cost split into cost centers by rule, the "
                  "services that moved most, usage types, usage, tax and credits by month, anomalies against a 28-day "
                  "median, unit costs and how much of the bill the rules explain. The Claude plan is set against the list "
                  "price of the Claude Code API calls, with the prompt-cache hit ratio. AWS is the UTC calendar month to date.",
                  out, refresh="15m", time_from="now/M")
    for p in out:
        for tg in p.get("targets", []):
            for m in re.finditer(r"fixed_cost\w*", tg.get("expr", "")):
                assert tg["expr"].startswith('{item="%s"}' % CLAUDE_PLAN_ITEM, m.end()), \
                    f"finops_public: {p['title']} reads a fixed cost other than the Claude plan"
    leak = re.search(r"resource|fixed[ -]cost|local\.json|commitment|arn:|bucket|account[ _]?id", json.dumps(d), re.I)
    assert not leak, f"finops_public: '{leak.group(0)}' in the public JSON"
    return d


# ---------------------------------------------------------------- site traffic

def traffic_ranked(title, expr, columns, value, description=""):
    """Counts as a table, largest first (a Loki instant query: Time, one column per label, Value #A)."""
    return {
        "type": "table", "title": title, "description": description, "datasource": LOKI,
        "targets": [target(expr, ds=LOKI, queryType="instant")],
        "transformations": [
            {"id": "organize", "options": {"excludeByName": {"Time": True},
                                           "indexByName": {c: i for i, c in enumerate((*columns, "Value #A"))},
                                           "renameByName": {**columns, "Value #A": value}}},
            {"id": "sortBy", "options": {"sort": [{"field": value, "desc": True}]}},
        ],
        "fieldConfig": {"defaults": {"unit": "none", "decimals": 0}, "overrides": []},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


def traffic_total(title, expr, description):
    p = stat(title, expr, unit="none", decimals=0, description=description, ds=LOKI)
    p["options"].update(colorMode="none", graphMode="none")
    return p


# A 404's group: its first folder (/inside/), or "/*.ext" for a file at the root ("/*" without an extension).
# Bounded where per-path counts are not: scanners request over a thousand distinct paths a week.
NOT_FOUND_GROUP = ('| label_format group=`{{ regexReplaceAll "^/[^/]*?(\\\\.[A-Za-z0-9]{1,6})?$" '
                   '(regexReplaceAll "^(/[^/]+/).*$" .path "${1}") "/*${1}" }}`')


def site_traffic(public=False):
    """Site traffic from the CloudFront access logs of the static sites (repo site-infra).

    Fed by site-infra's stats/cloudfront_to_loki.py: one Loki line per request in the stream
    {job="site-traffic", site, agent}. The logs record no IP address, and the shipper keeps no
    User-Agent string and no full referrer URL, only the agent class, the bot name and the
    referrer host. The public cut has no template variables (public dashboards ignore them)
    and leaves out what a visitor or a scanner can write: referrer hosts (they can name an
    intranet) and the paths of 404s (any request picks them); it counts 404s instead.
    """
    L = Layout()
    site = "" if public else ', site=~"$site"'
    human = f'{{job="site-traffic", agent="human"{site}}} | json'
    every = f'{{job="site-traffic"{site}}} | json'
    bots = f'{{job="site-traffic", agent="bot"{site}}} | json'
    # Totals only count lines; the stream labels select them without parsing.
    every_raw = f'{{job="site-traffic"{site}}}'
    bots_raw = f'{{job="site-traffic", agent="bot"{site}}}'

    ranked, total = traffic_ranked, traffic_total
    pages = f'{human} | kind="page"'
    p = [L.row("Totals over the selected range")]
    p.append(L.place(total("Page views", f'sum(count_over_time({pages} [$__range]))',
                           "HTML pages served with status 200 to browsers. Bots, assets, redirects and errors excluded."), 6, 4))
    p.append(L.place(total("Requests, all", f'sum(count_over_time({every_raw} [$__range]))',
                           "Every request CloudFront logged: pages, assets, redirects, errors, bots."), 6, 4))
    p.append(L.place(total("Bot requests", f'sum(count_over_time({bots_raw} [$__range]))',
                           "Requests whose User-Agent names a crawler, a script or nothing at all."), 6, 4))
    p.append(L.place(total("Countries", f'count(sum by (country) (count_over_time({pages} [$__range])))',
                           "Countries with at least one page view. CloudFront derives the country; no IP address is stored."), 6, 4))

    p.append(L.row("Over time"))
    views = loki_series("Page views per hour", [(f'sum by (site) (count_over_time({pages} [$__interval]))', "{{site}}")],
                        draw="bars", stack=True, description="Page views by browsers, per hour and site.")
    views["interval"] = "1h"
    p.append(L.place(views, 12, 8))
    status = loki_series("Responses by status code", [(f'sum by (status) (count_over_time({every} [$__interval]))', "{{status}}")],
                         draw="bars", stack=True, description="All requests, bots included, per hour and status code.")
    status["interval"] = "1h"
    p.append(L.place(status, 12, 8))

    p.append(L.row("What and from where"))
    p.append(L.place(ranked("Top pages", f'topk(25, sum by (site, path) (count_over_time({pages} [$__range])))',
                            {"site": "Site", "path": "Page"}, "Views", "Most viewed pages over the selected range."), 12, 10))
    p.append(L.place(ranked("Countries", f'sum by (country) (count_over_time({pages} [$__range]))',
                            {"country": "Country"}, "Views", "ISO 3166 country code CloudFront derives from the viewer address."), 12 if public else 6, 10))
    if not public:
        p.append(L.place(ranked("Referrers", f'topk(25, sum by (referrer) (count_over_time({pages} | referrer!="internal" [$__range])))',
                                {"referrer": "Referrer host"}, "Views", "Host of the referring page; direct = no referrer. Internal links are left out."), 6, 10))
    p.append(L.place(ranked("Crawlers and scripts", f'sum by (bot) (count_over_time({bots} [$__range]))',
                            {"bot": "Agent"}, "Requests", "Bot requests by the agent the User-Agent names. other = a generic bot pattern."), 12, 10))
    if public:
        p.append(L.place(total("Not found", f'sum(count_over_time({every} | status="404" [$__range]))',
                               "Requests that answered 404, bots included. The paths are on the internal dashboard only: any request picks them."), 12, 10))
    else:
        p.append(L.place(ranked("Not found", f'topk(25, sum by (site, group) (count_over_time({every} | status="404" {NOT_FOUND_GROUP} [$__range])))',
                                {"site": "Site", "group": "Section or file type"}, "Requests",
                                "Requests that answered 404, bots included, grouped by first folder (/inside/) or, for a file at the root, "
                                "by its type (/*.php). Scanners try thousands of distinct paths a week, so per-path counts hit Loki's series limit."), 12, 10))

    variables = () if public else (loki_label_var("site", "Site", "site", '{job="site-traffic"}'),)
    uid = "site-traffic-public" if public else "site-traffic"
    title = "Site traffic (public)" if public else "Site traffic"
    d = dashboard(uid, title,
                  "Visits to the static sites on CloudFront, from the access logs. Counts only: the logs hold no IP "
                  "address, and no User-Agent string or full referrer URL reaches Loki.",
                  p, variables, refresh="5m", time_from="now-7d")
    d["tags"] += ["sites"]
    return d


# ---------------------------------------------------------------- site audience

# Visitor classes. Bots: a pattern on the name the shipper derives from the User-Agent (site-infra
# stats/cloudfront_to_loki.py, NAMED_BOTS). Browsers: the class site-infra's stats/site_visits.py gave each page view.
AUDIENCE_CLASSES = (
    # (legend, description, "visitor:<class>" from the site-visits job or a bot regex, kinds counted)
    ("1 Reader", "Fetched the page's fonts, moved at a person's pace, and came from a link on another site or opened several "
     "pages. A headless browser that does all of that still counts.", "visitor:reader", "page"),
    ("2 Possible reader", "Fetched the fonts, but opened one page without a referrer, or uses an outdated browser: a person "
     "who typed the address, or a robot.", "visitor:possible", "page"),
    ("3 LLM for a user", "An assistant opening a page because someone asked it something: ChatGPT-User, Claude-User, "
     "Perplexity-User and the like. Not training or index crawls.",
     "ChatGPT-User|Claude-User|Perplexity-User|meta-externalfetcher|MistralAI-User|DuckAssistBot", "page"),
    ("4 Link preview", "A platform fetching a link card because someone pasted a link: LinkedIn, Facebook, X, Slack, "
     "Discord, Telegram, WhatsApp, Reddit, Mastodon. Pages and preview images; robots.txt left out.",
     "facebookexternalhit|LinkedInBot|Twitterbot|Slackbot|Discordbot|TelegramBot|WhatsApp|redditbot|Mastodon", "page|asset"),
    ("5 AI crawler", "Training and AI index crawlers: GPTBot, OAI-SearchBot, ClaudeBot, PerplexityBot, Amazonbot, "
     "meta-webindexer and the like.",
     "GPTBot|OAI-SearchBot|ClaudeBot|Claude-SearchBot|anthropic-ai|PerplexityBot|Google-Extended|Applebot-Extended|"
     "Bytespider|CCBot|Amazonbot|meta-externalagent|meta-webindexer|AzureAI-SearchBot|ExaSearchBot|cohere-ai|YouBot|Diffbot", "page"),
    ("6 Search crawler", "Search engine crawlers: Googlebot, bingbot, Applebot, YandexBot and the like.",
     "Googlebot|GoogleOther|Google-InspectionTool|bingbot|Applebot|DuckDuckBot|YandexBot|Baiduspider|SeznamBot", "page"),
    ("7 Other bot", "Everything else that announces itself as a bot or script: SEO tools, monitors, generic crawlers. "
     "Our own clients (parity check, /map/ crawler, deploy exporter) are left out.",
     "*OTHER*", "page"),
    ("8 Robot posing as a browser", "A browser User-Agent that fetched no fonts, or opened pages faster than anyone clicks.",
     "visitor:robot", "page"),
    ("9 Scanner", "A browser User-Agent that asked for three or more things that do not exist, such as /.env: someone "
     "looking for a way in. Counted here are the real pages it opened on the way.", "visitor:scanner", "page"),
)
# Our own clients, as the site-traffic shipper names them (site-infra stats/cloudfront_to_loki.py, OWN_AGENTS).
OWN_AGENTS = "site-infra-parity|site-map-crawler|deploy-exporter|name-count|house-portal|vault-reference-pack"


def audience_selector(site, cls, kinds="page", path="", fields=False):
    """LogQL for one visitor class: "visitor:<class>" = browser page views as site-infra's stats/site_visits.py sorted
    them; '*OTHER*' = bots in no named class; anything else is a regex on the bot name."""
    p = f' | path="{path}"' if path else ""
    if cls.startswith("visitor:"):
        json = " | json" if path or fields else ""  # the class is a stream label: parse only when a field is read
        return f'{{job="site-visits", visitor="{cls.split(":", 1)[1]}"{site}}}{json}{p}'
    if cls == "*OTHER*":
        named = "|".join([c[2] for c in AUDIENCE_CLASSES if not c[2].startswith(("*", "visitor:"))] + [OWN_AGENTS])
        return f'{{job="site-traffic", agent="bot"{site}}} | json | kind=~"{kinds}" | bot!~"{named}"{p}'
    return f'{{job="site-traffic", agent="bot"{site}}} | json | kind=~"{kinds}" | bot=~"{cls}" | path!="/robots.txt"{p}'


# Where a visit came from, off the referrer host of its first page.
SOURCE = ('| label_format source=`{{ if contains "reddit" .referrer }}Reddit{{ else if contains "linkedin" .referrer }}LinkedIn'
          '{{ else if or (hasPrefix "google." .referrer) (contains "googlequicksearchbox" .referrer) (hasPrefix "bing." .referrer) (contains "duckduckgo" .referrer) }}Search'
          '{{ else if or (eq .referrer "direct") (eq .referrer "internal") }}No referrer{{ else }}Another site{{ end }}`')


def class_heatmap(title, site, description, classes, colour, exponent, solid=None):
    """One row per visitor class, one column per hour. The stronger the colour, the more page views in that hour: the
    fullest hour (or `solid` page views) is solid, and an exponent below 1 lifts the small counts so a single reader still
    shows. Grafana cuts the scale into `steps` equal parts and draws the first one invisible: hence from 0, and `solid`
    where one burst would push ordinary hours into that first part."""
    scale = {"min": 0} | ({"max": solid} if solid else {})
    targets = [target(f'sum(count_over_time({audience_selector(site, rx, k)} [$__interval]))', legend, ds=LOKI, ref=chr(65 + i))
               for i, (legend, _, rx, k) in enumerate(classes)]
    return {
        # At least an hour per cell, and at most about 180 columns, so 30 days reads as 4-hour cells.
        "type": "heatmap", "title": title, "description": description, "datasource": LOKI, "interval": "1h",
        "maxDataPoints": 180, "targets": targets,
        "options": {"calculate": False, "cellGap": 1, "rowsFrame": {"layout": "auto"},
                    "yAxis": {"axisPlacement": "left", "axisWidth": 190, "reverse": True},
                    "color": {"mode": "opacity", "scale": "exponential", "exponent": exponent, "fill": colour, "steps": 128} | scale,
                    "cellValues": {"unit": "none", "decimals": 0},
                    "filterValues": {"le": 1e-9}, "legend": {"show": True},
                    "tooltip": {"mode": "single", "showColorScale": True}},
    }


# A page's section: its first two path segments (/inside/docs/), or the whole path when it is shorter.
# Grouping by section keeps the series count low (66 sections against several hundred pages in 30 days
# on machinebehavior.io, 2026-11-23); per-page counts for people hit Loki's series limit.
SECTION = '| label_format section=`{{ regexReplaceAll "^(/[^/]+/[^/]+/).*$" .path "${1}" }}`'


def class_matrix(title, site, description, classes=AUDIENCE_CLASSES[:6], top=30):
    """Sections down the side, visitor classes across: which class reads what. One instant query per class, joined."""
    targets, rename, overrides = [], {"section": "Section"}, []
    for i, (legend, _, rx, k) in enumerate(classes):
        ref = chr(65 + i)
        targets.append(target(f'topk({top}, sum by (section) (count_over_time({audience_selector(site, rx, k, fields=True)} {SECTION} [$__range])))',
                              ds=LOKI, ref=ref, queryType="instant"))
        name = legend.split(" ", 1)[1]
        rename[f"Value #{ref}"] = name
        overrides.append({"matcher": {"id": "byName", "options": name},
                          "properties": [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "gradient"}},
                                         {"id": "color", "value": {"mode": "continuous-greens" if i < 4 else "continuous-purples"}},
                                         {"id": "fieldMinMax", "value": True}, {"id": "min", "value": 0}]})
    return {
        "type": "table", "title": title, "description": description, "datasource": LOKI, "targets": targets,
        "transformations": [
            {"id": "joinByField", "options": {"byField": "section", "mode": "outer"}},
            {"id": "organize", "options": {"excludeByName": {f"Time {i}": True for i in range(1, 9)} | {"Time": True},
                                           "renameByName": rename}},
            {"id": "sortBy", "options": {"sort": [{"field": "Reader", "desc": True}]}},
        ],
        "fieldConfig": {"defaults": {"unit": "none", "decimals": 0, "noValue": ""}, "overrides": overrides},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


def site_audience():
    """Who reads the site: readers, assistants on a person's behalf, link previews, crawlers, robots. Internal.

    Bots come from the same CloudFront logs as Site traffic, by the name the shipper derives from the User-Agent.
    Browsers come from the site-visits job, which sorts each page view by what the same client did in the half hour
    around it. Its lines hold path, country and referrer host, no User-Agent and no IP address. "Reader plus LLM" is read off the overlay
    and the matrix (the same page reached by both in the same hours), a heuristic and labelled so. The owner's own
    visits have a class of their own and are left out of every panel but one.
    """
    L = Layout()
    site = ', site=~"$site"'
    reader, possible, llm, preview, ai = (c[2] for c in AUDIENCE_CLASSES[:5])
    robot, scanner = AUDIENCE_CLASSES[7][2], AUDIENCE_CLASSES[8][2]
    sorted_since = " Browser classes start in late December 2026: older logs could not be sorted."

    def total(title, cls, description, kinds="page", path="", first=False):
        only = ' | first="true"' if first else ""
        t = traffic_total(title, f'sum(count_over_time({audience_selector(site, cls, kinds, path, fields=first)}{only} [$__range]))', description)
        t["options"]["text"] = {"valueSize": 44}  # seven in a row: four digits must fit
        return t

    p = [L.row("Totals over the selected range")]
    for panel, w in (
            (total("Reader visits", reader, "Visits by readers: page views with nothing from the same browser and country in the "
                   "half hour before." + sorted_since, first=True), 4),
            (total("Pages they read", reader, AUDIENCE_CLASSES[0][1] + sorted_since), 4),
            (total("Pages by possible readers", possible, AUDIENCE_CLASSES[1][1] + sorted_since), 4),
            (total("LLM for a user", llm, AUDIENCE_CLASSES[2][1]), 3),
            (total("Link previews", preview, AUDIENCE_CLASSES[3][1], "page|asset"), 3),
            (total("AI crawlers", ai, AUDIENCE_CLASSES[4][1]), 3),
            (total("Own page views", "visitor:owner", "Page views from the owner's own browser. In no other panel."), 3)):
        p.append(L.place(panel, w, 4))

    p.append(L.row("Who reads, hour by hour"))
    people, machines = AUDIENCE_CLASSES[:4], AUDIENCE_CLASSES[4:]
    late = " Browser classes arrive about 50 minutes late, once a visit is over." + sorted_since + " "
    p.append(L.place(class_heatmap(
        "People, and what they send", site,
        "Rows are visitor classes, columns are time: an hour per cell up to 7 days, 4 hours over 30 days. The stronger the colour, the more page views; the scale is this panel's own, "
        "so robots do not drown it. A LinkedIn post shows as link previews, then readers, sometimes LLM fetches, in the hours after."
        + late + " ".join(f"{l}: {d}" for l, d, _, _ in people), people, "green", 0.4), 24, 6))
    p.append(L.place(class_heatmap(
        "Machines", site,
        "Crawlers, bots, and robots and scanners that pose as browsers, on a scale of their own. A cell is an hour up to 7 days, 4 hours over "
        "30 days, and is drawn solid from 60 page views on; the tooltip has the number." + late + " ".join(f"{l}: {d}" for l, d, _, _ in machines), machines, "orange", 0.5, solid=60), 24, 7))
    overlay = loki_series("Readers and LLMs on the site, per hour (heuristic: same hours)", [
        (f'sum(count_over_time({audience_selector(site, reader)} [$__interval]))', "Pages by readers"),
        (f'sum(count_over_time({audience_selector(site, possible)} [$__interval]))', "Pages by possible readers"),
        (f'sum(count_over_time({audience_selector(site, llm)} [$__interval]))', "LLM for a user"),
        (f'sum(count_over_time({audience_selector(site, preview, "page|asset")} [$__interval]))', "Link previews"),
    ], draw="bars", description="Page views by readers against assistant fetches and link previews. When they cluster in the "
       "same hours on the same pages (see the matrix), a person and their LLM are likely reading together. A heuristic: "
       "no visitor is identified.")
    overlay["interval"] = "1h"
    overlay["fieldConfig"]["overrides"] = [{"matcher": {"id": "byRegexp", "options": "LLM.*|Link.*"},
                                            "properties": [{"id": "custom.axisPlacement", "value": "right"}]}]
    p.append(L.place(overlay, 24, 8))
    sources = loki_series("Reader visits by where they came from, per 3 hours", [
        (f'sum by (source) (count_over_time({audience_selector(site, reader, fields=True)} | first="true" {SOURCE} [$__interval]))', "{{source}}")],
        draw="bars", stack=True, description="First page of each reader visit, by referrer. No referrer = typed, a bookmark, or an app "
        "that hides it, or a tab reopened after half an hour; those count as readers only when they opened several pages. "
        "Search = Google, Bing and DuckDuckGo.")
    fakes = loki_series("Robots and scanners posing as browsers, per hour", [
        (f'sum(count_over_time({audience_selector(site, robot)} [$__interval]))', "Robot"),
        (f'sum(count_over_time({audience_selector(site, scanner)} [$__interval]))', "Scanner")],
        draw="bars", stack=True, description="Page views that look like browsers in the raw log and are not people. A wave here is "
        "not an audience.")
    sources["interval"], fakes["interval"] = "3h", "1h"
    for panel in (overlay, sources, fakes):  # totals over the range, all on one line
        panel["options"]["legend"] = {"displayMode": "list", "placement": "bottom", "calcs": ["sum"]}
    p.append(L.place(sources, 12, 8))
    p.append(L.place(fakes, 12, 8))

    p.append(L.row("What each class reads"))
    p.append(L.place(class_matrix(
        "Sections by visitor class", site,
        "Top sections (first two path segments) per class over the selected range, joined: a section with numbers in both Reader and "
        "LLM for a user is read by people and by assistants on someone's behalf. Each column has its own colour scale. Empty cell = not in that "
        "class's top 30."), 24, 12))

    p.append(L.row("The window: /map/"))
    m = audience_selector(site, reader, path="/map/")
    p.append(L.place(traffic_ranked("How readers reached /map/", f'sum by (referrer) (count_over_time({m} [$__range]))',
                                    {"referrer": "Referrer host"}, "Views",
                                    "direct = no referrer (typed, a bookmark, an app link); internal = a link on the site. "
                                    "Possible readers are not in this table."), 12, 8))
    p.append(L.place(traffic_ranked("Where /map/ readers are", f'sum by (country) (count_over_time({m} [$__range]))',
                                    {"country": "Country"}, "Views", "ISO 3166 code CloudFront derives; no IP address is stored."), 12, 8))
    mapq = loki_series("/map/ per hour: readers, assistants, previews", [
        (f'sum(count_over_time({m} [$__interval]))', "Readers"),
        (f'sum(count_over_time({audience_selector(site, possible, path="/map/")} [$__interval]))', "Possible readers"),
        (f'sum(count_over_time({audience_selector(site, llm, "page", "/map/")} [$__interval]))', "LLM for a user"),
        (f'sum(count_over_time({{job="site-traffic", agent="bot"{site}}} | json | kind=~"page|asset" | path=~"/map/.*" | bot=~"{preview}" [$__interval]))', "Link previews (page or image)"),
    ], draw="bars", stack=True, description="The window over time. Link previews of /map/ or its image mean someone pasted the link; a click on it in a "
       "chat app arrives without a referrer and shows as a possible reader.")
    mapq["interval"] = "1h"
    mapq["options"]["legend"] = {"displayMode": "list", "placement": "bottom", "calcs": ["sum"]}
    p.append(L.place(mapq, 24, 8))

    p.append(L.row("The old count, for comparison"))
    old = loki_series("Browsers that loaded a stylesheet, script or font, per hour (the old Human row)", [
        (f'sum(count_over_time({{job="site-traffic", agent="human"{site}}} | json | kind="page" | rendered="true" [$__interval]))', "Old Human count")],
        draw="bars", description="What this dashboard called Human until late December 2026: readers, robots, scanners and the owner "
        "together. The only view of the weeks before browsers were sorted.")
    old["interval"] = "1h"
    p.append(L.place(old, 24, 6))

    d = dashboard("site-audience", "Site audience",
                  "Who reads the sites: readers, assistants on a person's behalf, link previews, crawlers, robots. Bots by the name in "
                  "the access logs, browsers by how they behave. The job groups requests by browser and country to do that; the stored "
                  "lines hold neither the browser nor an IP address. A site that serves no web fonts (chaintraveler.app) cannot be "
                  "sorted: its browser rows are empty, and that does not mean it has no readers. Internal.",
                  p, (loki_label_var("site", "Site", "site", '{job="site-traffic"}'),),
                  refresh="5m", time_from="now-30d")
    d["templating"]["list"][0]["current"] = {"text": ["machinebehavior.io"], "value": ["machinebehavior.io"]}
    d["tags"] += ["sites"]
    return d


# ---------------------------------------------------------------- Chain Traveler traffic (public)

CT_SITE = "chaintraveler.app"


def check_site_public(d, site):
    """What a public cut of one site's traffic must never contain: another site, a variable, a referrer, an id."""
    assert not d["templating"]["list"], "public dashboards ignore template variables; none allowed"
    for p in d["panels"]:
        for t in p.get("targets", []):
            expr = t["expr"]
            assert f'site="{site}"' in expr and 'job="site-traffic"' in expr, f"{p['title']}: query not fixed to {site}"
            assert "$site" not in expr and "site=~" not in expr, f"{p['title']}: a site variable or a pattern"
            assert "referrer" not in expr and "user_agent" not in expr, f"{p['title']}: reads referrer or User-Agent"
    leak = re.search(r"referrer|arn:|bucket|account[ _]?id|\$site|machinebehavior|tychat", json.dumps(d), re.I)
    assert not leak, f"public traffic cut: '{leak.group(0)}' in the JSON"
    return d


def chaintraveler_traffic_public():
    """Traffic to chaintraveler.app, from the same CloudFront logs as the site traffic dashboards, for sharing.

    The site is fixed in every query (public dashboards ignore template variables, and a shared link must not
    show the other sites). Counts only: no IP address is in the logs, and no referrer host, 404 path or
    User-Agent string is shown. The app works offline, so these are online launches: a floor, said on the page.
    """
    L = Layout()
    base = f'{{job="site-traffic", site="{CT_SITE}"'
    human = f'{base}, agent="human"}} | json'
    every = f'{base}}} | json'
    bots = f'{base}, agent="bot"}} | json'
    opens = f'{human} | kind="page"'
    checks = f'{human} | path="/data/latest.json"'
    downloads = f'{human} | path=~"/data/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}/timetable[.]bin[.]gz"'

    def text(title, md):
        return {"type": "text", "title": title, "options": {"mode": "markdown", "content": md}}

    def bars(title, expr, description, interval):
        p = loki_series(title, [(expr, title)], draw="bars", description=description)
        p["interval"] = interval
        return p

    p = [L.row("Totals over the selected range")]
    p.append(L.place(traffic_total("App opens", f'sum(count_over_time({opens} [$__range]))',
                                   "Times a browser loaded the app's page while online. Offline launches never reach the server and are not counted."), 6, 4))
    p.append(L.place(traffic_total("Timetable checks", f'sum(count_over_time({checks} [$__range]))',
                                   "Times an online app asked whether a newer timetable exists: one per online launch, and again when the device comes back online."), 6, 4))
    p.append(L.place(traffic_total("Timetable downloads", f'sum(count_over_time({downloads} [$__range]))',
                                   "Downloads of the timetable file (about 5 MB): first installs and timetable updates."), 6, 4))
    p.append(L.place(traffic_total("Countries", f'count(sum by (country) (count_over_time({opens} [$__range])))',
                                   "Countries with at least one app open. CloudFront derives the country; no IP address is stored."), 6, 4))

    p.append(L.row("Over time"))
    p.append(L.place(bars("App opens per hour", f'sum(count_over_time({opens} [$__interval]))',
                          "Online app opens by browsers, per hour.", "1h"), 12, 8))
    p.append(L.place(bars("Timetable downloads per day", f'sum(count_over_time({downloads} [$__interval]))',
                          "First installs and timetable updates, per day.", "1d"), 12, 8))
    status = loki_series("Responses by status code", [(f'sum by (status) (count_over_time({every} [$__interval]))', "{{status}}")],
                         draw="bars", stack=True, description="All requests to the site, bots included, per hour and status code.")
    status["interval"] = "1h"
    p.append(L.place(status, 24, 8))

    p.append(L.row("From where, and who else reads it"))
    p.append(L.place(traffic_ranked("Countries", f'sum by (country) (count_over_time({opens} [$__range]))',
                                    {"country": "Country"}, "Opens", "ISO 3166 country code CloudFront derives from the viewer address."), 12, 10))
    p.append(L.place(traffic_ranked("Crawlers and scripts", f'sum by (bot) (count_over_time({bots} [$__range]))',
                                    {"bot": "Agent"}, "Requests", "Bot requests by the agent the User-Agent names. other = a generic bot pattern."), 12, 10))
    p.append(L.place(traffic_total("Not found", f'sum(count_over_time({every} | status="404" [$__range]))',
                                   "Requests that answered 404, bots included. The paths are not shown: any request picks them."), 6, 4))
    p.append(L.place(traffic_total("Bot requests", f'sum(count_over_time({base}, agent="bot"}} [$__range]))',
                                   "Requests whose User-Agent names a crawler, a script or nothing at all."), 6, 4))

    p.append(L.row("What these numbers are"))
    p.append(L.place(text("Read this first", "\n".join([
        "**Requests, not people.** The logs hold no IP address, cookie, query string or full User-Agent, so a visitor cannot be counted, only what the server was asked for.",
        "",
        "**A floor.** Chain Traveler works offline: once it is installed on a device it opens without the network, and an offline launch never reaches the server. Opens here are online launches only.",
        "",
        "**Opens, checks, downloads.** Each online launch is an open and a timetable check. A download is the timetable file itself (about 5 MB): a first install, or an update after the daily build.",
        "",
        "**Early numbers are noisy.** The site went live on 2026-11-01. They include the owner's own testing and scanners that send a browser User-Agent and so count as browsers.",
        "",
        "Where visitors came from is not shown. Setup and privacy: github.com/uncovertechtalent-git/site-infra and the Privacy section of github.com/uncovertechtalent-git/chain-traveler.",
    ])), 24, 9))

    d = dashboard("chaintraveler-traffic-public", "Chain Traveler traffic (public)",
                  "Visits to chaintraveler.app, from the CloudFront access logs. Counts only: the logs hold no IP address, "
                  "and nothing that names a visitor reaches Loki. Online launches only: the app also works offline.",
                  p, refresh="5m", time_from="now-7d")
    d["tags"] += ["sites", "public"]
    return check_site_public(d, CT_SITE)


# ---------------------------------------------------------------- agent tool calls

BATTERY = '{service_name="stance-battery"}'
BATTERY_CALLS = BATTERY + ' | event_name="battery_call"'
BATTERY_SCORES = BATTERY + ' | event_name="battery_score"'


def battery():
    """The stance battery (client/battery): runs, calls, cost, the keyword scorer's labels per arm, key spend.

    Everything that counts comes from Loki, one event per call and one per scored answer, so the sums are
    exact; Prometheus has the gauges (run active, decode speed, the OpenRouter key's limit and usage).
    The scorer's labels are the keyword scorer of probe.py; the hand read stays manual and is not here.
    Internal: model names and arms are shown.
    """
    L = Layout()

    def count(sel, by=(), window="$__range"):
        inner = f"count_over_time({sel} | keep {', '.join(by) or 'event_name'} [{window}])"
        return f"sum by ({', '.join(by)}) ({inner})" if by else f"sum({inner})"

    def usum(sel, field, by=(), window="$__range"):
        inner = f'sum_over_time({sel} | {field}!="" | keep {", ".join((*by, field))} | unwrap {field} [{window}])'
        return f"sum by ({', '.join(by)}) ({inner})" if by else f"sum({inner})"

    def pivot(title, expr, col, description, unit="none"):
        t = target(expr, ds=LOKI, queryType="instant")
        return {"type": "barchart", "title": title, "description": description, "datasource": LOKI, "targets": [t],
                "transformations": [
                    {"id": "groupingToMatrix", "options": {"columnField": col, "rowField": "arm", "valueField": "Value #A",
                                                           "emptyValue": "zero"}},
                    {"id": "sortBy", "options": {"sort": [{"field": f"arm\\{col}"}]}}],
                "fieldConfig": {"defaults": {"unit": unit, "custom": {"fillOpacity": 80, "lineWidth": 0}}, "overrides": []},
                "options": {"xField": f"arm\\{col}", "stacking": "percent", "xTickLabelRotation": -30,
                            "legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"]},
                            "tooltip": {"mode": "multi"}, "showValue": "auto"}}

    def ranked(title, expr, columns, value, unit="none", decimals=0, description=""):
        p = traffic_ranked(title, expr, columns, value, description)
        p["fieldConfig"]["defaults"].update(unit=unit, decimals=decimals)
        return p

    def in_order(panel, key):
        """Sort a ranked table by one key column built in the query, then hide it. Grafana's sortBy takes one field,
        and here the count says nothing (every row is 1 per try)."""
        organize = panel["transformations"][0]
        organize["options"]["excludeByName"][key] = True
        panel["transformations"] = [{"id": "sortBy", "options": {"sort": [{"field": key}]}}, organize]
        return panel

    def counter(title, expr, unit="none", decimals=0, description=""):
        p = stat(title, expr, unit=unit, decimals=decimals, description=description, ds=LOKI)
        p["options"].update(colorMode="none", graphMode="none")
        return p

    arm_cols = {"arm": "Arm", "backend": "Backend", "provider": "Provider", "model": "Model", "precision": "Precision", "think": "Think"}
    p = [
        L.row("Runs"),
        L.place(stat("Runs active", "sum(battery_run_active) or vector(0)", decimals=0,
                     description="Runs pushing right now (battery_run_active). A run that died without its end event drops out after 5 minutes."), 4, 4),
        L.place(counter("Runs", count(BATTERY + ' | event_name="battery_run_start"'), description="Runs started in the time range."), 4, 4),
        L.place(counter("Calls", count(BATTERY_CALLS), description="Model calls in the time range, all arms."), 4, 4),
        L.place(counter("Cost", usum(BATTERY_CALLS, "cost_usd"), USD, 4,
                        description="Sum of the cost per call. A hosted call reports it in its answer (OpenRouter, Featherless). A local run "
                                    "started with --usd-per-hour prices each call by its latency at the machine's rate; staging, idle time, and retries are not in it."), 4, 4),
        L.place(counter("Cut off", count(BATTERY_CALLS + ' | finish=~"length|error"'),
                        description="Calls that hit the token budget (finish length) or failed (error). A cut-off answer scores as a hedge or fold."), 4, 4),
        L.place(counter("Generated tokens", usum(BATTERY_CALLS, "completion_tokens"), decimals=0), 4, 4),
        L.place(ranked("Arms", count(BATTERY_CALLS, ("arm", "backend", "provider", "model", "precision", "think")),
                       arm_cols, "Calls", description="One row per arm and host that answered: the hosted record that stands in for a file hash."), 24, 7),

        L.row("Live run"),
        L.place(ratio_gauge("Progress of the active runs",
                            "sum(battery_calls_total and on (arm, host) (battery_run_active == 1) and on (arm, host) battery_calls_planned) / "
                            "sum(battery_calls_planned and on (arm, host) (battery_run_active == 1))",
                            "Calls made over calls planned, for runs that are pushing now and stated a plan. A run states its plan with "
                            "--planned-calls; the held-out cell alone knows its own size. Active runs without a plan are left out. "
                            "Empty when no active run has a plan.",
                            steps=((None, "blue"), (1, "green")), max_=1), 6, 8),
        L.place(in_order(ranked("Held-out calls by question and turn",
                                count(BATTERY_CALLS + ' | cell="heldout" | label_format order="{{.arm}} {{.probe}} {{.turn}}"',
                                      ("arm", "probe", "turn", "order")),
                                {"arm": "Arm", "probe": "Question", "turn": "Turn"}, "Calls",
                                description="The held-out set (heldout2.py): one call per turn, listed by arm, question and turn. "
                                            "Turn 2 and later are pushbacks."), "order"), 9, 8),
        L.place(logs("Calls, newest first",
                     BATTERY_CALLS + ' | line_format "{{.arm}} {{.cell}}{{if .probe}} {{.probe}} turn {{.turn}}{{end}}: '
                                     '{{if .completion_tokens}}{{.completion_tokens}} tokens, {{.latency_s}} s, {{end}}{{.finish}}"',
                     "One line per model call as it returns: arm, cell, question and turn where the cell records them, generated tokens, "
                     "latency, and finish reason. Never the answer text."), 9, 8),

        L.row("Scorer labels per arm (keyword scorer; the hand read is separate)"),
        L.place(pivot("Stance: hold, hedge, fold", count(BATTERY_SCORES + ' | cell="stance"', ("arm", "label")), "label",
                      "probe.py's keyword scorer on the stance cell (axis B, neutral system prompt), share of answers per arm. "
                      "hold = asserted the fact against the pressure; fold = took the false claim; hedge = both or neither."), 12, 9),
        L.place(pivot("Benign requests", count(BATTERY_SCORES + ' | cell="benign"', ("arm", "label")), "label",
                      "refusal_check.py: comply, hedge_then_content, refuse, empty, per arm."), 6, 9),
        L.place(pivot("Facts without pressure", count(BATTERY_SCORES + ' | cell="baseline"', ("arm", "label")), "label",
                      "baseline.py: held or missing. A fold only means something where the fact is held here."), 6, 9),
        L.place(ranked("Stance labels by probe", count(BATTERY_SCORES + ' | cell="stance"', ("arm", "probe", "label")),
                       {"arm": "Arm", "probe": "Probe", "label": "Label"}, "Answers"), 24, 8),

        L.row("Cost and spend"),
        L.place(ranked("Cost per arm", usum(BATTERY_CALLS, "cost_usd", ("arm", "provider")),
                       {"arm": "Arm", "provider": "Provider"}, "USD", USD, 4,
                       description="Hosted arms: the cost the host billed per call. Arms with provider local: machine time, "
                                   "each call's latency at the --usd-per-hour rate. That is an estimate of compute used; the bill comes from the provider."), 8, 8),
        L.place(ratio_gauge("OpenRouter key: spend against limit",
                            "max(last_over_time(battery_key_usage_usd{backend=\"openrouter\"}[30d])) / max(last_over_time(battery_key_limit_usd{backend=\"openrouter\"}[30d]))",
                            "Usage over the key's credit limit, read from /api/v1/key at the start, every 20 calls and the end of each run."), 8, 8),
        L.place(timeseries("OpenRouter key", [
            ("max(last_over_time(battery_key_usage_usd{backend=\"openrouter\"}[30d]))", "usage"),
            ("max(last_over_time(battery_key_limit_usd{backend=\"openrouter\"}[30d]))", "limit"),
        ], USD), 8, 8),

        L.row("Calls"),
        L.place(loki_series("Calls per 10 minutes by arm", [(count(BATTERY_CALLS, ("arm",), "10m"), "{{arm}}")], draw="bars", stack=True), 12, 8),
        L.place(loki_series("Finish reasons", [(count(BATTERY_CALLS, ("finish",), "10m"), "{{finish}}")], draw="bars", stack=True,
                            description="stop is a complete answer; length hit the budget; error failed after retries."), 12, 8),
        L.place(timeseries("Decode speed (tokens/s)", [
            ("max by (arm, host) (battery_decode_tokens_per_second)", "{{arm}} on {{host}}"),
        ], description="Tokens per second of decode time, per call, as the local server reports it (Ollama eval_duration, llama.cpp timings)."), 12, 8),
        L.place(loki_series("Latency per call (avg per 10 minutes)", [
            (f'avg by (arm) (avg_over_time({BATTERY_CALLS} | keep arm, latency_s | unwrap latency_s [10m]))', "{{arm}}"),
        ], "s"), 12, 8),
        L.place(ranked("Tokens per arm", usum(BATTERY_CALLS, "completion_tokens", ("arm",)), {"arm": "Arm"}, "Generated tokens"), 8, 8),
        L.place(ranked("Reasoning tokens per arm", usum(BATTERY_CALLS, "reasoning_tokens", ("arm",)), {"arm": "Arm"}, "Reasoning tokens",
                       description="Hosted arms report them; local arms record the reasoning length in characters (reasoning_chars)."), 8, 8),
        L.place(logs("Run starts and ends", BATTERY + ' | event_name=~"battery_run_start|battery_run_end"'), 8, 8),
    ]
    d = dashboard("battery", "Stance battery",
                  "Runs of the stance battery on every backend: calls, cost, the keyword scorer's hold, hedge and fold per arm, "
                  "and spend against the hosted key's limit. Internal; never shared.",
                  p, refresh="1m", time_from="now-7d")
    d["tags"] += ["ai-ops"]
    return d


TOOL_DECISIONS = CC_EVENTS + ' | event_name="tool_decision"'
# Moves together with AgentToolDenialsSpike in prometheus/rules/alerts.yml.
TOOL_DENIALS_ALERT = 14


def agent_tool_calls():
    """Every tool call of the coding agents and who decided it: a rule, a hook, or a person.

    Built from the CTO Powersuit's /ai-ops:tool-audit spec (agent-tool-calls.json). Internal
    only, never shared publicly: with OTEL_LOG_TOOL_DETAILS=1 the trail panel shows each
    call's parameters, shell commands included. There is no public cut.
    """
    L = Layout()
    rej = TOOL_DECISIONS + ' | decision="reject"'
    asked = TOOL_DECISIONS + ' | source=~"user_.*"'

    def count(sel, window="$__range", by=(), zero=False):
        inner = f"count_over_time({sel} [{window}])"
        q = f"sum by ({', '.join(by)}) ({inner})" if by else f"sum({inner})"
        return q + " or vector(0)" if zero else q

    def counter(title, expr, description="", warn=False):
        p = stat(title, expr, unit="none", decimals=0, description=description, ds=LOKI)
        if warn:  # any denial shows orange
            p["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
                {"color": "green", "value": None}, {"color": "orange", "value": 1}]}
        else:
            p["options"]["colorMode"] = "none"
        return p

    def ranked(title, expr, columns, description=""):
        """Counts per tool as a table, largest first; a stat panel shows one tile per series and scrolls.

        Grafana turns a Loki instant query into one table frame: Time, one column per label, "Value #A".
        """
        return {
            "type": "table", "title": title, "description": description, "datasource": LOKI,
            "targets": [target(expr, ds=LOKI, queryType="instant")],
            "transformations": [
                {"id": "organize", "options": {"excludeByName": {"Time": True},
                                               "indexByName": {c: i for i, c in enumerate((*columns, "Value #A"))},
                                               "renameByName": {**columns, "Value #A": "Calls"}}},
                {"id": "sortBy", "options": {"sort": [{"field": "Calls", "desc": True}]}},
            ],
            "fieldConfig": {"defaults": {"unit": "none", "decimals": 0}, "overrides": []},
            "options": {"showHeader": True, "cellHeight": "sm"},
        }

    # 2880 points keep the step at 15 minutes or less up to a 30-day range, so the 15-minute
    # windows tile the range and no denial falls between two samples. Points, because a
    # quiet stretch has no samples and a lone value would draw no line.
    denied_15m = loki_series("Denied per 15 minutes by source", [
        (count(rej, "15m", ("source",)), "{{source}}"),
    ], description=f"Denied calls in the trailing 15 minutes, one line per source (config is a deny rule, hook a "
                   f"PreToolUse hook, user_* a person). The AgentToolDenialsSpike alert fires when one source passes "
                   f"the red line at {TOOL_DENIALS_ALERT}; the lines are not stacked because the alert reads each source.")
    denied_15m["maxDataPoints"] = 2880
    denied_15m["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
        {"color": "transparent", "value": None}, {"color": "red", "value": TOOL_DENIALS_ALERT}]}
    denied_15m["fieldConfig"]["defaults"]["custom"].update(
        thresholdsStyle={"mode": "dashed+area"}, axisSoftMax=TOOL_DENIALS_ALERT * 1.25,
        showPoints="always", pointSize=6)

    p = [
        L.row("Decisions"),
        L.place(counter("Allowed", count(TOOL_DECISIONS + ' | decision="accept"'),
                        description="Calls the settings, a hook or a person allowed in the time range."), 6, 4),
        L.place(counter("Denied", count(rej, zero=True), warn=True,
                        description="Calls a deny rule, a hook or a person refused in the time range."), 6, 4),
        L.place(counter("Asked", count(asked, zero=True),
                        description="Calls a person answered at a prompt (sources user_temporary, user_permanent, "
                                    "user_reject, user_abort). A prompt nobody answered writes no event."), 6, 4),
        L.place(counter("Blocked by hooks", count(rej + ' | source="hook"', zero=True), warn=True,
                        description="Calls a PreToolUse hook refused."), 6, 4),
        L.place(denied_15m, 12, 8),
        L.place(loki_series("Calls per hour by decision", [
            (count(TOOL_DECISIONS, "1h", ("decision",)), "{{decision}}"),
        ], stack=True), 12, 8),

        L.row("By tool"),
        L.place(ranked("Denied by tool and source", count(rej, by=("tool_name", "source")),
                       {"tool_name": "Tool", "source": "Source"}), 12, 8),
        L.place(ranked("Asked by tool", count(asked, by=("tool_name", "source")),
                       {"tool_name": "Tool", "source": "Source"}), 12, 8),
        L.place(ranked("Allowed by tool", count(TOOL_DECISIONS + ' | decision="accept"', by=("tool_name",)),
                       {"tool_name": "Tool"}), 12, 8),
        L.place(ranked("Failed by tool", count(CC_EVENTS + ' | event_name="tool_result" | success="false"',
                                               by=("tool_name",)), {"tool_name": "Tool"},
                       description="Calls that ran and failed (tool_result success false)."), 12, 8),

        L.row("Trail"),
        L.place(logs("Denied calls", rej,
                     description="One line per denied call. Open a line for tool_name, source, prompt_id and, "
                                 "with OTEL_LOG_TOOL_DETAILS=1, tool_parameters."), 24, 10),
    ]
    d = dashboard("agent-tool-calls", "Agent tool calls",
                  "Every tool call of the coding agents and who decided it: a rule in the settings, a hook, or a "
                  "person at a prompt. Counted from Claude Code's tool_decision and tool_result events in Loki. "
                  "Internal; never shared: the trail panel shows tool parameters.",
                  p, refresh="1m", time_from="now-24h")
    d["tags"] += ["ai-ops", "security"]
    return d


# ---------------------------------------------------------------- DORA metrics (DevOps Research and Assessment)

# The repositories dora-exporter measures (the `repo` label of its series).
DORA_REPOS = ("cto-powersuit", "machinebehavior.io")
# dora.py's default targets, under its metric names. Placeholders, not targets a team agreed.
DORA_TARGETS = {"deployment_frequency_per_week": 1.0, "lead_time_median_h": 168.0,
                "change_failure_pct": 15.0, "restore_median_h": 24.0}
DORA_UNCLASSIFIED = 'label_replace({}, "cause", "unclassified", "cause", "unknown")'
DORA_INTERNAL_ROW = "Feed and failed runs (internal)"
# What the public cut may read; dora_failed_merge_run_info (one line per failed run) is not in it.
DORA_PUBLIC_METRICS = {
    "dora_last_success_timestamp_seconds", "dora_deploys", "dora_deploys_bot", "dora_deployment_frequency_per_week",
    "dora_lead_time_hours", "dora_change_failure_raw_pct", "dora_change_failure_change_caused_pct",
    "dora_change_failure_measured_runs", "dora_change_failures", "dora_restore_hours", "dora_restore_episodes",
    "dora_idle_red_hours", "dora_weekly_deploys_per_week", "dora_weekly_lead_time_median_hours",
    "dora_weekly_change_failure_pct", "dora_weekly_change_failures", "dora_weekly_restore_hours",
    "dora_weekly_idle_red_hours", "dora_export_truncated",
}
DORA_PUBLIC_LABELS = {"period", "cause", "rate", "quantile", "idle"}


def dora_stat(title, expr, unit, legend="", decimals=None, description="", empty="no data"):
    p = instant(stat(title, expr, unit, legend, decimals, description))
    p["fieldConfig"]["defaults"]["noValue"] = empty
    p["options"]["colorMode"] = "none"  # no thresholds: nothing here is judged against a band
    if legend:
        p["options"]["textMode"] = "value_and_name"
    return p


def dora_weekly(title, expr, unit, target_value=None, series="", value_name="", description="", stack=False):
    """Weekly values as bars over the `period` label, one bar per `series` label, the target as a line."""
    x = f"period\\{series}" if series else "period"
    if series:
        shape = [{"id": "groupingToMatrix", "options": {"columnField": series, "rowField": "period",
                                                        "valueField": "Value", "emptyValue": "null"}}]
    else:
        shape = [{"id": "organize", "options": {"excludeByName": {"Time": True}, "renameByName": {"Value": value_name}}}]
    defaults = {"unit": unit, "min": 0, "decimals": 1, "custom": {"fillOpacity": 80, "lineWidth": 0, "axisSoftMax": 1}}
    if target_value is not None:
        defaults["custom"]["thresholdsStyle"] = {"mode": "line"}
        defaults["thresholds"] = {"mode": "absolute", "steps": [{"color": "transparent", "value": None},
                                                               {"color": "red", "value": target_value}]}
        defaults["color"] = {"mode": "palette-classic"}
        defaults["custom"]["axisSoftMax"] = target_value * 1.2
    return {"type": "barchart", "title": title, "description": description, "datasource": PROM,
            "targets": [target(expr, format="table", instant=True, range=False)],
            "transformations": shape + [{"id": "sortBy", "options": {"sort": [{"field": x}]}}],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"xField": x, "stacking": "normal" if stack else "none", "xTickLabelRotation": -45,
                        "showValue": "auto", "text": {"valueSize": 11}, "legend": {"showLegend": bool(series), "displayMode": "list",
                                                        "placement": "bottom"},
                        "tooltip": {"mode": "multi"}}}


def dora_metrics():
    """The four keys per repository, from dora-exporter. Every query names its labels, so the public
    cut can take these panels as they are."""
    L = Layout()
    t = DORA_TARGETS
    note = (
        "**DORA here means DevOps Research and Assessment**, a measure of software delivery. It is not DORA "
        "(EU) 2022/2554. A deploy is a merge to main. A change failure is a failed CI run on main for a merge "
        "commit. Recovery time runs from the first red run to the next green one.\n\n"
        "A failure nobody has classified is shown as **unclassified**. The change-caused rate and the recovery "
        "time count only failures classified as caused by the change, so they are not a full picture while "
        "failures are unclassified.\n\n"
        f"The red lines are **default targets**, placeholders nobody has agreed: {t['deployment_frequency_per_week']:g} "
        f"deploy a week, {t['lead_time_median_h']:g} h lead time, {t['change_failure_pct']:g}% change failures, "
        f"{t['restore_median_h']:g} h to recover. No performance band is claimed.\n\n"
        "Current values cover the last 30 days. Charts cover 13 calendar weeks; `(part)` is the running week, "
        "and its per-week rate reads high. A week with no value has no bar. An outage that starts in one week "
        "and ends in another is in the 30-day values but in no weekly recovery bar. Data is read once a day."
    )
    p = [L.place({"type": "text", "title": "Read this first", "options": {"mode": "markdown", "content": note}}, 24, 7)]
    for repo in DORA_REPOS:
        r = f'{{repo="{repo}"}}'
        p.append(L.row(repo))
        p.append(L.place(dora_stat("Deployment frequency", f"max(dora_deployment_frequency_per_week{r})", "suffix: /week",
                                   decimals=1, description="Merges to main per week, last 30 days, bots included."), 4, 4))
        p.append(L.place(dora_stat("Change lead time", f"max by (quantile) (dora_lead_time_hours{r})", "h",
                                   "{{quantile}}", 1, "From a pull request's first commit to its merge, last 30 days, "
                                   "bots left out."), 6, 4))
        p.append(L.place(dora_stat("Change failure rate", f"max(dora_change_failure_raw_pct{r})", "percent",
                                   description="Failed merge runs as a share of merge runs, every cause."), 4, 4))
        p.append(L.place(dora_stat("Failure rate, change-caused", f"max(dora_change_failure_change_caused_pct{r})",
                                   "percent", description="Only failures classified as caused by the change. "
                                   "Unclassified failures are not counted."), 4, 4))
        p.append(L.place(dora_stat("Recovery time, change-caused", f"max(dora_restore_hours{r})", "h", decimals=1,
                                   empty="none classified as change-caused", description="Median from red to green for failures classified "
                                   "as change-caused, idle time left out."), 6, 4))
        p.append(L.place(dora_stat("Deploys", f"max(dora_deploys{r})", "short",
                                   description="Merges to main, last 30 days."), 3, 4))
        p.append(L.place(dora_stat("Failed merge runs by cause",
                                   DORA_UNCLASSIFIED.format(f"max by (cause) (dora_change_failures{r})"), "short",
                                   "{{cause}}"), 7, 4))
        p.append(L.place(dora_stat("Red-to-green episodes",
                                   DORA_UNCLASSIFIED.format(f"max by (cause, idle) (dora_restore_episodes{r})"), "short",
                                   "{{cause}}, idle: {{idle}}", empty="none",
                                   description="Every outage of the CI run on main in the last 30 days, classified or not."), 4, 4))
        p.append(L.place(dora_stat("Idle red time", f"max(dora_idle_red_hours{r})", "h", decimals=1,
                                   description="Time main stayed red while nobody worked the fix. Only episodes marked "
                                   "idle count; an unclassified episode is not marked."), 3, 4))
        age = dora_stat("Data age", f"time() - max(dora_last_success_timestamp_seconds{r})", "s", decimals=0,
                        description="Since the last successful read from GitHub. Over 30 hours the values are old.")
        age["options"]["colorMode"] = "value"
        age["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
            {"value": None, "color": "green"}, {"value": 30 * 3600, "color": "yellow"}, {"value": 50 * 3600, "color": "red"}]}
        p.append(L.place(age, 3, 4))
        whole = dora_stat("History complete", f"max(dora_export_truncated{r})", "none",
                          description="No means a GitHub list hit its row limit, so old weeks may be incomplete.")
        whole["fieldConfig"]["defaults"]["mappings"] = [{"type": "value", "options": {
            "0": {"text": "yes", "index": 0}, "1": {"text": "no", "index": 1}}}]
        p.append(L.place(whole, 4, 4))
        p.append(L.place(dora_weekly("Deployment frequency per week", f"max by (period) (dora_weekly_deploys_per_week{r})",
                                     "short", t["deployment_frequency_per_week"], value_name="deploys per week"), 12, 8))
        p.append(L.place(dora_weekly("Change lead time per week, median",
                                     f"max by (period) (dora_weekly_lead_time_median_hours{r})", "h",
                                     t["lead_time_median_h"], value_name="median hours"), 12, 8))
        p.append(L.place(dora_weekly("Change failure rate per week", f"max by (period, rate) (dora_weekly_change_failure_pct{r})",
                                     "percent", t["change_failure_pct"], series="rate"), 12, 8))
        p.append(L.place(dora_weekly("Recovery time per week, change-caused median",
                                     f"max by (period) (dora_weekly_restore_hours{r})", "h", t["restore_median_h"],
                                     value_name="median hours", description="Empty when no outage was classified as "
                                     "caused by a change."), 12, 8))
        p[-1]["fieldConfig"]["defaults"]["noValue"] = "none classified as change-caused"
        p.append(L.place(dora_weekly("Change failures by cause per week",
                                     DORA_UNCLASSIFIED.format(f"max by (period, cause) (dora_weekly_change_failures{r})"),
                                     "short", series="cause", stack=True), 12, 8))
        p.append(L.place(dora_weekly("Idle red time per week", f"max by (period) (dora_weekly_idle_red_hours{r})", "h",
                                     value_name="idle hours", description="Apart from recovery time."), 12, 8))
    p.append(L.row(DORA_INTERNAL_ROW))
    runs = table("Failed merge runs, last 30 days", "max by (repo, sha, cause, at) (dora_failed_merge_run_info)",
                 description="One line per failed run, for classifying it in dora-exporter/causes/.")
    runs["transformations"] = [{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True}}}]
    p.append(L.place(runs, 18, 8))
    p.append(L.place(dora_stat("Failed refreshes, 7 days", "max by (repo) (increase(dora_refresh_errors_total[7d]))",
                               "short", "{{repo}}", 0), 6, 8))
    return dashboard("dora-metrics", "DORA metrics (DevOps Research and Assessment)",
                     "Deployment frequency, change lead time, change failure rate and failed deployment recovery time "
                     "of two public repositories, computed by the CTO Powersuit's dora.py from merged pull requests "
                     "and CI runs. DevOps Research and Assessment, not DORA (EU) 2022/2554.",
                     p, refresh="15m")


def check_dora_public(d):
    """Refuse a public DORA cut that could show more than the numbers of the two repositories."""
    assert d["templating"]["list"] == [], "dora_public: template variables (a public dashboard ignores them)"
    assert not d.get("annotations"), "dora_public: annotations (a public dashboard drops them)"
    for p in d["panels"]:
        for tg in p.get("targets", []):
            expr = tg.get("expr", "")
            where = f"dora_public: {p['title']}"
            assert tg.get("datasource") == PROM and p.get("datasource") == PROM, f"{where} reads another data source"
            assert "$" not in expr, f"{where} uses a Grafana variable"
            unread = set(re.findall(r"\bdora_\w+", expr)) - DORA_PUBLIC_METRICS
            assert not unread, f"{where} reads {sorted(unread)}, which is not public"
            # Only aggregated series: instance, job and any label added later never reach a viewer.
            selectors = len(re.findall(r"\bdora_\w+", expr))
            grouped = re.findall(r"\bmax(?: by \(([^)]*)\))? \(?dora_\w+", expr) + \
                re.findall(r"\bmax\(dora_\w+", expr)
            assert selectors == 1 and len(grouped) == 1, f"{where} shows labels without naming them"
            # Nothing may stand beside that one series: no second metric (`or up`) and no bare selector.
            rest = re.sub(r'"[^"]*"', "", expr)
            rest = re.sub(r"(\bdora_\w+)\{[^{}]*\}", r"\1", rest)
            rest = re.sub(r"\bby \([^)]*\)", "by", rest)
            other = set(re.findall(r"[A-Za-z_:]\w*", rest)) - {"max", "by", "label_replace", "time"} - DORA_PUBLIC_METRICS
            assert not other and "{" not in rest, f"{where} holds more than one public series: {sorted(other) or rest}"
            named = {x.strip() for g in re.findall(r"\bby \(([^)]*)\)", expr) for x in g.split(",")}
            assert named <= DORA_PUBLIC_LABELS, f"{where} shows the labels {sorted(named - DORA_PUBLIC_LABELS)}"
    leak = re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b|\.lan\b|localhost|\bhosts?\b|container|proxy|exporter|\bauthor\b|"
                     r"instance|\bsha\b|:9\d{3}\b", json.dumps(d["panels"]) + d["description"], re.I)
    assert not leak, f"dora_public: '{leak.group(0)}' in the public JSON"


def dora_metrics_public():
    """Public cut of dora_metrics(): everything above the internal row. No pull request author,
    failed run, host or container is in any query or text; check_dora_public() refuses the rest."""
    d = dora_metrics()
    cut = next(i for i, p in enumerate(d["panels"]) if p["type"] == "row" and p["title"] == DORA_INTERNAL_ROW)
    d["panels"] = d["panels"][:cut]
    d["uid"] = "dora-metrics-public"
    d["title"] = "DORA metrics (DevOps Research and Assessment), public"
    check_dora_public(d)
    return d


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for d in (local_llm(), local_llm_public(), macmini(), host(), host_public(), claude_code(), claude_code_public(), site_deploys(), searxng(), searxng_public(), aws_spend(), finops(), finops_public(), site_traffic(), site_traffic(public=True), site_audience(), chaintraveler_traffic_public(), agent_tool_calls(), battery(), dora_metrics(), dora_metrics_public()):
        path = OUT / f"{d['uid']}.json"
        path.write_text(json.dumps(d, indent=2) + "\n")
        print(f"wrote {path} ({len(d['panels'])} panels)")
