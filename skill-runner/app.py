#!/usr/bin/env python3
"""skill-runner：把 skills/ 下的技能脚本包装成受限的 HTTP 服务（仅标准库）。

- GET  /                      网页：上传成绩表 → 下载 Word 报告 / HTML 看板
- GET  /healthz               健康检查
- GET  /api/skills            已发现的技能（含 SKILL.md 的 name/description）
- GET  /skills/<name>.zip     把技能目录打成 zip（手机端 Python 可直接下载更新）
- POST /api/grade/analyze     multipart: files[]、usual_pct、experiment_pct、final_pct、semester、course、class_col
- GET  /api/jobs/<id>/<file>  下载产物

安全边界：只调用 course-grade-diagnosis 的固定子命令；参数一律以列表传给 subprocess（不经 shell）；
上传大小/类型受限；每个任务独立目录，超时自动清理；响应不含学生姓名之外的任何原始记录。
"""
import email.policy
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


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



SKILLS_DIR = Path(os.environ.get("SKILLS_DIR", "/skills")).resolve()
WORK_DIR = Path(os.environ.get("WORK_DIR", "/work")).resolve()
GRADE_SKILL = os.environ.get("GRADE_SKILL", "course-grade-diagnosis")
TOKEN = os.environ.get("RUNNER_TOKEN", "")
MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "20")) * 1024 * 1024
JOB_TTL = int(os.environ.get("JOB_TTL_MIN", "60")) * 60
STEP_TIMEOUT = int(os.environ.get("STEP_TIMEOUT_S", "180"))
ALLOWED_EXT = {".csv", ".xlsx", ".xls", ".tsv"}
ID_RE = re.compile(r"^[0-9a-f]{32}$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")
SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# report.json 含学号等中间数据，默认不提供下载；确需下钻追问时设置 EXPOSE_JSON=1
OUTPUT_FILES = ("report.docx", "dashboard.html") + (("report.json",) if os.environ.get("EXPOSE_JSON") == "1" else ())


# ---------------------------------------------------------------- 工具函数
def frontmatter(skill_md: Path) -> dict:
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return {}
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    out, key = {}, None
    for line in m.group(1).splitlines():
        km = re.match(r"^([A-Za-z_]+):\s*(.*)$", line)
        if km:
            key, val = km.group(1), km.group(2).strip()
            out[key] = "" if val in (">-", ">", "|") else val
        elif key and line.startswith(" "):
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def list_skills() -> list:
    res = []
    if SKILLS_DIR.is_dir():
        for d in sorted(SKILLS_DIR.iterdir()):
            md = d / "SKILL.md"
            if d.is_dir() and md.is_file():
                fm = frontmatter(md)
                res.append({"dir": d.name, "name": fm.get("name", d.name),
                            "description": fm.get("description", "")[:300],
                            "has_scripts": (d / "scripts").is_dir()})
    return res


def zip_skill(name: str) -> bytes:
    root = (SKILLS_DIR / name).resolve()
    if not SKILL_NAME_RE.match(name) or SKILLS_DIR not in root.parents or not (root / "SKILL.md").is_file():
        raise FileNotFoundError(name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root.parent)
            if p.is_file() and "__pycache__" not in p.parts and ".grade-tmp" not in p.parts:
                z.write(p, rel.as_posix())
    return buf.getvalue()


def parse_multipart(content_type: str, body: bytes):
    raw = b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    msg = BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    fields, files = {}, []
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            files.append((name, filename, payload))
        elif name:
            fields[name] = payload.decode("utf-8", "replace").strip()
    return fields, files


def run_step(args, cwd: Path, title: str):
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONIOENCODING": "utf-8", "MPLCONFIGDIR": "/tmp/mpl", "HOME": "/tmp",
           "LANG": "C.UTF-8"}
    try:
        r = subprocess.run([sys.executable, *args], cwd=cwd, env=env, capture_output=True,
                           text=True, timeout=STEP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"step": title, "code": -1, "tail": f"超时（>{STEP_TIMEOUT}s）", "stdout": ""}
    tail = "\n".join(l for l in (r.stderr or "").splitlines() if "findfont" not in l)[-600:]
    return {"step": title, "code": r.returncode, "tail": tail, "stdout": r.stdout}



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


def clean_text(v: str, limit: int) -> str:
    v = re.sub(r"[\x00-\x1f\x7f]", "", v or "").strip()
    return v[:limit]


def analyze(fields: dict, files: list) -> tuple:
    """返回 (http_status, payload)。"""
    skill = SKILLS_DIR / GRADE_SKILL
    stats_py, docx_py = skill / "scripts" / "stats.py", skill / "scripts" / "generate_docx.py"
    if not stats_py.is_file():
        return 503, {"error": f"技能未就绪：找不到 {GRADE_SKILL}/scripts/stats.py"}
    if not files:
        return 400, {"error": "请至少上传一个成绩文件（csv/xlsx）"}
    if len(files) > 12:
        return 400, {"error": "一次最多 12 个文件（每个文件视为一个班级）"}
    try:
        pct = {k: int(fields.get(k, d)) for k, d in (("usual_pct", 40), ("experiment_pct", 0), ("final_pct", 60))}
    except ValueError:
        return 400, {"error": "构成比例必须是整数"}
    if any(v < 0 or v > 100 for v in pct.values()) or sum(pct.values()) != 100:
        return 400, {"error": f"构成比例之和必须为 100，当前为 {sum(pct.values())}"}

    semester = clean_text(fields.get("semester", ""), 60)
    if not semester:
        return 400, {"error": "请填写学期，例如 2026-2027学年第一学期（报告落款需要，系统不会替你编造）"}

    job_id = uuid.uuid4().hex
    job = WORK_DIR / job_id
    (job / "in").mkdir(parents=True)
    saved = []
    for i, (_, fname, data) in enumerate(files, 1):
        ext = Path(fname).suffix.lower()
        if ext not in ALLOWED_EXT:
            shutil.rmtree(job, ignore_errors=True)
            return 400, {"error": f"不支持的文件类型: {ext or '无扩展名'}（仅 csv/xlsx）"}
        if not data:
            shutil.rmtree(job, ignore_errors=True)
            return 400, {"error": "上传的文件为空"}
        # 班级名依赖文件名：保留原文件名中的安全字符，避免脚本识别不到“xx班”
        stem = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", Path(fname).stem)[:40] or f"class{i}"
        p = job / "in" / f"{stem}{ext}"
        n = 1
        while p.exists():
            n += 1
            p = job / "in" / f"{stem}_{n}{ext}"
        p.write_bytes(data)
        saved.append(p.relative_to(job).as_posix())

    steps = []
    stats_args = [str(stats_py), "stats", *saved,
                  "--usual-pct", str(pct["usual_pct"]), "--experiment-pct", str(pct["experiment_pct"]),
                  "--final-pct", str(pct["final_pct"]),
                  "--output", "report.json", "--dashboard", "dashboard.html"]
    course = clean_text(fields.get("course", ""), 80)
    class_col = clean_text(fields.get("class_col", ""), 20)
    stats_args += ["--semester", semester]
    if class_col:
        stats_args += ["--class-col", class_col]
    steps.append(run_step(stats_args, job, "stats"))

    if steps[-1]["code"] == 0:
        d_args = [str(docx_py), "report.json", "-o", "report.docx", "--yes", "--semester", semester]
        if course:
            d_args += ["--course", course]
        steps.append(run_step(d_args, job, "docx"))
        steps.append(run_step([str(stats_py), "verify", "report.json", *saved], job, "verify"))

    ok = all(s["code"] == 0 for s in steps) and len(steps) == 3
    verify_match = None
    if len(steps) == 3 and steps[2]["code"] == 0:
        try:
            verify_match = bool(json.loads(steps[2]["stdout"]).get("match"))
        except ValueError:
            verify_match = None

    summary = {}
    try:
        rep = json.loads((job / "report.json").read_text(encoding="utf-8"))
        ov = rep.get("overall", rep)
        for k in ("count", "total_records", "mean", "median", "std", "pass_rate", "excellent_rate"):
            if k in ov:
                summary[k] = ov[k]
        summary["course_name"] = rep.get("course_name")
        summary["mode"] = rep.get("mode")
    except (OSError, ValueError):
        pass

    out_files = [{"name": n, "url": f"/api/jobs/{job_id}/{n}"} for n in OUTPUT_FILES if (job / n).is_file()]
    payload = {"job_id": job_id, "ok": ok, "verify_match": verify_match, "summary": summary, "files": out_files,
               "steps": [{"step": s["step"], "code": s["code"], "tail": s["tail"]} for s in steps],
               "note": f"产物保留 {JOB_TTL // 60} 分钟后自动删除；报告不含学生姓名。"}
    if verify_match is False:
        payload["warning"] = "数字复核未通过，请勿交付，检查 steps 中的差异"
    return (200 if ok else 422), payload


def cleanup_loop():
    while True:
        time.sleep(60)
        now = time.time()
        try:
            for d in WORK_DIR.iterdir():
                if d.is_dir() and ID_RE.match(d.name) and now - d.stat().st_mtime > JOB_TTL:
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


# ---------------------------------------------------------------- 网页
PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>学情分析小助手</title>
<style>
:root{--bg:#fff;--fg:#1f2430;--mut:#667085;--card:#f6f7f9;--bd:#d8dce3;--ac:#1d6fd0;--ok:#157347;--er:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e8ec;--mut:#98a2b3;--card:#1c2027;--bd:#323844;--ac:#5aa2f5;--ok:#4cc38a;--er:#f97066}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 system-ui,"PingFang SC","Noto Sans CJK SC",sans-serif}
main{max-width:720px;margin:0 auto;padding:24px 16px 64px}h1{font-size:22px;margin:0 0 4px}.mut{color:var(--mut)}
form,.res{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:16px;margin-top:16px}
label{display:block;margin:12px 0 4px;font-weight:600}input,button{font:inherit;color:inherit}
input[type=text],input[type=number],input[type=password],input[type=file]{width:100%;box-sizing:border-box;padding:8px;border:1px solid var(--bd);border-radius:8px;background:var(--bg)}
.row{display:flex;gap:12px}.row>div{flex:1}button{margin-top:16px;padding:10px 18px;border:0;border-radius:8px;background:var(--ac);color:#fff;cursor:pointer}
button:disabled{opacity:.5}.ok{color:var(--ok)}.er{color:var(--er)}a{color:var(--ac)}pre{white-space:pre-wrap;word-break:break-all}
</style></head><body><main>
<h1>学情分析小助手</h1><div class="mut">成绩在本机容器内处理，不上传到任何外部服务；产物自动过期删除。</div>
<form id="f"><label>成绩文件（csv / xlsx，多个文件视为多个班级）</label>
<input type="file" name="files" accept=".csv,.xlsx,.xls,.tsv" multiple required>
<div class="row"><div><label>平时 %</label><input type="number" name="usual_pct" value="40" min="0" max="100"></div>
<div><label>实验 %</label><input type="number" name="experiment_pct" value="0" min="0" max="100"></div>
<div><label>期末 %</label><input type="number" name="final_pct" value="60" min="0" max="100"></div></div>
<label>学期（必填）</label><input type="text" name="semester" placeholder="2026-2027学年第一学期" required>
<label>课程名（可选，不填则从表格标题行识别）</label><input type="text" name="course">
<label>访问令牌（服务端设置了才需要）</label><input type="password" id="tk" autocomplete="off">
<button id="b" type="submit">生成报告与看板</button></form>
<div id="out"></div>
<script>
const f=document.getElementById('f'),out=document.getElementById('out'),b=document.getElementById('b');
f.addEventListener('submit',async e=>{e.preventDefault();b.disabled=true;out.innerHTML='<div class="res">处理中…</div>';
const h={};const t=document.getElementById('tk').value;if(t)h['Authorization']='Bearer '+t;
try{const r=await fetch('/api/grade/analyze',{method:'POST',body:new FormData(f),headers:h});const j=await r.json();
let s='<div class="res">';
if(j.error){s+='<b class="er">'+esc(j.error)+'</b>'}else{
s+='<b class="'+(j.ok&&j.verify_match?'ok':'er')+'">'+(j.ok?(j.verify_match?'✓ 已生成，数字复核通过':'已生成，但复核未通过'):'处理失败')+'</b>';
const m=j.summary||{};s+='<p>'+['course_name','count','mean','pass_rate'].filter(k=>m[k]!=null).map(k=>({course_name:'课程',count:'纳入人数',mean:'均分',pass_rate:'及格率%'})[k]+'：'+esc(m[k])).join('　')+'</p>';
s+=(j.files||[]).map(x=>'<div><a href="#" data-u="'+x.url+'" data-n="'+x.name+'">下载 '+x.name+'</a></div>').join('');
if(!j.ok)s+='<pre>'+esc((j.steps||[]).map(x=>x.step+' → '+x.code+'\\n'+x.tail).join('\\n'))+'</pre>';
s+='<div class="mut">'+esc(j.note||'')+'</div>'}
out.innerHTML=s+'</div>';
out.querySelectorAll('a[data-u]').forEach(a=>a.onclick=async ev=>{ev.preventDefault();
const r2=await fetch(a.dataset.u,{headers:h});if(!r2.ok){alert('下载失败 '+r2.status);return}
const bl=await r2.blob();const u=URL.createObjectURL(bl);const l=document.createElement('a');l.href=u;l.download=a.dataset.n;l.click();setTimeout(()=>URL.revokeObjectURL(u),5000)});
}catch(err){out.innerHTML='<div class="res er">请求失败：'+esc(String(err))+'</div>'}b.disabled=false});
function esc(x){return String(x).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
</script></main></body></html>"""


# ---------------------------------------------------------------- HTTP
class H(BaseHTTPRequestHandler):
    server_version = "skill-runner/1.0"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % a))

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self, query):
        if not TOKEN:
            return True
        got = self.headers.get("Authorization", "")
        got = got[7:] if got.startswith("Bearer ") else self.headers.get("X-Token", "") or (query.get("token", [""])[0])
        return hmac.compare_digest(got.encode(), TOKEN.encode())

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = unquote(u.path)
        if path == "/healthz":
            ok = (SKILLS_DIR / GRADE_SKILL / "scripts" / "stats.py").is_file()
            return self._send(200 if ok else 503, {"ok": ok, "skill": GRADE_SKILL})
        if path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if path == "/metrics":
            return self._send(
                200,
                render_metrics(),
                "text/plain; version=0.0.4; charset=utf-8"
            )
        if not self._authed(q):
            return self._send(401, {"error": "需要访问令牌"})
        if path == "/api/skills":
            return self._send(200, list_skills())
        m = re.match(r"^/skills/([A-Za-z0-9_\-]{1,64})\.zip$", path)
        if m:
            try:
                data = zip_skill(m.group(1))
            except FileNotFoundError:
                return self._send(404, {"error": "技能不存在"})
            return self._send(200, data, "application/zip",
                              {"Content-Disposition": f'attachment; filename="{m.group(1)}.zip"'})
        m = re.match(r"^/api/jobs/([0-9a-f]{32})/([A-Za-z0-9_.\-]{1,40})$", path)
        if m and m.group(2) in OUTPUT_FILES:
            p = WORK_DIR / m.group(1) / m.group(2)
            if p.is_file():
                ct = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      "html": "text/html; charset=utf-8", "json": "application/json"}[p.suffix[1:]]
                extra = {"Content-Disposition": f'attachment; filename="{p.name}"'}
                if p.suffix == ".html":  # 看板是脱敏单文件；下载展示，禁止在本站源下执行脚本
                    extra["Content-Security-Policy"] = "sandbox"
                return self._send(200, p.read_bytes(), ct, extra)
        return self._send(404, {"error": "未找到"})

    def do_POST(self):
        u = urlparse(self.path)
        if unquote(u.path) != "/api/grade/analyze":
            return self._send(404, {"error": "未找到"})
        if not self._authed(parse_qs(u.query)):
            return self._send(401, {"error": "需要访问令牌"})
        ctype = self.headers.get("Content-Type", "")
        if not ctype.startswith("multipart/form-data"):
            return self._send(415, {"error": "请使用 multipart/form-data 上传"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send(400, {"error": "Content-Length 无效"})
        if length <= 0 or length > MAX_UPLOAD:
            return self._send(413, {"error": f"上传大小需在 1 字节到 {MAX_UPLOAD // 1048576} MB 之间"})
        fields, files = parse_multipart(ctype, self.rfile.read(length))
        files = [f for f in files if f[0] in ("files", "file")]
        try:
            code, payload = analyze(fields, files)
        except Exception as e:  # 不把堆栈暴露给客户端
            sys.stderr.write(f"analyze error: {e!r}\n")
            code, payload = 500, {"error": "服务内部错误，请查看容器日志"}
        self._send(code, payload)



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


def main():
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=cleanup_loop, daemon=True).start()
    port = int(os.environ.get("PORT", "8000"))
    print(f"[skill-runner] 监听 :{port}  skills={SKILLS_DIR}  token={'on' if TOKEN else 'off'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    main()
