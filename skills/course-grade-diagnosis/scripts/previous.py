"""读取上一次运行结果，用于纵向复诊。

支持三种用户可能提供的文件：
  - report.json：精确（含总体、班级、逐生总分、知识点）
  - 报告 .docx：按固定表格结构提取总体/班级/分层（逐人不可得）
  - 看板 .html：读取内嵌的 dash-data（总体与分布；逐人编号不跨学期稳定）
只读，不写任何缓存；不做 OCR，不从正文叙述里猜数字。
"""
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _num(s):
    if s is None:
        return None
    m = re.search(r'-?\d+(?:\.\d+)?', str(s))
    return float(m.group(0)) if m else None


def _pct(s):
    v = _num(s)
    return v


def _docx_tables(path):
    with zipfile.ZipFile(path) as z:
        data = z.read("word/document.xml")
    root = ET.fromstring(data)
    tables = []
    for tbl in root.iter(W + "tbl"):
        rows = []
        for tr in tbl.findall(W + "tr"):
            cells = []
            for tc in tr.findall(W + "tc"):
                txt = "".join(t.text or "" for t in tc.iter(W + "t")).strip()
                cells.append(txt)
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _find_table(tables, *keys):
    for rows in tables:
        head = "".join(rows[0])
        if all(k in head for k in keys):
            return rows
    return None


def _from_docx(path):
    tables = _docx_tables(path)
    overall = {}
    core = _find_table(tables, "指标", "数值")
    if core:
        for r in core[1:]:
            if len(r) < 2:
                continue
            k, v = r[0], r[1]
            if "未纳入" in k:
                continue
            if "不及格率" in k:
                overall["fail_rate"] = _pct(v)
            elif "人数" in k:
                overall["count"] = int(_num(v) or 0)
            elif "均值" in k or "平均分" in k:
                overall["mean"] = _num(v)
            elif "中位数" in k:
                overall["median"] = _num(v)
            elif "标准差" in k:
                overall["std"] = _num(v)
            elif "及格率" in k:
                overall["pass_rate"] = _pct(v)
            elif "优秀率" in k:
                overall["excellent_rate"] = _pct(v)
    dist = _find_table(tables, "分数段", "人数", "占比")
    distribution = []
    if dist:
        for r in dist[1:]:
            if len(r) >= 2:
                distribution.append({"bucket": r[0], "count": int(_num(r[1]) or 0)})
    classes = {}
    cls = _find_table(tables, "班级", "均值")
    if cls:
        head = cls[0]
        try:
            i_mean = head.index("均值")
        except ValueError:
            i_mean = 2
        for r in cls[1:]:
            if not r or len(r) <= i_mean:
                continue
            cname = r[0]
            cnt = r[1] if "纳入" in "".join(head[:3]) else ""
            m = _num(cnt)
            classes[cname] = {"mean": _num(r[i_mean]), "count": int(m) if m else None}
    tiers = {}
    tier = _find_table(tables, "层次", "人数")
    if tier:
        for r in tier[1:]:
            if len(r) >= 2:
                tiers[r[0]] = int(_num(r[1]) or 0)
    return {
        "kind": "docx",
        "course_name": _guess_course(tables),
        "overall": overall or None,
        "classes": classes,
        "distribution": distribution,
        "tiers": tiers,
        "note": "docx 仅能提取总体/班级/分层，逐人对比需要 report.json",
    }


def _guess_course(tables):
    basic = _find_table(tables, "项目", "内容")
    if basic:
        for r in basic[1:]:
            if len(r) >= 2 and "课程名称" in r[0]:
                return r[1]
    return None


def _from_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        d = json.load(f)
    is_multi = d.get("mode") == "multi_class"
    overall = d.get("overall") if is_multi else d
    classes = d.get("classes") or {}
    students = {}
    for p in ((d.get("learners") or {}).get("profiles") or []):
        sid = str(p.get("student_id") or "")
        if sid and p.get("total") is not None:
            students[sid] = p.get("total")
    kp = {}
    kn = d.get("knowledge") or (overall or {}).get("knowledge") or {}
    for it in (kn.get("items") or []):
        kp[it.get("name")] = it.get("mean")
    return {
        "kind": "json",
        "course_name": d.get("course_name"),
        "class_label": d.get("class_label") or "",
        "overall": overall,
        "classes": classes,
        "distribution": (overall or {}).get("distribution"),
        "tiers": {t.get("name"): t.get("count") for t in ((d.get("learners") or {}).get("tiers") or [])},
        "students": students,
        "knowledge": kp,
        "config": d.get("config"),
        "timestamp": d.get("timestamp"),
        "mode": d.get("mode"),
    }


def _from_html(path):
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    m = re.search(r'id="dash-data"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(1))
    except Exception:
        return None
    base = d.get("baseline") or {}
    overall = {
        "mean": base.get("mean"),
        "pass_rate": base.get("pass"),
        "excellent_rate": base.get("excellent"),
        "std": base.get("std"),
        "distribution": base.get("dist"),
    }
    return {
        "kind": "html",
        "overall": overall,
        "classes": {},
        "note": "看板仅含总体与分布，班级/逐人对比需要 report.json",
    }


def load_previous(path):
    """返回标准化 dict；无法识别时返回 None。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return _from_json(path)
    if ext == ".docx":
        return _from_docx(path)
    if ext in (".html", ".htm"):
        return _from_html(path)
    return None
