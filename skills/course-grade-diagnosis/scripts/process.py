"""过程性数据（可选列）：出勤、作业、实验完成度。

只从成绩表已有的列读取，不对接任何平台；缺列时 available=False。
输出过程指数与“过程性风险”名单，用于把预警从事后提前到可干预。
"""
import csv
import os
import re
import zipfile
import xml.etree.ElementTree as ET

import diagnostics as _d

ALIASES = {
    "attendance": ["出勤率", "出勤", "到课率", "考勤率", "出勤情况"],
    "absence": ["缺勤次数", "缺勤", "旷课次数", "旷课"],
    "late": ["迟到次数", "迟到"],
    "homework": ["作业均分", "作业成绩", "作业平均分", "平时作业", "作业分"],
    "submit": ["作业提交率", "作业提交", "提交率", "作业完成率", "作业上交率"],
    "experiment": ["实验完成度", "实验完成率", "实验完成", "实验进度"],
}


def _norm(s):
    return re.sub(r'[\s_\-—（）()]', '', str(s or "")).lower()


def detect(header):
    """返回 {逻辑名: 实际列名}。"""
    found = {}
    for h in header or []:
        n = _norm(h)
        for key, names in ALIASES.items():
            if key in found:
                continue
            if any(_norm(x) == n for x in names):
                found[key] = h
    return found


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        s = str(v).strip().replace("％", "%").replace(" ", "")
        if not s:
            return None
        m = re.match(r'^-?\d+(\.\d+)?%?$', s)
        if not m:
            return None
        x = float(s.rstrip("%"))
    return x


# 单项预警规则：阈值与文案的唯一来源（诊断 F19 与自检都从这里取，避免文案与实现漂移）
FLAG_RULES = [
    ("attendance", "出勤率低于 80%"),
    ("submit", "作业提交率低于 80%"),
    ("homework", "作业均分低于 60"),
    ("experiment", "实验完成度低于 70%"),
    ("absence", "缺勤 3 次及以上"),
]


def describe_rules():
    """返回 F19 的触发口径文案（五类单项任一命中）。"""
    return "、".join(t for _k, t in FLAG_RULES) + "，任一命中"


def _rate_checked(v):
    """把 0-1 或 0-100 统一为 0-100；越界/量纲不明返回 (None, 原因)，由调用方隔离披露。"""
    x = _num(v)
    if x is None:
        return None, None
    if x < 0 or x > 100:
        return None, f"越界（{x:g}，应在 0–1 或 0–100）"
    if 1 < x < 5:
        return None, f"量纲不明（{x:g}，介于 0–1 与 0–100 之间）"
    if x <= 1:
        x *= 100
    return x, None


def _rate(v, default_scale=100):
    return _rate_checked(v)[0]


def analyze(records, total_by_sid=None):
    # 列识别取所有记录的并集：不能只看第一条，否则前几条缺过程数据时整表会被误判为空
    keys = []
    for rec in records:
        for k in (rec.get("_proc") or {}):
            if k not in keys:
                keys.append(k)
    cols = detect(keys)
    if not cols:
        return {"available": False, "reason": "未发现过程性数据列（出勤率/缺勤次数/作业均分/作业提交率/实验完成度）"}

    rows = []
    issues = []

    def _add_issue(i, rec, column, value, reason):
        issues.append({
            "record": i + 1,
            "student_id": str(rec.get("学号") or ""),
            "column": column,
            "value": value,
            "reason": reason,
        })

    for i, rec in enumerate(records):
        raw = rec.get("_proc") or {}
        if not raw:
            continue

        def _val(key):
            if key not in cols:
                return None
            col = cols[key]
            got, why = _rate_checked(raw.get(col))
            if why:
                _add_issue(i, rec, col, raw.get(col), why)
            return got

        att = _val("attendance")
        if att is None and "absence" in cols:
            col = cols["absence"]
            a = _num(raw.get(col))
            if a is not None:
                if a < 0 or a > 100:
                    _add_issue(i, rec, col, raw.get(col), f"越界（{a:g}，缺勤次数应在 0–100）")
                else:
                    att = max(0.0, 100.0 - 5.0 * a)
        hw = _val("homework")
        sub = _val("submit")
        exp = _val("experiment")

        parts = [(att, 0.4), (hw if hw is not None else sub, 0.4), (exp, 0.2)]
        parts = [(v, w) for v, w in parts if v is not None]
        if not parts:
            continue
        wsum = sum(w for _v, w in parts)
        idx = sum(v * w for v, w in parts) / wsum

        flags = []
        if att is not None and att < 80:
            flags.append(f"出勤率 {att:.0f}%")
        if sub is not None and sub < 80:
            flags.append(f"作业提交率 {sub:.0f}%")
        if hw is not None and hw < 60:
            flags.append(f"作业均分 {hw:.0f}")
        if exp is not None and exp < 70:
            flags.append(f"实验完成度 {exp:.0f}%")
        if "absence" in cols:
            a = _num(raw.get(cols["absence"]))
            if a is not None and 3 <= a <= 100:
                flags.append(f"缺勤 {a:.0f} 次")
        t = (total_by_sid or {}).get(str(rec.get("学号")))
        rows.append({
            "record": i + 1,
            "student_id": str(rec.get("学号") or ""),
            "id": "",
            "class": rec.get("班级"),
            "index": round(idx, 1),
            "attendance": att,
            "homework": hw if hw is not None else sub,
            "experiment": exp,
            "total": t,
            "flags": flags,
            "advice": "",
            "at_risk": bool(flags),
        })

    if not rows:
        return {"available": False, "reason": "过程性列存在但没有可解析的数值"}

    total = len(records)
    parsed = len(rows)
    missing = total - parsed
    pct = round(parsed * 100.0 / total, 1) if total else 0.0
    bad_students = len({x["student_id"] for x in issues})
    coverage = {"total": total, "parsed": parsed, "missing": missing, "pct": pct}
    quality = {
        "total": total,
        "parsed": parsed,
        "missing": missing,
        "coverage": f"{parsed}/{total}",
        "coverage_pct": pct,
        "out_of_range_count": len(issues),
        "out_of_range_students": bad_students,
        "out_of_range_samples": issues[:10],
        "note": (f"过程性数据覆盖 {parsed}/{total} 人（{pct}%）；{missing} 人无可用过程数据，"
                 f"未纳入过程预警；{len(issues)} 个越界/量纲不明值已隔离，不参与计算。"),
    }

    idxs = [r["index"] for r in rows]
    pairs = [(r["index"], r["total"]) for r in rows if r["total"] is not None]
    corr = _d._pearson([p[0] for p in pairs], [p[1] for p in pairs]) if len(pairs) >= 5 else None
    by_class = {}
    for r in rows:
        c = r.get("class") or "（未分班）"
        by_class.setdefault(c, []).append(r["index"])
    at_risk = [r for r in rows if r["at_risk"]]
    limit = 25
    truncated = len(at_risk) > limit
    note = "过程指数 = 出勤40% + 作业40% + 实验20%（缺项按可得项归一）；仅用于过程性预警，不替代成绩结论。"
    if truncated:
        note += (f"预警名单共 {len(at_risk)} 人，报告仅列前 {limit} 人"
                 f"（完整名单见 report.json 的 process.at_risk_all）。")
    return {
        "available": True,
        "columns": cols,
        "coverage": coverage,
        "quality": quality,
        "index_mean": round(_d._mean(idxs), 1),
        "corr_total": round(corr, 3) if corr is not None else None,
        "at_risk_count": len(at_risk),
        "at_risk_total": len(at_risk),
        "at_risk_limit": limit,
        "at_risk_truncated": truncated,
        "at_risk": at_risk[:limit],
        "at_risk_all": at_risk,
        "by_class": {c: round(_d._mean(v), 1) for c, v in by_class.items()},
        "note": note,
    }


def _read_rows(path):
    """读取独立的出勤/作业/实验完成度表（csv/xlsx），返回二维字符串数组。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        for enc in ("utf-8-sig", "gbk", "utf-8"):
            try:
                with open(path, encoding=enc, newline="") as f:
                    return [r for r in csv.reader(f) if any((c or "").strip() for c in r)]
            except UnicodeDecodeError:
                continue
        raise ValueError("过程性数据 CSV 编码无法识别（请另存为 UTF-8）")
    if ext in (".xlsx", ".xlsm"):
        W = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        with zipfile.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root.findall(W + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(W + "t")))
            names = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
            if not names:
                raise ValueError("过程性数据 xlsx 中没有工作表")
            root = ET.fromstring(z.read(names[0]))
        rows = []
        for row in root.iter(W + "row"):
            cells = {}
            for c in row.findall(W + "c"):
                ref = c.get("r") or ""
                m = re.match(r"([A-Z]+)", ref)
                col = 0
                if m:
                    for ch in m.group(1):
                        col = col * 26 + (ord(ch) - 64)
                    col -= 1
                t = c.get("t")
                v = c.find(W + "v")
                if t == "inlineStr":
                    is_ = c.find(W + "is")
                    val = "".join(x.text or "" for x in is_.iter(W + "t")) if is_ is not None else ""
                elif t == "s" and v is not None:
                    val = shared[int(v.text)]
                else:
                    val = v.text if v is not None else ""
                cells[col] = val
            if cells:
                rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        return rows
    raise ValueError("过程性数据仅支持 .csv / .xlsx")


def merge_file(records, path):
    """把独立过程表按学号并入成绩记录；返回 {merged,total,warnings}。"""
    rows = _read_rows(path)
    if not rows:
        return {"merged": 0, "total": len(records), "warnings": ["过程性数据为空"]}
    header = rows[0]
    sid_idx = None
    for i, h in enumerate(header):
        if "学号" in str(h) or _norm(h) in ("studentid", "id", "学生编号"):
            sid_idx = i
            break
    if sid_idx is None:
        raise ValueError("过程性数据缺少「学号」列，无法与成绩表关联")
    cols = detect(header)
    col_idx = {k: header.index(v) for k, v in cols.items() if v in header}
    keep_idx = {i: header[i] for i in col_idx.values()}
    by_sid = {}
    for r in rows[1:]:
        if sid_idx >= len(r):
            continue
        sid = str(r[sid_idx] or "").strip()
        if not sid:
            continue
        by_sid[sid] = {keep_idx[i]: (r[i] if i < len(r) else None) for i in keep_idx}
    merged = 0
    for rec in records:
        sid = str(rec.get("学号") or "").strip()
        vals = by_sid.get(sid)
        if not vals:
            continue
        bucket = rec.setdefault("_proc", {})
        for k, v in vals.items():
            if v not in (None, ""):
                bucket[k] = v
        merged += 1
    warnings = []
    if merged == 0:
        warnings.append("过程性数据的学号与成绩表没有任何匹配，过程分析将不可用")
    elif merged < len(records):
        warnings.append(f"{len(records) - merged} 条成绩记录在过程性数据中无对应学号")
    return {"merged": merged, "total": len(records), "warnings": warnings}
