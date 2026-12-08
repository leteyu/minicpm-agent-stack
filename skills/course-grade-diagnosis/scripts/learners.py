"""学情分析：个体学生画像、分层与预警名单（纯标准库）。

输入来自 compute_stats 的 records 与 analysis_rows，输出可直接序列化，
挂在 stats["learners"] 下，供 docx 报告、HTML 看板和 report.json 共用。

判定全部是规则，不调用模型、不引入外部依赖；每条画像都带证据字段
（总分、分项、班内排名、触发标记），教师可以逐条回查。
"""

from __future__ import annotations

PASS_LINE = 60.0
EXCELLENT_LINE = 90.0

_LEVELS = ("拔尖", "良好", "达标", "预警", "未纳入")
_COMP_KEYS = (("usual", "平时"), ("experiment", "实验"), ("final", "期末"))


def _mean(values):
    return sum(values) / len(values) if values else 0.0


def _std(values):
    if not values:
        return 0.0
    m = _mean(values)
    return (sum((v - m) ** 2 for v in values) / len(values)) ** 0.5


def _level(total):
    if total is None:
        return "未纳入"
    if total >= EXCELLENT_LINE:
        return "拔尖"
    if total >= 80:
        return "良好"
    if total >= PASS_LINE:
        return "达标"
    return "预警"


def _advice(level, flags, comps, total):
    """把标记翻成一条可执行建议，避免空话。"""
    if level == "未纳入":
        return "核对原始表的分项缺失/越界，补录后重新统计"
    weak = min(comps, key=lambda k: (comps[k] if comps[k] is not None else -1))
    weak_name = dict(_COMP_KEYS)[weak]
    if level == "预警":
        return f"一对一谈话；优先补{weak_name}，安排 2 周补偿练习并小测复查"
    if "临界" in flags:
        return f"压线风险：优先补{weak_name}，目标提升 5 分，两周后复查"
    if any(f.startswith(weak_name) for f in flags):
        return f"{weak_name}明显低于班均：布置专项练习、面批并跟踪一次作业"
    if level == "拔尖":
        return "保持挑战任务（拓展题/竞赛/项目），避免重复性训练"
    if level == "良好":
        return f"稳住优势，补{weak_name}的薄弱点，冲击高分段"
    return f"保持节奏，重点补{weak_name}，关注分项均衡"


def _profile(rec, row, rank, percentile, comp_stats, class_label, idx):
    total = row["t"]
    comps = {"usual": row.get("usual"), "experiment": row.get("experiment"), "final": row.get("final")}
    flags = []
    if total < PASS_LINE:
        flags.append("总分低于及格线")
    elif total < 65:
        flags.append("临界")
    for key, name in _COMP_KEYS:
        v = comps.get(key)
        if v is None:
            continue
        st = comp_stats.get(key) or {}
        cm, cs = st.get("mean"), st.get("std")
        if v < PASS_LINE:
            flags.append(f"{name}不及格")
        elif cm is not None and cs and v < cm - 0.8 * cs:
            flags.append(f"{name}明显低于班均")
    vals = [v for v in comps.values() if v is not None]
    if len(vals) >= 2 and (max(vals) - min(vals)) >= 25:
        flags.append("分项不均衡")

    score = 0.0
    if total < PASS_LINE:
        score += 50
    elif total < 65:
        score += 28
    if percentile is not None and percentile >= 80:
        score += 10
    score += 10 * sum(1 for f in flags if f.endswith("不及格"))
    score += 6 * sum(1 for f in flags if f.endswith("低于班均"))
    if "分项不均衡" in flags:
        score += 8
    score = int(min(100, round(score)))
    risk_label = "高" if score >= 60 else ("中" if score >= 30 else "低")
    level = _level(total)
    return {
        "id": f"S{idx:02d}",
        "class": class_label or "",
        "record": rec["record"],
        "student_id": rec.get("student_id"),
        "total": total,
        "rank": rank,
        "percentile": percentile,
        "level": level,
        "risk": score,
        "risk_label": risk_label,
        "flags": flags,
        "components": {name: comps.get(key) for key, name in _COMP_KEYS},
        "advice": _advice(level, flags, comps, total),
    }


def _excluded_profile(rec, class_label, idx):
    return {
        "id": f"S{idx:02d}",
        "class": class_label or "",
        "record": rec["record"],
        "student_id": rec.get("student_id"),
        "total": None,
        "rank": None,
        "percentile": None,
        "level": "未纳入",
        "risk": 0,
        "risk_label": "待核对",
        "flags": ["分项缺失或越界，未纳入加权统计"],
        "components": {name: rec.get(name) for name in ("平时", "实验", "期末")},
        "advice": _advice("未纳入", [], {}, None),
    }


def _tiers(profiles):
    out = []
    for name in _LEVELS:
        ids = [p["id"] for p in profiles if p["level"] == name]
        out.append({"name": name, "count": len(ids), "ids": ids[:60]})
    return out


def _watchlist(profiles, limit=12):
    picked = [p for p in profiles if p["total"] is not None and p["risk_label"] in ("高", "中")]
    picked.sort(key=lambda p: (-p["risk"], p["total"] if p["total"] is not None else -1))
    return picked[:limit]


def _summary(profiles):
    n = len(profiles)
    inc = [p for p in profiles if p["total"] is not None]
    return {
        "n_profiles": n,
        "n_included": len(inc),
        "n_excluded": n - len(inc),
        "n_high_risk": sum(1 for p in inc if p["risk_label"] == "高"),
        "n_medium_risk": sum(1 for p in inc if p["risk_label"] == "中"),
        "n_fail": sum(1 for p in profiles if p["level"] == "预警"),
        "n_excellent": sum(1 for p in profiles if p["level"] == "拔尖"),
        "mean": round(_mean([p["total"] for p in inc]), 2) if inc else None,
    }


def build_learners(records, analysis_rows, pcts, stats, class_label=None):
    """单班/单文件：逐生画像 + 分层 + 预警名单。"""
    rows_by_rec = {r["record"]: r for r in analysis_rows}
    comp_values = {"usual": [], "experiment": [], "final": []}
    for r in analysis_rows:
        for k in comp_values:
            if r.get(k) is not None:
                comp_values[k].append(r[k])
    comp_stats = {k: {"mean": round(_mean(v), 2), "std": round(_std(v), 2)} for k, v in comp_values.items()}

    totals = sorted(r["t"] for r in analysis_rows)
    n = len(totals)
    profiles = []
    for i, rec in enumerate(records):
        _rec = {"record": i + 1, "student_id": rec.get("学号"),
                "平时": rec.get("平时"), "实验": rec.get("实验"), "期末": rec.get("期末")}
        row = rows_by_rec.get(i + 1)
        if row is None:
            profiles.append(_excluded_profile(_rec, class_label, len(profiles) + 1))
            continue
        t = row["t"]
        rank = 1 + sum(1 for x in totals if x > t)
        percentile = round(rank / n * 100, 1) if n else None
        profiles.append(_profile(_rec, row, rank, percentile, comp_stats, class_label, len(profiles) + 1))

    return {
        "count": len(profiles),
        "class_label": class_label or "",
        "components": comp_stats,
        "tiers": _tiers(profiles),
        "watchlist": _watchlist(profiles),
        "profiles": profiles,
        "summary": _summary(profiles),
        "note": "画像按“总分 + 分项短板 + 临界/均衡”规则生成；未纳入加权的记录单列，不计排名。",
    }


def aggregate(learner_blocks, class_labels=None):
    """多班级：合并各班画像，重排全年级名次后重新分层。"""
    merged = []
    for blk in learner_blocks:
        if not blk:
            continue
        merged.extend(blk.get("profiles") or [])
    if not merged:
        return None
    totals = sorted(p["total"] for p in merged if p["total"] is not None)
    n = len(totals)
    for p in merged:
        if p["total"] is None:
            p["rank"] = None
            p["percentile"] = None
        else:
            p["rank"] = 1 + sum(1 for x in totals if x > p["total"])
            p["percentile"] = round(p["rank"] / n * 100, 1)
    for i, p in enumerate(merged):
        p["id"] = f"S{i + 1:02d}"
    return {
        "count": len(merged),
        "class_label": "全部班级",
        "tiers": _tiers(merged),
        "watchlist": _watchlist(merged),
        "profiles": merged,
        "summary": _summary(merged),
        "note": "多班级合并画像：名次为全年级口径；未纳入加权的记录单列，不计排名。",
    }
