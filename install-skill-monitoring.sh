#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MON="$ROOT/../monitoring-new"
APP="$ROOT/skill-runner/app.py"
PROM="$MON/prometheus/prometheus.yml"
DASH="$MON/grafana/dashboards/skill-runner-monitoring.json"
DS="$MON/grafana/provisioning/datasources/prometheus.yml"

echo "========== Skill Runner Prometheus 监控安装 =========="

for f in "$APP" "$PROM"; do
    if [[ ! -f "$f" ]]; then
        echo "错误：找不到文件 $f"
        exit 1
    fi
done

command -v python3 >/dev/null
command -v curl >/dev/null
sudo docker info >/dev/null

BACKUP="$ROOT/backups/skill-monitoring-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"

cp -a "$APP" "$BACKUP/app.py"
cp -a "$PROM" "$BACKUP/prometheus.yml"
[[ ! -f "$DASH" ]] || cp -a "$DASH" "$BACKUP/dashboard.json"

echo "备份位置：$BACKUP"

# ---------------------------------------------------------
# 1. 为 Skill Runner 添加原生 Prometheus 指标
# ---------------------------------------------------------

echo
echo "[1/7] 修改 Skill Runner..."

python3 - "$APP" <<'PY_PATCH'
import sys
from pathlib import Path

p = Path(sys.argv[1])
src = p.read_text(encoding="utf-8")

MARK = "# PROMETHEUS_NATIVE_METRICS_V1"

if MARK in src:
    print("指标代码已存在，跳过重复修改")
    raise SystemExit(0)

metrics_code = r'''
# PROMETHEUS_NATIVE_METRICS_V1
# 仅使用固定标签，不记录学生信息、文件名或 job_id。
_METRIC_LOCK = threading.Lock()
_METRIC_BUCKETS = (0.1, 0.5, 1, 5, 15, 60, 180, float("inf"))
_METRIC_STEPS = ("stats", "docx", "verify")

_METRIC_STATE = {
    "requests_total": 0,
    "requests_success_total": 0,
    "requests_failed_total": 0,
    "active_requests": 0,
    "request_count": 0,
    "request_sum": 0.0,
    "request_buckets": {b: 0 for b in _METRIC_BUCKETS},
    "last_success": 0.0,
    "steps": {
        name: {
            "total": 0,
            "failed": 0,
            "count": 0,
            "sum": 0.0,
            "buckets": {b: 0 for b in _METRIC_BUCKETS},
        }
        for name in _METRIC_STEPS
    },
}


def _metric_observe(hist, duration):
    hist["count"] += 1
    hist["sum"] += duration
    for bucket in _METRIC_BUCKETS:
        if duration <= bucket:
            hist["buckets"][bucket] += 1


def _metric_observe_step(name, duration, failed):
    if name not in _METRIC_STEPS:
        name = "stats"
    with _METRIC_LOCK:
        item = _METRIC_STATE["steps"][name]
        item["total"] += 1
        item["failed"] += int(bool(failed))
        _metric_observe(item, duration)


def render_metrics():
    with _METRIC_LOCK:
        s = _METRIC_STATE
        lines = [
            "# HELP skill_runner_up Whether Skill Runner is running.",
            "# TYPE skill_runner_up gauge",
            "skill_runner_up 1",
            "# HELP skill_runner_requests_total Total grade analysis requests.",
            "# TYPE skill_runner_requests_total counter",
            f"skill_runner_requests_total {s['requests_total']}",
            "# HELP skill_runner_requests_success_total Successful grade analysis requests.",
            "# TYPE skill_runner_requests_success_total counter",
            f"skill_runner_requests_success_total {s['requests_success_total']}",
            "# HELP skill_runner_requests_failed_total Failed grade analysis requests.",
            "# TYPE skill_runner_requests_failed_total counter",
            f"skill_runner_requests_failed_total {s['requests_failed_total']}",
            "# HELP skill_runner_active_requests Active grade analysis requests.",
            "# TYPE skill_runner_active_requests gauge",
            f"skill_runner_active_requests {s['active_requests']}",
            "# HELP skill_runner_request_duration_seconds Grade analysis request duration.",
            "# TYPE skill_runner_request_duration_seconds histogram",
        ]

        for b, count in s["request_buckets"].items():
            label = "+Inf" if b == float("inf") else str(b)
            lines.append(
                f'skill_runner_request_duration_seconds_bucket{{le="{label}"}} {count}'
            )

        lines.extend([
            f"skill_runner_request_duration_seconds_sum {s['request_sum']:.9f}",
            f"skill_runner_request_duration_seconds_count {s['request_count']}",
            "# HELP skill_runner_last_success_timestamp_seconds Last successful analysis timestamp.",
            "# TYPE skill_runner_last_success_timestamp_seconds gauge",
            f"skill_runner_last_success_timestamp_seconds {s['last_success']:.6f}",
            "# HELP skill_runner_step_total Total executed skill steps.",
            "# TYPE skill_runner_step_total counter",
            "# HELP skill_runner_step_failed_total Failed skill steps.",
            "# TYPE skill_runner_step_failed_total counter",
            "# HELP skill_runner_step_duration_seconds Skill step duration.",
            "# TYPE skill_runner_step_duration_seconds histogram",
        ])

        for name in _METRIC_STEPS:
            item = s["steps"][name]
            lines.append(
                f'skill_runner_step_total{{step="{name}"}} {item["total"]}'
            )
            lines.append(
                f'skill_runner_step_failed_total{{step="{name}"}} {item["failed"]}'
            )
            for b, count in item["buckets"].items():
                label = "+Inf" if b == float("inf") else str(b)
                lines.append(
                    f'skill_runner_step_duration_seconds_bucket{{step="{name}",le="{label}"}} {count}'
                )
            lines.append(
                f'skill_runner_step_duration_seconds_sum{{step="{name}"}} {item["sum"]:.9f}'
            )
            lines.append(
                f'skill_runner_step_duration_seconds_count{{step="{name}"}} {item["count"]}'
            )

    return "\n".join(lines) + "\n"


'''

if "SKILLS_DIR = Path(" not in src:
    raise SystemExit("无法定位 SKILLS_DIR，停止修改")

src = src.replace(
    "SKILLS_DIR = Path(",
    metrics_code + "\nSKILLS_DIR = Path(",
    1
)

step_wrapper = r'''
# PROMETHEUS_STEP_INSTRUMENTATION_V1
_ORIGINAL_RUN_STEP = run_step

def run_step(args, cwd: Path, title: str):
    started = time.monotonic()
    failed = True
    try:
        result = _ORIGINAL_RUN_STEP(args, cwd, title)
        failed = result.get("code") != 0
        return result
    finally:
        _metric_observe_step(
            title,
            max(0.0, time.monotonic() - started),
            failed,
        )


'''

if "def clean_text(v: str, limit: int)" not in src:
    raise SystemExit("无法定位 clean_text，停止修改")

src = src.replace(
    "def clean_text(v: str, limit: int)",
    step_wrapper + "def clean_text(v: str, limit: int)",
    1
)

metrics_route = '''        if path == "/metrics":
            return self._send(
                200,
                render_metrics(),
                "text/plain; version=0.0.4; charset=utf-8"
            )
'''

auth_anchor = "        if not self._authed(q):"
if src.count(auth_anchor) != 1:
    raise SystemExit("无法唯一定位 GET 认证入口，停止修改")

src = src.replace(auth_anchor, metrics_route + auth_anchor, 1)

request_wrapper = r'''
# PROMETHEUS_REQUEST_INSTRUMENTATION_V1
_ORIGINAL_DO_POST = H.do_POST

def _metrics_do_post(self):
    path = unquote(urlparse(self.path).path)
    if path != "/api/grade/analyze":
        return _ORIGINAL_DO_POST(self)

    started = time.monotonic()
    self._metrics_status_code = 500
    original_send = self._send

    def tracked_send(code, body, ctype="application/json; charset=utf-8", extra=None):
        self._metrics_status_code = code
        return original_send(code, body, ctype, extra)

    self._send = tracked_send

    with _METRIC_LOCK:
        _METRIC_STATE["requests_total"] += 1
        _METRIC_STATE["active_requests"] += 1

    try:
        return _ORIGINAL_DO_POST(self)
    finally:
        duration = max(0.0, time.monotonic() - started)
        status = self._metrics_status_code

        with _METRIC_LOCK:
            _METRIC_STATE["active_requests"] -= 1
            _metric_observe(_METRIC_STATE, duration) if False else None

            if status == 200:
                _METRIC_STATE["requests_success_total"] += 1
                _METRIC_STATE["last_success"] = time.time()
            else:
                _METRIC_STATE["requests_failed_total"] += 1

            _METRIC_STATE["request_count"] += 1
            _METRIC_STATE["request_sum"] += duration
            for bucket in _METRIC_BUCKETS:
                if duration <= bucket:
                    _METRIC_STATE["request_buckets"][bucket] += 1

        self._send = original_send


H.do_POST = _metrics_do_post


'''

if "def main():" not in src:
    raise SystemExit("无法定位 main，停止修改")

src = src.replace("def main():", request_wrapper + "def main():", 1)

p.write_text(src, encoding="utf-8")
print("Skill Runner 指标埋点已写入")
PY_PATCH

python3 -m py_compile "$APP"
echo "Python 语法检查通过"

# ---------------------------------------------------------
# 2. Prometheus 新增原生指标采集任务
# ---------------------------------------------------------

echo
echo "[2/7] 更新 Prometheus..."

python3 - "$PROM" <<'PY_PROM'
import sys
from pathlib import Path

p = Path(sys.argv[1])
s = p.read_text(encoding="utf-8")

if "job_name: skill-runner" in s:
    print("skill-runner 采集任务已存在，跳过")
else:
    block = """
  # Skill Runner 原生业务指标
  - job_name: skill-runner
    metrics_path: /metrics
    scrape_interval: 15s
    scrape_timeout: 5s
    static_configs:
      - targets:
          - 172.17.0.1:8020
        labels:
          app: skill-runner
          service: course-grade-diagnosis
"""
    p.write_text(s.rstrip() + "\n" + block, encoding="utf-8")
    print("已新增 skill-runner 采集任务")
PY_PROM

# ---------------------------------------------------------
# 3. 创建独立 Grafana Dashboard
# ---------------------------------------------------------

echo
echo "[3/7] 创建 Grafana Dashboard..."

mkdir -p "$(dirname "$DASH")"

python3 - "$DS" "$DASH" <<'PY_DASH'
import json
import re
import sys
from pathlib import Path

ds_file = Path(sys.argv[1])
out = Path(sys.argv[2])

uid = None
name = "Prometheus"

if ds_file.exists():
    text = ds_file.read_text(encoding="utf-8")
    m = re.search(r"(?m)^\s*uid:\s*([A-Za-z0-9_-]+)\s*$", text)
    if m:
        uid = m.group(1)
    m = re.search(r"(?m)^\s*name:\s*([^\s#]+)", text)
    if m:
        name = m.group(1).strip("'\"")

datasource = (
    {"type": "prometheus", "uid": uid}
    if uid else name
)

def panel(pid, title, expr, x, y, w=6, h=8, kind="timeseries"):
    return {
        "id": pid,
        "title": title,
        "type": kind,
        "datasource": datasource,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [{
            "refId": "A",
            "expr": expr,
            "legendFormat": "{{step}}" if "by (step)" in expr else "__auto",
        }],
        "fieldConfig": {"defaults": {}, "overrides": []},
        "options": {},
    }

panels = [
    panel(1, "累计分析请求", "skill_runner_requests_total", 0, 0, 6, 5, "stat"),
    panel(2, "成功请求", "skill_runner_requests_success_total", 6, 0, 6, 5, "stat"),
    panel(3, "失败请求", "skill_runner_requests_failed_total", 12, 0, 6, 5, "stat"),
    panel(4, "当前执行任务", "skill_runner_active_requests", 18, 0, 6, 5, "stat"),
    panel(5, "请求速率（每秒）",
          "rate(skill_runner_requests_total[5m])", 0, 5, 12, 8),
    panel(6, "各步骤 P95 耗时",
          'histogram_quantile(0.95, sum by (le,step) (rate(skill_runner_step_duration_seconds_bucket[5m])))',
          12, 5, 12, 8),
    panel(7, "步骤失败速率",
          "sum by (step) (rate(skill_runner_step_failed_total[5m]))",
          0, 13, 12, 8),
    panel(8, "最后一次成功时间",
          "skill_runner_last_success_timestamp_seconds", 12, 13, 12, 8),
]

dashboard = {
    "id": None,
    "uid": "skill-runner-monitoring",
    "title": "Skill Runner 执行监控",
    "tags": ["AI", "Skill Runner", "Prometheus"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 1,
    "refresh": "15s",
    "time": {"from": "now-6h", "to": "now"},
    "panels": panels,
}

out.write_text(
    json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8"
)
print("Dashboard 已生成：", out)
print("Prometheus datasource：", uid or name)
PY_DASH

python3 -m json.tool "$DASH" >/dev/null
echo "Dashboard JSON 检查通过"

# ---------------------------------------------------------
# 4. 检查 Prometheus 配置
# ---------------------------------------------------------

echo
echo "[4/7] 检查 Prometheus 配置..."

sudo docker exec monitoring-prometheus \
    promtool check config /etc/prometheus/prometheus.yml

# ---------------------------------------------------------
# 5. 重建 Skill Runner
# ---------------------------------------------------------

echo
echo "[5/7] 重建 Skill Runner..."

cd "$ROOT"
sudo docker compose up -d --build skill-runner

# 等待服务启动
READY=0
for i in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:8020/healthz >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 2
done

if [[ "$READY" != "1" ]]; then
    echo "错误：Skill Runner 健康检查失败"
    sudo docker logs --tail 80 minicpm5-skill-runner
    echo "备份位置：$BACKUP"
    exit 1
fi

# ---------------------------------------------------------
# 6. 验证指标并重启 Prometheus
# ---------------------------------------------------------

echo
echo "[6/7] 验证 Skill Runner 指标..."

curl -fsS http://127.0.0.1:8020/metrics \
    | grep -E '^skill_runner_(up|requests_total|active_requests|step_total)' \
    | head -20

echo
echo "重启 Prometheus 使配置生效..."
sudo docker restart monitoring-prometheus >/dev/null

sleep 5

sudo docker exec monitoring-prometheus \
    promtool check config /etc/prometheus/prometheus.yml

# ---------------------------------------------------------
# 7. 检查采集任务与 Dashboard 挂载
# ---------------------------------------------------------

echo
echo "[7/7] 最终检查..."

echo "========== Skill Runner =========="
curl -fsS http://127.0.0.1:8020/healthz
echo

echo "========== Prometheus Targets =========="
python3 - <<'PY_TARGET'
import json
import time
import urllib.request

url = "http://127.0.0.1:9090/api/v1/targets?state=active"

for attempt in range(12):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            data = json.load(r)

        targets = data.get("data", {}).get("activeTargets", [])
        found = [t for t in targets if t.get("labels", {}).get("job") == "skill-runner"]

        if found:
            for t in found:
                print("Job:", t["labels"].get("job"))
                print("Health:", t.get("health"))
                print("Scrape URL:", t.get("scrapeUrl"))
                print("Last Error:", t.get("lastError") or "无")
            if all(t.get("health") == "up" for t in found):
                print("Skill Runner 原生指标采集成功")
                break
        else:
            print("等待 Prometheus 发现 skill-runner...")
    except Exception as e:
        print("Prometheus 查询暂不可用：", e)

    time.sleep(5)
else:
    print("提示：采集任务尚未显示 UP，请检查 Prometheus Targets 页面")
PY_TARGET

echo
echo "========== Grafana Dashboard =========="
echo "文件：$DASH"

sudo docker inspect monitoring-grafana \
    --format '{{range .Mounts}}{{println .Source "=>" .Destination}}{{end}}' \
    | grep -E 'dashboards|grafana' || true

echo
echo "========== 安装完成 =========="
echo "备份目录：$BACKUP"
echo "Skill Runner: http://127.0.0.1:8020/"
echo "Metrics:      http://127.0.0.1:8020/metrics"
echo "Prometheus:   http://127.0.0.1:9090/"
echo "Grafana:      http://127.0.0.1:3001/"
echo "Dashboard UID: skill-runner-monitoring"
echo
echo "请在 Grafana 的 AI Monitoring 文件夹中查看："
echo "Skill Runner 执行监控"
