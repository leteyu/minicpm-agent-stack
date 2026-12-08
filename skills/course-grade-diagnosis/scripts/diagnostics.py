#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学情诊断：从成绩统计结果生成结构诊断、归因发现与改进处方。

本模块只依赖标准库，输出为纯数据字典，供报告端（docx / HTML 看板）渲染。
设计原则：
- 所有结论必须挂证据（字段 + 数值），不写无依据的判断；
- 数据不足时明确降级（readiness），不臆测动机、参与度等无法观测的维度；
- 统计口径与 stats.py 的严格加权口径一致：只用分项齐全且有效的记录。
"""

import math
import re
import process as _process
from decimal import Decimal, ROUND_HALF_UP


def _r2(v):
    try:
        return str(Decimal(str(float(v))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (TypeError, ValueError):
        return str(v)

# 分项名称到内部键的映射（与 stats.py 的 parts / 配置键一致）
COMP_LABELS = [("usual", "平时"), ("experiment", "实验"), ("final", "期末")]


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def _std(xs):
    if not xs:
        return None
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = _mean(xs), _mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / math.sqrt(sxx * syy)


def _skew(xs):
    n = len(xs)
    if n < 3:
        return None
    m, s = _mean(xs), _std(xs)
    if not s:
        return None
    return sum(((x - m) / s) ** 3 for x in xs) / n


def _kurtosis(xs):
    n = len(xs)
    if n < 4:
        return None
    m, s = _mean(xs), _std(xs)
    if not s:
        return None
    return sum(((x - m) / s) ** 4 for x in xs) / n - 3.0


def _r_label(r):
    if r is None:
        return "样本不足"
    a = abs(r)
    if a >= 0.6:
        return "强"
    if a >= 0.4:
        return "中等"
    if a >= 0.2:
        return "偏弱"
    return "弱"


def _d_label(d):
    a = abs(d)
    if a >= 0.8:
        return "大"
    if a >= 0.5:
        return "中等"
    if a >= 0.2:
        return "小"
    return "极小"


def _difficulty_label(p):
    if p is None:
        return None
    if p >= 0.85:
        return "偏易"
    if p >= 0.70:
        return "适中"
    if p >= 0.60:
        return "偏难"
    return "过难"


def _disc_label(d):
    if d is None:
        return None
    if d >= 0.40:
        return "优秀"
    if d >= 0.30:
        return "良好"
    if d >= 0.20:
        return "尚可"
    return "偏低"


def _pct_label(r):
    if r is None:
        return "样本不足"
    if r >= 0.4:
        return "良好"
    if r >= 0.2:
        return "可接受"
    return "偏低"


def component_table(rows, pcts, all_rows=None):
    """分项描述统计 + 分项-总分相关（校正后区分度指标）。

    rows 为分项齐全的加权样本，用于相关系数 r（需要 r["t"]）；
    all_rows 为"任一分项有效"的全量记录，用于有效人数与描述统计，
    避免报告里分项人数（118）与加权人数（114）口径混用。
    """
    table = []
    totals = [r["t"] for r in rows]
    src = all_rows if all_rows is not None else rows
    for key, label in COMP_LABELS:
        pct = pcts.get(key, 0) or 0
        if pct <= 0:
            continue
        vals = [r[key] for r in src if r.get(key) is not None]
        if not vals:
            continue
        r_val = _pearson([r[key] for r in rows], totals)
        table.append({
            "key": key,
            "label": label,
            "pct": pct,
            "count": len(vals),
            "mean": round(_mean(vals), 2),
            "std": round(_std(vals), 2),
            "min": min(vals),
            "max": max(vals),
            "r_total": round(r_val, 3) if r_val is not None else None,
            "r_label": _r_label(r_val),
            "r_grade": _pct_label(r_val),
        })
    return table


def correlation_matrix(rows, pcts):
    """分项之间及分项与总分的 Pearson 相关矩阵（完整记录）。"""
    labels, keys = [], []
    for key, label in COMP_LABELS:
        if (pcts.get(key, 0) or 0) > 0 and any(r.get(key) is not None for r in rows):
            labels.append(label)
            keys.append(key)
    labels.append("总分")
    keys.append("t")
    matrix = []
    for a in keys:
        line = []
        for b in keys:
            vals = [(r[a], r[b]) for r in rows if r.get(a) is not None and r.get(b) is not None]
            if a == b:
                line.append(1.0)
            else:
                r = _pearson([x for x, _y in vals], [y for _x, y in vals]) if len(vals) >= 3 else None
                line.append(round(r, 3) if r is not None else None)
        matrix.append(line)
    return {"labels": labels, "values": matrix, "n": len(rows)}


def stacking(rows, pass_line=60):
    """及格线附近（pass_line-5 ≤ 总分 < pass_line）的堆积情况。"""
    lo = pass_line - 5
    band = [r for r in rows if lo <= r["t"] < pass_line]
    n = len(rows)
    pct = round(len(band) / n * 100, 2) if n else 0.0
    return {
        "band": f"{lo}-{pass_line}",
        "count": len(band),
        "pct": pct,
        "hit": len(band) >= 3 and pct >= 10.0,
        "threshold": "人数≥3 且占比≥10%",
    }


def distribution_shape(rows):
    totals = sorted(r["t"] for r in rows)
    sk = _skew(totals)
    ku = _kurtosis(totals)
    if sk is None:
        label = "样本不足"
    elif sk >= 0.5:
        label = "右偏（低分段集中）"
    elif sk <= -0.5:
        label = "左偏（高分段集中）"
    else:
        label = "近似对称"
    return {
        "skew": round(sk, 3) if sk is not None else None,
        "kurtosis": round(ku, 3) if ku is not None else None,
        "label": label,
    }


def class_effect(class_stats):
    """在班级数≥2 时，选均分差距最大（且人数≥5）的两班，比较均值差与 Cohen's d。"""
    if not class_stats or len(class_stats) < 2:
        return None
    candidates = [(k, v) for k, v in class_stats.items()
                  if (v.get("count") or 0) >= 5 and v.get("mean") is not None]
    if len(candidates) < 2:
        return None
    best = None
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            (na, sa), (nb, sb) = candidates[i], candidates[j]
            diff = abs(sa["mean"] - sb["mean"])
            if best is None or diff > best[0]:
                best = (diff, (na, sa), (nb, sb))
    (na, sa), (nb, sb) = best[1], best[2]
    n1, n2 = sa.get("count", 0), sb.get("count", 0)
    s1, s2 = sa.get("std") or 0, sb.get("std") or 0
    diff = round(sa["mean"] - sb["mean"], 2)
    pooled = math.sqrt(((n1 - 1) * s1 ** 2 + (n2 - 1) * s2 ** 2) / max(1, n1 + n2 - 2))
    d = round(diff / pooled, 2) if pooled else 0.0
    return {
        "a": na, "b": nb,
        "mean_a": sa["mean"], "mean_b": sb["mean"],
        "count_a": n1, "count_b": n2,
        "diff": diff,
        "d": d,
        "label": _d_label(d),
        "interpretation": f"{na} 比 {nb} 平均{'高' if diff >= 0 else '低'} {abs(diff)} 分，"
                          f"效应量 d={d}（{_d_label(d)}）",
    }


def _finding(fid, layer, severity, title, claim, evidence, confidence, action_hint=""):
    return {
        "id": fid,
        "layer": layer,
        "severity": severity,       # high / medium / info
        "title": title,
        "claim": claim,
        "evidence": evidence,       # [{"label":..., "value":..., "source":...}]
        "confidence": confidence,   # 高 / 中 / 低
        "action_hint": action_hint,
    }


def _sequence_gap_finding(sg):
    """序号断号 → 发现（F13）；无断号返回 None。多班级聚合后也复用它刷新。"""
    if not (sg or {}).get("count"):
        return None
    _unexplained = sg["count"] > sg.get("duplicate_count", 0)
    _dupnote = (f"另有 {sg.get('duplicate_count')} 个重复序号，可能是重新编号错误而非漏行；"
                if sg.get("duplicate_count") else "")
    return _finding(
        "F13", "L1", "high" if _unexplained else "medium",
        "记录序号不连续" + ("（建议核对名单）" if _unexplained else "（与重复序号相关）"),
        f"序号缺 {sg['count']} 个："
        + "、".join(str(x) for x in (sg.get("missing") or [])[:10])
        + f"；{_dupnote}当前实际读取 {sg.get('record_count')} 条记录，"
        "请与班级名单/教务系统核对是否漏读或重新编号。",
        [{"label": "序号断号", "value": f"{sg['count']} 个", "source": "sequence_gaps.count"},
         {"label": "实际记录数", "value": f"{sg.get('record_count')} 条", "source": "sequence_gaps.record_count"}],
        "高", ("核对原始表格是否删行/漏行；若该序号是按班级列异常/重复等已知口径主动剔除，"
         "请在报告中写明剔除依据，避免与漏行混淆；否则补齐后再出报告"),
    )


def apply_sequence_gaps(stats):
    """用聚合后的 sequence_gaps 刷新诊断中的 F13 与处方（多班级用）。原地修改 stats['diagnosis']。"""
    diag = stats.get("diagnosis")
    if not diag:
        return
    findings = [x for x in (diag.get("findings") or []) if x.get("id") != "F13"]
    presc = [x for x in (diag.get("prescriptions") or []) if x.get("id") != "P-F13"]
    f = _sequence_gap_finding(stats.get("sequence_gaps") or {})
    if f:
        findings.insert(0, f)
        presc.insert(0, {
            "id": "P-F13",
            "target": "数据治理",
            "action": "按序号逐行核对原始表格与班级名单，确认是否有删行、漏读或重复编号；补齐后再重跑统计",
            "basis": f"F13：序号断号 {stats.get('sequence_gaps', {}).get('count')} 个",
            "metric": "序号连续，实际记录数与名单一致",
            "timeline": "下次采集前",
        })
    diag["findings"] = findings
    diag["prescriptions"] = presc


def build_findings(stats, rows, parts_table, shape, stack):
    """按证据生成发现列表。stats 为 compute_stats 的输出字典。"""
    out = []
    n = stats.get("count") or 0
    if n == 0:
        return out

    # 1. 数据口径（教学发现之后呈现）
    we = (stats.get("weighted_excluded") or {}).get("count", 0)
    missing = stats.get("missing") or {}
    dirty = stats.get("dirty_records_excluded", 0)
    sg = stats.get("sequence_gaps") or {}
    if we or missing or dirty or sg.get("count"):
        bits = []
        if we:
            bits.append(f"{we} 条记录分项缺失/越界，未纳入加权总分")
        if missing:
            bits.append("缺失：" + "、".join(f"{k}{v}条" for k, v in missing.items()))
        if dirty:
            bits.append(f"{dirty} 条记录含越界成绩（已隔离）")
        if sg.get("count"):
            bits.append(f"序号断号 {sg['count']} 个，建议核对名单")
        out.append(_finding(
            "F1", "L1", "medium", (f"数据口径：{we} 条记录未纳入加权统计" if we else "数据口径影响统计范围"),
            "；".join(bits) + "。以下结论均基于纳入加权统计的记录。",
            [{"label": "原始记录数", "value": f"{stats.get('total_records')}", "source": "total_records"},
             {"label": "纳入统计人数", "value": f"{n}", "source": "count"},
             {"label": "未纳入加权", "value": f"{we}", "source": "weighted_excluded.count"}],
            "高", "补录缺失分项、核对越界值，统一下次采集模板",
        ))

    _f13 = _sequence_gap_finding(sg)
    if _f13:
        out.append(_f13)

    # 2. 区分度（整卷）
    disc = stats.get("discrimination") or {}
    D = disc.get("D")
    if D is not None and D < 0.2:
        out.append(_finding(
            "F2", "L2", "high", "整体区分度偏低",
            f"高低分组（各 {disc.get('group_n')} 人）均分差仅 {disc.get('high_mean')} − {disc.get('low_mean')}，"
            f"D={D}（{_disc_label(D)}）。当前分数较难把掌握程度不同的学生区分开。",
            [{"label": "高分组均值", "value": f"{disc.get('high_mean')}", "source": "discrimination.high_mean"},
             {"label": "低分组均值", "value": f"{disc.get('low_mean')}", "source": "discrimination.low_mean"},
             {"label": "区分度 D", "value": f"{D}（<0.20 为偏低）", "source": "discrimination.D"}],
            "高", "调整命题梯度与评分标准，增加中高难度任务",
        ))
    elif D is not None and D < 0.3:
        out.append(_finding(
            "F3", "L2", "medium", "区分度尚可但仍有提升空间",
            f"D={D}（{_disc_label(D)}），高分组与低分组均分差 {disc.get('high_mean')} − {disc.get('low_mean')}。",
            [{"label": "区分度 D", "value": f"{D}", "source": "discrimination.D"}],
            "中", "在综合题上增加分层设问",
        ))

    # 3. 及格线堆积
    if stack.get("hit"):
        out.append(_finding(
            "F4", "L2", "high", "及格线附近出现堆积",
            f"{stack['count']} 人（{stack['pct']}%）总分落在 {stack['band']} 分，"
            f"接近及格线，存在“压线通过/滑落”风险。",
            [{"label": "区间", "value": stack["band"], "source": "diagnosis.stacking.band"},
             {"label": "人数/占比", "value": f"{stack['count']} 人 / {stack['pct']}%", "source": "stacking"}],
            "高", "对该分段学生做补偿性练习或重测，核查评分尺度",
        ))

    # 4. 分项结构
    for p in parts_table:
        if p["r_total"] is not None and p["r_total"] < 0.2 and p["count"] >= 5:
            out.append(_finding(
                f"F5-{p['key']}", "L2", "medium", f"{p['label']}与总分相关性弱",
                f"{p['label']}项与加权总分的相关 r={p['r_total']}（{p['r_label']}），"
                f"说明该项得分高低与整体掌握程度关系不大，可能评分标准偏松或缺乏区分。",
                [{"label": f"{p['label']}均值", "value": f"{p['mean']}", "source": f"parts.{p['key']}.mean"},
                 {"label": "与总分相关 r", "value": f"{p['r_total']}", "source": f"diagnosis.components.{p['key']}.r_total"}],
                "中", f"复核{p['label']}评分标准，增加可区分的任务层次",
            ))

    # 5. 分布形态
    if shape.get("skew") is not None and abs(shape["skew"]) >= 0.5:
        out.append(_finding(
            "F6", "L2", "low" if shape["skew"] > 0 else "medium",
            "分数分布偏斜",
            f"偏度 {shape['skew']}，{shape['label']}。"
            + ("低分段人数偏多，需关注尾部学生。" if shape["skew"] > 0 else "高分段集中，注意区分高分段内部差异。"),
            [{"label": "偏度", "value": f"{shape['skew']}", "source": "diagnosis.shape.skew"},
             {"label": "分布形态", "value": shape["label"], "source": "diagnosis.shape.label"}],
            "中", "对尾部学生提供分层辅导",
        ))

    # 6. 双峰
    for a in stats.get("anomalies") or []:
        if a.get("type") == "双峰分布预警":
            out.append(_finding(
                "F7", "L2", "medium", "分布呈双峰，疑似分层",
                f"检测到双峰（{a.get('value')}），可能反映班级内存在明显分层或不同教学进度。",
                [{"label": "双峰指标", "value": a.get("value"), "source": "anomalies"}],
                "中", "按层次设计任务，或核查是否存在合班/重修混入",
            ))

    # 7. 总成绩一致性
    tc = stats.get("total_consistency") or {}
    if tc.get("checked") and tc.get("inconsistency_count", 0) > 0:
        out.append(_finding(
            "F8", "L1", "medium", "原始总成绩与分项重算不一致",
            f"{tc['inconsistency_count']} 条记录的总成绩与按构成比例重算值相差超过 1 分"
            f"（最大偏差 {tc.get('max_diff')} 分），可能有人工调分或录入误差。",
            [{"label": "不一致条数", "value": f"{tc['inconsistency_count']}", "source": "total_consistency.inconsistency_count"},
             {"label": "最大偏差", "value": f"{tc.get('max_diff')} 分", "source": "total_consistency.max_diff"}],
            "高", "复核调分记录并留痕；本报告以重算值为准",
        ))

    # 8. 整体难度
    p_total = (stats.get("difficulty") or {}).get("total_p")
    if p_total is not None and (p_total >= 0.85 or p_total < 0.6):
        out.append(_finding(
            "F9", "L2", "info", f"整体难度{_difficulty_label(p_total)}",
            f"难度系数 P={p_total}（{_difficulty_label(p_total)}），均值 {stats.get('mean')} 分。",
            [{"label": "难度 P", "value": f"{p_total}", "source": "difficulty.total_p"}],
            "高", "按课程目标校准命题难度",
        ))

    # 9. 中段集中（与区分度互证）
    dist = stats.get("distribution") or {}
    mid_count = ((dist.get("70-79") or {}).get("count", 0)
                 + (dist.get("80-89") or {}).get("count", 0))
    mid_pct = round(mid_count / n * 100, 1) if n else 0
    if mid_pct >= 75:
        out.append(_finding(
            "F11", "L2", "medium", "分数高度集中在中段",
            f"{mid_pct}% 的学生（{mid_count} 人）落在 70–89 分，两端稀疏；"
            "中段拥挤会削弱分数对掌握程度的区分能力。",
            [{"label": "70–89 分人数", "value": f"{mid_count} 人（{mid_pct}%）", "source": "distribution"},
             {"label": "优秀率", "value": f"{stats.get('excellent_rate')}%", "source": "excellent_rate"}],
            "高", "增加中高难度题与分层任务，把中段拉开",
        ))

    # 10. 高分段偏少
    exc_rate = stats.get("excellent_rate") or 0
    if exc_rate < 5 and (stats.get("pass_rate") or 0) >= 85:
        out.append(_finding(
            "F12", "L2", "info", "高分段偏少",
            f"优秀率仅 {exc_rate}%（≥90 分 {dist.get('90-100', {}).get('count', 0)} 人），"
            "高分段不足以支撑“拔尖”判断；如需识别拔尖学生，应补充挑战性任务或竞赛数据。",
            [{"label": "优秀率", "value": f"{exc_rate}%", "source": "excellent_rate"},
             {"label": "90 分以上", "value": f"{dist.get('90-100', {}).get('count', 0)} 人", "source": "distribution.90-100"}],
            "高", "设置拓展任务/加分项，避免只用一次考试识别拔尖",
        ))

    # 11. 课程目标/知识点达成度（仅在提供结构化大纲时）
    at = stats.get("attainment") or {}
    objs = [o for o in (at.get("objectives") or []) if o.get("mean") is not None]
    weak_obj = [o for o in objs if o["mean"] < 60]
    near_obj = [o for o in objs if 60 <= o["mean"] < 70]
    if weak_obj:
        out.append(_finding(
            "F14", "L3", "high", "课程目标达成度不足",
            "、".join(f"{o['id']}（{o['mean']}分）" for o in weak_obj) +
            f" 的平均达成度低于 60 分；按大纲的环节权重计算，相关目标未达成，需核对支撑环节与评分标准。",
            [{"label": f"目标 {o['id']}", "value": f"达成度 {o['mean']}，达成率 {o['rate']}%", "source": "attainment.objectives"}
             for o in weak_obj[:4]],
            "高", "逐目标核对支撑环节、评分标准与权重，对未达成目标安排补偿教学并复测",
        ))
    elif near_obj:
        out.append(_finding(
            "F14", "L3", "medium", "课程目标达成度偏低",
            "、".join(f"{o['id']}（{o['mean']}分）" for o in near_obj) +
            " 的平均达成度处于 60–70 分区间，属“基本达成”，仍需巩固。",
            [{"label": f"目标 {o['id']}", "value": f"达成度 {o['mean']}，达成率 {o['rate']}%", "source": "attainment.objectives"}
             for o in near_obj[:4]],
            "中", "对基本达成的目标增加针对性练习与形成性评价，下次复核达成度",
        ))
    kps = [k for k in (at.get("knowledge_points") or []) if k.get("mean") is not None]
    weak_kp = [k for k in kps if k["mean"] < 60]
    _kp_has_data = any(str(k.get("method") or "") == "成绩表知识点得分" for k in kps)
    _kp_lvl = "题级" if _kp_has_data else "环节级"
    if weak_kp and not _kp_has_data:
        out.append(_finding(
            "F15", "L3", "medium", "知识点掌握薄弱",
            "、".join(f"{k['id']}{('('+k['name']+')') if k.get('name') else ''}（{k['mean']}分）" for k in weak_kp[:5]) +
            f" 等 {len(weak_kp)} 个知识点的{_kp_lvl}得分率低于 60%，建议在复习课中重点回补。",
            [{"label": f"知识点 {k['id']}", "value": f"得分率 {k['mean']}，及格率 {k['rate']}%", "source": "attainment.knowledge_points"}
             for k in weak_kp[:5]],
            "中", "按薄弱知识点安排专题复习与变式练习，并在下次考核中复测",
        ))
    warns = at.get("warnings") or []
    unified = any("统一映射" in str(w) for w in warns)
    if unified and not kps:
        out.append(_finding(
            "F16", "L3", "info", "大纲未给“目标—环节”逐一映射",
            "大纲只给了目标条目与总评构成，未给每个目标对应的考核环节及权重；本次按总评构成统一映射到全部目标，"
            "各目标达成度相同，只能看“课程整体达成”，不能比较目标间强弱。",
            [{"label": "大纲提示", "value": str(w)[:80], "source": "attainment.warnings"} for w in warns[:2]],
            "中", "向任课教师确认每个目标对应的考核环节与权重，补进大纲后重算；确认前不要用目标间差异下结论",
        ))
    elif warns or (kps and any(not k.get("weights") for k in kps)):
        out.append(_finding(
            "F16", "L3", "info", "大纲映射不完整",
            "大纲存在未映射环节的知识点或权重归一提示；相关达成度只覆盖已映射部分，结论强度有限。",
            [{"label": "大纲提示", "value": str(w)[:80], "source": "attainment.warnings"} for w in warns[:3]],
            "中", "补齐每个知识点的支撑环节与权重后重新计算，未映射项不要外推结论",
        ))

    # 12. 知识点掌握（成绩表知识点列/长表；与大纲达成度互为补充）
    kn = stats.get("knowledge") or {}
    if kn.get("available"):
        items = [i for i in (kn.get("items") or []) if i.get("mean") is not None]
        weak = [i for i in items if i["mean"] < 60]
        if weak:
            out.append(_finding(
                "F17", "L2", "medium", "知识点得分偏低",
                "、".join(f"{i['name']}（{i['mean']}）" for i in weak[:5]) +
                f" 等 {len(weak)} 个知识点的平均得分率低于 60%，按知识点拆分后暴露出的薄弱面比总分更具体。",
                [{"label": i["name"], "value": f"得分率 {i['mean']}，及格率 {i['pass_rate']}%", "source": "knowledge.items"}
                 for i in weak[:5]],
                "中", "按薄弱知识点安排专题讲解与变式练习，并在形成性测验中复测",
            ))
        cov = kn.get("coverage") or {}
        if cov.get("missing"):
            _miss = [str(x) for x in cov["missing"]]
            _env = []
            for _k in ((stats.get("attainment") or {}).get("knowledge_points") or []):
                _kid = str(_k.get("id") or "")
                _knm = str(_k.get("name") or "")
                _hit = any(m == _kid or m == _knm or
                           (_kid and re.match(re.escape(_kid) + r"(?!\d)", m))
                           for m in _miss)
                if _hit and "环节" in str(_k.get("method") or ""):
                    _env.append(_k)
            _extra = ""
            if _env:
                _names = "、".join(str(x.get("name") or x.get("id")) for x in _env[:3])
                _extra = (f"其中 {len(_env)} 个知识点（{_names}）在第四章达成度表中按支撑环节加权给出了"
                          f"环节级推断（method=环节级映射）；该推断只代表所在考核环节的总体表现，"
                          f"不能替代题级得分，也不能据此判断这些知识点的题级掌握情况。")
            out.append(_finding(
                "F18", "L2", "low", "部分知识点没有题级成绩数据",
                "大纲中的 " + "、".join(_miss[:5]) +
                f" 等 {len(_miss)} 个知识点未在成绩表中出现，题级掌握情况无法判断。" + _extra,
                [{"label": "覆盖", "value": f"{cov.get('covered')}/{cov.get('expected')}", "source": "knowledge.coverage"}],
                "中", "补充对应考核数据，或明确这些知识点本轮不评价（环节级推断不能替代题级证据）",
            ))

    # 13. 过程性数据（出勤/作业/实验完成度）
    pr = stats.get("process") or {}
    if pr.get("available"):
        risk = pr.get("at_risk") or []
        _allrisk = pr.get("at_risk_all") or risk
        _ix = [r.get("index") for r in _allrisk if isinstance(r.get("index"), (int, float))]
        _cnt = int(pr.get("at_risk_count") or len(risk))
        if _cnt >= 3:
            _txt = (f"{_cnt} 名学生触发过程性单项预警（" + _process.describe_rules() + "）"
                    + (f"，其过程性指数区间 {min(_ix):.1f}–{max(_ix):.1f}" if _ix else "")
                    + f"（均值 {pr.get('index_mean')}）；这部分学生即使卷面尚可，也存在过程性投入不足的风险，建议优先约谈与补做。")
            _q = pr.get("quality") or {}
            if _q.get("missing"):
                _txt += (f" 过程性数据覆盖 {_q.get('coverage')} 人（{_q.get('coverage_pct')}%），"
                         f"{_q.get('missing')} 人无可用过程数据，未纳入本次预警。")
            if _q.get("out_of_range_count"):
                _txt += (f" 另有 {_q.get('out_of_range_count')} 个越界/量纲不明值已隔离，"
                         f"不参与过程指数计算（明细见 report.json 的 process.quality）。")
            if pr.get("at_risk_truncated"):
                _txt += " 报告只列前 10 人，report.json 的 process.at_risk 列前 25 人，完整名单见 process.at_risk_all。"
            out.append(_finding(
                "F19", "L4", "high", "过程性表现出现集中预警", _txt,
                [{"label": "过程性预警人数", "value": f"{_cnt} 人", "source": "process.at_risk_count"},
                 {"label": "过程性指数均值", "value": f"{pr.get('index_mean')}", "source": "process.index_mean"}],
                "高", "按名单逐人核对缺勤/欠交/实验未完成项，安排补做并记录",
            ))
        corr = pr.get("corr_total")
        if corr is not None and corr < 0.2:
            out.append(_finding(
                "F20", "L4", "medium", "过程性表现与考试成绩脱节",
                f"过程性指数与加权总分的相关 r={_r2(corr)}（弱相关）：平时投入与最终成绩关联不强，"
                "可能过程性评价标准偏松，或过程数据未真实反映学习投入。",
                [{"label": "过程-总分相关", "value": _r2(corr), "source": "process.corr_total"}],
                "中", "复核作业/实验评分标准，增加过程性任务与考试内容的一致性",
            ))

    out.extend(_history_findings(stats))

    return out


def _history_findings(stats):
    """仅纵向复诊（F21/F22），供 compute 阶段与 --history 附加阶段共用。"""
    out = []
    # 14. 与上期对比（纵向复诊）
    hc = stats.get("history_comparison") or {}
    if hc.get("available"):
        ov = hc.get("overall") or {}
        om = hc.get("overall_matched") or {}
        comp = bool(hc.get("composition_changed"))
        # 两期样本构成不同（人数变化/班级 unmatched）时，总体均值是不同群体的汇总，
        # 不能直接作为"进步/退步"结论；改用同一批可匹配学生的口径（P2②）。
        dm = om.get("delta_mean") if comp else ov.get("delta_mean")
        _emit21 = dm is not None and ((comp and dm <= -3) or ((not comp) and abs(dm) >= 3))
        if _emit21:
            trend = "上升" if dm > 0 else "下降"
            if comp and om.get("mean_now") is not None:
                claim = f"同一批可匹配学生均分较上期明显{trend}"
                ev = (f"同一批可匹配学生 {om.get('count')} 人，均分 {om.get('mean_now')}，上期 {om.get('mean_prev')}，"
                      f"变化 {dm:+.2f} 分；两期总体人数 {ov.get('count_prev')}→{ov.get('count_now')}，样本构成不同，"
                      f"总体均值不直接可比。")
            else:
                claim = f"与上期相比均分明显{trend}"
                ev = (f"本期均分 {ov.get('mean_now')}，上期 {ov.get('mean_prev')}，变化 {dm:+.2f} 分"
                      + (f"；及格率 {ov.get('pass_rate_now')}% vs {ov.get('pass_rate_prev')}%。" if ov.get("pass_rate_now") is not None else "。"))
            out.append(_finding(
                "F21", "L5", "medium" if dm < 0 else "low", claim,
                ev,
                [{"label": "均分", "value": f"{om.get('mean_now') if comp and om.get('mean_now') is not None else ov.get('mean_now')}"
                                             f"（上期 {om.get('mean_prev') if comp and om.get('mean_now') is not None else ov.get('mean_prev')}）",
                  "source": "history_comparison.overall_matched" if comp and om.get("mean_now") is not None else "history_comparison.overall"},
                 {"label": "变化", "value": f"{dm:+.2f}", "source": "history_comparison.overall_matched.delta_mean"
                  if comp and om.get("mean_now") is not None else "history_comparison.overall.delta_mean"}],
                "高", "结合本期教学调整核对变化来源；若为下降，优先排查过程性投入与命题难度",
            ))
        st = hc.get("students") or {}
        if st.get("decline"):
            names = "、".join(f"{p.get('sid_label') or '（未编号）'}（{p['delta']:+.1f}）" for p in st["decline"][:5])
            out.append(_finding(
                "F22", "L5", "medium", "个别学生较上期明显退步",
                f"{names}；与上期相比总分下降 3 分以上，建议逐人核查原因（出勤、作业、分项短板）。",
                [{"label": "退步学生", "value": names, "source": "history_comparison.students.decline"}],
                "中", "对退步学生做一对一原因核查，必要时安排补偿任务",
            ))

    return out


def append_history_findings(stats):
    """--history 在诊断之后附加时，补 F21/F22 与对应处方（幂等）。"""
    diag = stats.get("diagnosis")
    if not diag:
        return
    have = {f.get("id") for f in (diag.get("findings") or [])}
    new = [f for f in _history_findings(stats) if f.get("id") not in have]
    if not new:
        return
    diag.setdefault("findings", []).extend(new)
    diag.setdefault("prescriptions", []).extend(build_prescriptions(new, stats))


def build_prescriptions(findings, stats):
    """把发现映射为可执行处方（对象/动作/依据/验证指标/时间）。"""
    recipes = {
        "F1": ("数据治理", "补录缺失分项、核对越界值，统一采集模板；报告中同时标注原始记录数与纳入统计数", "纳入加权统计人数/原始记录数≥95%，且分项缺失归零"),
        "F13": ("数据治理", "按序号逐行核对原始表格与班级名单，确认是否有删行、漏读或重复编号；补齐后再重跑统计", "序号连续，实际记录数与名单一致"),
        "F14": ("课程/命题", "按大纲逐目标核对支撑环节与评分标准，对未达成目标安排补偿教学（专题讲解+变式练习），并明确下次复测方式", "相关目标达成度≥0.70，达成率≥80%"),
        "F15": ("课程/命题", "按薄弱知识点安排专题复习与变式练习，把知识点纳入形成性测验；保留未映射知识点并标注“待补映射”", "薄弱知识点得分率≥70%，且全部知识点完成环节映射"),
        "F16": ("课程/命题", "补齐每个知识点的支撑环节与权重，统一大纲模板；未映射项不得进入达成度结论", "映射覆盖率 100%，权重合计=100%"),
        "F2": ("课程/命题", "重做命题蓝图：增加应用/分析层题目，降低记忆题占比；统一评分细则", "下学期区分度 D≥0.30"),
        "F3": ("课程/命题", "在综合题中设置分层设问，让不同掌握程度的学生都能得分", "D 提升至 0.30 以上"),
        "F4": ("学生群体", "对及格线附近学生开展补偿性练习/重测，核查评分尺度是否过松", "该分段人数占比降至 10% 以下"),
        "F6": ("学生群体", "对低分尾部学生做分层辅导与作业面批", "低分段占比下降，均值提升"),
        "F7": ("教学组织", "核查是否合班/重修混入；按层次设计任务", "分布单峰化或分层教学记录完整"),
        "F8": ("数据治理", "复核人工调分记录并要求留痕；统一总成绩计算口径", "不一致条数归零"),
        "F9": ("课程/命题", "按课程目标校准难度，避免过易或过难", "难度 P 回到 0.70–0.85"),
        "F11": ("课程/命题", "增加中高难度与开放性任务，按掌握程度分层布置", "70–89 分占比降至 70% 以下，优秀率≥10%"),
        "F12": ("课程/命题", "设置拓展任务或加分项，建立拔尖学生识别通道", "优秀率≥10% 或形成拓展任务记录"),
        "F17": ("课程/命题", "按薄弱知识点安排专题讲解与变式练习，纳入形成性测验；保留知识点得分列以便复测", "薄弱知识点得分率≥70%"),
        "F18": ("数据治理", "补齐缺失知识点的考核数据，或在报告中明确本轮不评价", "知识点覆盖率≥90%"),
        "F19": ("学生群体", "按过程性预警名单逐人核对缺勤/欠交/实验完成度，安排补做并记录", "预警名单降至 3 人以下，过程性指数均值≥70"),
        "F20": ("课程/命题", "复核作业与实验评分标准，使过程性任务与考试内容对齐", "过程-总分相关 r≥0.30"),
        "F21": ("教学组织", "结合本期教学调整核对变化来源；下降时优先排查过程投入与命题难度", "下期均分回到上期水平或以上"),
        "F22": ("学生群体", "对退步学生做一对一原因核查，必要时安排补偿任务", "退步名单中 80% 恢复至上期水平"),
    }
    out = []
    for f in findings:
        key = f["id"].split("-")[0]
        if f["id"].startswith("F5-"):
            comp = f["id"].split("-")[1]
            label = {"usual": "平时", "experiment": "实验", "final": "期末"}.get(comp, comp)
            out.append({
                "id": f"P-{f['id']}",
                "target": f"{label}评分方案",
                "action": f"复核{label}评分标准：是否存在普遍高分、标准过宽或缺少区分度；增加分层任务与过程记录",
                "basis": f"{f['id']}（r={f['evidence'][-1]['value']}）",
                "metric": f"{label}与总分相关 r≥0.30",
                "timeline": "下学期开课前",
            })
            continue
        if key not in recipes:
            continue
        target, action, metric = recipes[key]
        out.append({
            "id": f"P-{f['id']}",
            "target": target,
            "action": action,
            "basis": f"{f['id']}：{f['title']}",
            "metric": metric,
            "timeline": "下学期" if key != "F8" else "本学期",
        })
    return out


def readiness(stats):
    has_parts = any((stats.get("parts", {}).get(k, {}).get("count", 0) or 0) > 0
                    for k in ("usual", "experiment", "final"))
    has_syl = bool(stats.get("attainment"))
    has_kp = bool((stats.get("knowledge") or {}).get("available"))
    has_proc = bool((stats.get("process") or {}).get("available"))
    has_hist = bool((stats.get("history_comparison") or {}).get("available"))
    layers = [
        {"id": "L1", "name": "结果性证据", "source": "成绩表（总分/分项）", "status": "available"},
        {"id": "L2", "name": "结构性证据", "source": "分项成绩" + (" + 知识点得分" if has_kp else ""),
         "status": "available" if (has_parts or has_kp) else "partial"},
        {"id": "L3", "name": "目标达成证据", "source": "课程大纲（目标—环节权重）" if has_syl else "课程大纲/课程目标",
         "status": "available" if has_syl else "missing",
         "need": "" if has_syl else "课程大纲（含课程目标与支撑关系）"},
        {"id": "L4", "name": "过程性证据", "source": "作业/考勤/实验完成度",
         "status": "available" if has_proc else "missing",
         "need": "" if has_proc else "过程数据列或历史学期成绩"},
        {"id": "L5", "name": "主观证据/纵向", "source": "学情问卷/访谈；历史学期成绩",
         "status": "partial" if has_hist else "missing",
         "need": "" if has_hist else "轻量学情问卷（可选）"},
    ]
    level = 4 if has_proc else (3 if has_syl else (2 if (has_parts or has_kp) else 1))
    return {
        "level": level,
        "label": f"L{level} " + ("过程归因" if level >= 4 else ("目标达成" if level >= 3 else ("结构诊断" if level >= 2 else "结果统计"))),
        "layers": layers,
        "statement": (
            "当前材料为一份成绩表：可做结果与结构诊断（分布、区分度、分项结构、班级差异），"
            "不能据此推断学习动机、参与度、抄袭等无法观测的行为。"
            + ("当前已提供课程大纲：可做环节级目标/知识点达成度，但仍不能定位到单题。"
               if has_syl else "补充课程大纲可解锁目标达成度；补充过程数据可做过程性归因。")
        ),
        "limits": [
            "无题级得分，不能定位到具体知识点/题目",
            "无过程数据，不能归因到出勤、作业提交等行为",
            "无课程目标，不能计算课程目标达成度" if not has_syl else "大纲只给到环节权重，不能定位到单题/单个知识点下的具体题目",
            "样本量与数据质量限制结论强度（见数据质量说明）",
        ],
    }


def compute_diagnostics(stats, rows, pcts, all_rows=None):
    """生成诊断块：分项结构、相关、堆积、形态、发现、处方、完备度。

    rows 为分项齐全的加权样本；all_rows 为任一分项有效的全量记录（分项表口径）。
    """
    parts_table = component_table(rows, pcts, all_rows)
    corr = correlation_matrix(rows, pcts)
    stack = stacking(rows)
    shape = distribution_shape(rows)
    findings = build_findings(stats, rows, parts_table, shape, stack)
    diagnosis = {
        "readiness": readiness(stats),
        "components": parts_table,
        "correlation": corr,
        "stacking": stack,
        "shape": shape,
        "class_effect": None,
        "findings": findings,
        "prescriptions": build_prescriptions(findings, stats),
        "n_complete": len(rows),
    }
    return diagnosis


def enrich_multi_class(out):
    """多班级场景：补班级效应量、对应发现与处方。原地修改 out['diagnosis']。"""
    diag = out.get("diagnosis")
    if not diag:
        return
    ce = class_effect(out.get("classes") or {})
    if not ce:
        return
    diag["class_effect"] = ce
    if abs(ce["d"]) >= 0.5:
        diag["findings"].append(_finding(
            "F10", "L2", "medium", "班际均分差异明显",
            f"{ce['a']} 与 {ce['b']} 的均分差 {ce['diff']} 分，效应量 d={ce['d']}（{ce['label']}）。"
            "在构成比例一致的前提下，这种差异更可能来自评分尺度或学情基础，而非偶然波动。",
            [{"label": f"{ce['a']} 均值", "value": f"{ce['mean_a']}", "source": f"classes.{ce['a']}.mean"},
             {"label": f"{ce['b']} 均值", "value": f"{ce['mean_b']}", "source": f"classes.{ce['b']}.mean"},
             {"label": "Cohen's d", "value": f"{ce['d']}（{ce['label']}）", "source": "diagnosis.class_effect.d"}],
            "中", "两班联合教研、统一评分尺度，对低分班做学情访谈",
        ))
        diag["prescriptions"].append({
            "id": "P-F10",
            "target": "班级/教研组",
            "action": "组织两班联合教研，核对评分细则与作业难度；对低分班抽样访谈，区分评分尺度与学情基础两类原因",
            "basis": f"F10：{ce['a']} vs {ce['b']}，d={ce['d']}",
            "metric": "下学期两班均分差缩小，d<0.2",
            "timeline": "下学期",
        })
