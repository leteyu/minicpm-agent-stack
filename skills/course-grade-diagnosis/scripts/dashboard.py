#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""学情看板：把 stats.py 的统计与诊断结果渲染为单文件 HTML。

设计约束：
- 单文件、零外部依赖（不引用 CDN/字体/图片），双击即可打开，断网可用；
- 内嵌脱敏记录（S01…，不含姓名/学号），供 What-if 组件在浏览器端重算；
- 无 JS 时仍可阅读全部静态结论（KPI/图表/发现/处方），JS 仅增强模拟；
- 所有数字来自 report.json 的同一份统计结果，看板不重新解释口径。
"""

import json
import html as _html
from decimal import Decimal, ROUND_HALF_UP
import os
import time

import path_guard


def _h(s):
    """HTML 转义。"""
    return _html.escape("" if s is None else str(s), quote=True)


def _num(x, nd=2):
    if x is None:
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return _h(x)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    q = Decimal("1").scaleb(-nd)
    return str(Decimal(str(v)).quantize(q, rounding=ROUND_HALF_UP))


def _svg_bars(dist, n, width=640, height=220):
    """静态分布柱状图（SVG，无外部依赖）。"""
    if not dist or not n:
        return '<p class="muted">无分布数据</p>'
    labels = list(dist.keys())
    counts = [dist[k].get("count", 0) for k in labels]
    maxc = max(counts) or 1
    pad_l, pad_b, pad_t = 34, 34, 10
    plot_w = width - pad_l - 10
    plot_h = height - pad_b - pad_t
    bw = plot_w / max(1, len(labels))
    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" aria-label="成绩分布">']
    for gy in range(0, 3):
        y = pad_t + plot_h * gy / 2
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width-10}" y2="{y:.1f}" class="grid"/>')
    for i, (lab, c) in enumerate(zip(labels, counts)):
        bh = plot_h * c / maxc
        x = pad_l + i * bw + bw * 0.18
        y = pad_t + plot_h - bh
        w = bw * 0.64
        cls = "bar hi" if str(lab).startswith("90") else "bar"
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{bh:.1f}" rx="2" class="{cls}"><title>{_h(lab)}：{c}人</title></rect>')
        parts.append(f'<text x="{x+w/2:.1f}" y="{y-4:.1f}" class="val" text-anchor="middle">{c or ""}</text>')
        parts.append(f'<text x="{x+w/2:.1f}" y="{height-12}" class="lab" text-anchor="middle">{_h(str(lab).split("-")[0])}</text>')
    parts.append(f'<text x="4" y="{pad_t+4}" class="lab">人</text>')
    parts.append(f'<text x="{width-8}" y="{height-2}" class="lab" text-anchor="end">分数段</text>')
    parts.append("</svg>")
    return "".join(parts)


def _svg_class_bars(classes):
    if not classes:
        return '<p class="muted">单班级数据，无班级对比</p>'
    rows = []
    for name, st in classes.items():
        m = st.get("mean") or 0
        rows.append(
            f'<div class="cbar"><span class="cname">{_h(name)}</span>'
            f'<div class="ctrack"><div class="cfill" style="width:{min(100, max(0, float(m))):.1f}%"></div></div>'
            f'<span class="cval">{_num(m, 1)}</span></div>'
        )
    return '<div class="cbars">' + "".join(rows) + "</div>"


def _heat(v):
    """相关系数热力背景色。"""
    if v is None:
        return "#f6f7f9"
    a = min(1.0, abs(float(v)))
    if v >= 0:
        return f"rgba(31,111,235,{0.08 + 0.42 * a:.2f})"
    return f"rgba(217,72,15,{0.08 + 0.42 * a:.2f})"


def _corr_table(corr):
    labels = corr.get("labels") or []
    values = corr.get("values") or []
    if not labels:
        return '<p class="muted">分项不足，无法计算相关矩阵</p>'
    head = "<tr><th></th>" + "".join(f"<th>{_h(l)}</th>" for l in labels) + "</tr>"
    rows = []
    for i, lab in enumerate(labels):
        cells = []
        for j in range(len(labels)):
            v = values[i][j] if i < len(values) and j < len(values[i]) else None
            txt = "1" if i == j else (f"{v:.2f}" if v is not None else "—")
            cells.append(f'<td style="background:{_heat(v)}">{txt}</td>')
        rows.append(f"<tr><th>{_h(lab)}</th>" + "".join(cells) + "</tr>")
    return f'<table class="matrix"><thead>{head}</thead><tbody>{"".join(rows)}</tbody></table>'


def _finding_cards(findings):
    if not findings:
        return '<p class="muted">未触发诊断规则：当前数据未发现需要特别提示的结构问题。这同样是一条结论，不代表“没有问题”。</p>'
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    data_ids = {"F1", "F13"}
    fs = sorted(findings, key=lambda f: (order.get(f.get("severity"), 9),
                                         1 if f.get("id") in data_ids else 0))
    cards = []
    for f in fs:
        sev = f.get("severity", "info")
        ev = "".join(
            f'<tr><td>{_h(e.get("label"))}</td><td><code>{_h(e.get("value"))}</code></td>'
            f'<td class="muted">{_h(e.get("source"))}</td></tr>'
            for e in (f.get("evidence") or [])
        )
        cards.append(
            f'<article class="finding {sev}">'
            f'<div class="tag {sev}">{ {"high":"高","medium":"中","low":"低","info":"提示"}.get(sev, sev) }</div>'
            f'<h3>{_h(f.get("title"))}</h3>'
            f'<p>{_h(f.get("claim"))}</p>'
            f'<details><summary>查看证据（{len(f.get("evidence") or [])} 条，置信度：{_h(f.get("confidence"))}）</summary>'
            f'<table class="evi"><thead><tr><th>证据</th><th>数值</th><th>来源字段</th></tr></thead><tbody>{ev}</tbody></table>'
            f'</details>'
            f'<p class="hint">建议动作：{_h(f.get("action_hint"))}</p>'
            f'</article>'
        )
    return "".join(cards)


def _rx_table(rxs):
    if not rxs:
        return '<p class="muted">暂无处方</p>'
    rows = "".join(
        f"<tr><td>{_h(r.get('target'))}</td><td>{_h(r.get('action'))}</td>"
        f"<td class='muted'>{_h(r.get('basis'))}</td><td>{_h(r.get('metric'))}</td><td>{_h(r.get('timeline'))}</td></tr>"
        for r in rxs
    )
    return ('<table class="rx"><thead><tr><th>对象</th><th>动作</th><th>依据</th>'
            '<th>验证指标</th><th>时间</th></tr></thead><tbody>' + rows + "</tbody></table>")


def _readiness(read):
    if not read:
        return ""
    layers = read.get("layers", [])
    have = [l for l in layers if l.get("status") == "available"]
    opt = [l for l in layers if l.get("status") != "available"]
    chips = "".join(
        f'<div class="ev"><span class="evdot"></span><div class="evtx">'
        f'<b>{_h(l.get("id"))} {_h(l.get("name"))}</b>'
        f'<span>{_h(l.get("source") or "")}</span></div></div>'
        for l in have) or '<p class="muted">未识别到可用证据层</p>'
    opt_rows = "".join(
        f'<div class="optrow"><b>{_h(l.get("id"))} {_h(l.get("name"))}</b>'
        f'<span>{_h((l.get("need") or "").replace("需补充：", ""))}</span><em>可选</em></div>'
        for l in opt)
    opt_block = (f'<div class="optbox"><div class="sub">可选增强<span class="sub2">不影响本次结论</span></div>'
                 f'{opt_rows}</div>') if opt_rows else ""
    limits = "".join(f"<li>{_h(x)}</li>" for x in read.get("limits", []))
    return (f'<div class="evhave"><div class="sub">本次分析已具备</div>{chips}</div>'
            f'{opt_block}'
            f'<p class="note">{_h(read.get("statement"))}</p>'
            f'<details><summary>边界说明（本看板不做什么）</summary><ul class="limits">{limits}</ul></details>')


def _quality(overall, stats):
    total = overall.get("total_records") or 0
    n = overall.get("count") or 0
    rate = (n / total * 100.0) if total else 0.0
    if rate >= 95:
        tone, label = "ok", "可用性良好"
    elif rate >= 85:
        tone, label = "warn", "需关注"
    else:
        tone, label = "bad", "可用性偏低"
    scope = [("原始记录", f"{total} 条"), ("纳入加权统计", f"{n} 人")]
    we = overall.get("weighted_excluded") or {}
    if we.get("count"):
        scope.append(("未纳入", f"{we['count']} 人（分项缺失或越界，不参与加权）"))
    cleaned = []
    miss = overall.get("missing") or {}
    if miss:
        cleaned.append(("缺失单元格", "、".join(f"{k} {v}" for k, v in miss.items())))
    dirty = overall.get("dirty_records_excluded") or 0
    if dirty:
        cleaned.append(("越界成绩", f"{dirty} 条，已隔离"))
    nn = overall.get("non_numeric") or {}
    if nn.get("count"):
        cleaned.append(("非数值成绩", f"{nn['count']} 处，已剔除"))
    tc = overall.get("total_consistency") or {}
    if tc.get("checked"):
        inc = tc.get("inconsistency_count", 0)
        cleaned.append(("总成绩核对", "一致" if not inc else
                        f"{inc} 条不一致，已按分项重算"
                        + (f"（最大偏差 {tc.get('max_diff')}）" if tc.get("max_diff") else "")))
    sid = overall.get("student_id_issues") or {}
    if sid.get("count"):
        cleaned.append(("学号格式", f"{sid['count']} 条，已标注"))
    ds = overall.get("duplicate_student_ids") or {}
    if ds.get("count"):
        cleaned.append(("学号重复", f"{ds['count']} 个"))
    norm = stats.get("normalization") or overall.get("normalization") or {}
    if norm.get("fullwidth_normalized"):
        cleaned.append(("全角数字", f"{norm['fullwidth_normalized']} 处，已归一"))
    if norm.get("percent_normalized"):
        cleaned.append(("百分号", f"{norm['percent_normalized']} 处，已归一"))
    if stats.get("aux_rows_skipped"):
        cleaned.append(("表尾备注", f"{stats['aux_rows_skipped']} 行，已剔除"))
    sg = overall.get("sequence_gaps") or stats.get("sequence_gaps") or {}
    if sg.get("count"):
        nums = "、".join(str(x) for x in (sg.get("missing") or [])[:8])
        cleaned.append(("序号断号", f"{sg['count']} 处" + (f"（缺号 {nums}）" if nums else "") + "，已标注"))
    rows = "".join(f'<div class="qrow"><span>{_h(k)}</span><b>{_h(v)}</b></div>' for k, v in scope)
    crows = "".join(f'<div class="qrow"><span>{_h(k)}</span><b>{_h(v)}</b></div>' for k, v in cleaned) \
        or '<div class="qrow"><span>数据清洗</span><b>无需处理</b></div>'
    return (f'<div class="qsum"><div><b>{n}</b><span> / {total} 条纳入</span></div>'
            f'<span class="pill {tone}">{label} {rate:.1f}%</span></div>'
            f'<div class="qsec">范围</div><div class="qlist">{rows}</div>'
            f'<div class="qsec">清洗与核对<span>均已处理或标注</span></div>'
            f'<div class="qlist">{crows}</div>')


def _kpi(label, value, sub="", tone=""):
    return (f'<div class="kpi {tone}"><div class="kv">{value}</div>'
            f'<div class="kl">{_h(label)}</div><div class="ks">{_h(sub)}</div></div>')


def _evidence_table(rows, pcts, baseline_totals=None, limit=300):
    if not rows:
        return '<p class="muted">无可展示记录</p>'
    trs = []
    pair = (("u", pcts.get("usual", 0)), ("e", pcts.get("experiment", 0)), ("f", pcts.get("final", 0)))
    for i, r in enumerate(rows[:limit]):
        cls = r.get("cls") or r.get("c") or "—"
        rid = r.get("id") or r.get("i") or f"S{i+1:02d}"
        t = r.get("t")
        if t is None:
            active = [(k, pct) for k, pct in pair if (pct or 0) > 0]
            vals_ok = all(r.get(k) is not None and 0 <= r.get(k) <= 100 for k, _ in active)
            t = round(sum(r.get(k) * pct for k, pct in active) / 100.0, 1) if vals_ok and active else None
        trs.append(
            f'<tr><td><code>{_h(rid)}</code></td><td>{_h(cls)}</td>'
            f'<td>{_num(r.get("u"), 1)}</td><td>{_num(r.get("e"), 1)}</td><td>{_num(r.get("f"), 1)}</td>'
            f'<td><b>{_num(t, 1)}</b></td></tr>'
        )
    more = f'<p class="muted">仅展示前 {limit} 条（共 {len(rows)} 条）。</p>' if len(rows) > limit else ""
    return ('<table class="records"><thead><tr><th>脱敏编号</th><th>班级</th><th>平时</th>'
            '<th>实验</th><th>期末</th><th>加权总分</th></tr></thead><tbody>'
            + "".join(trs) + "</tbody></table>" + more)


def _components_table(comps):
    if not comps:
        return '<p class="muted">无分项数据</p>'
    rows = "".join(
        f"<tr><td>{_h(c['label'])}</td><td>{_num(c['pct'], 0)}%</td><td>{c['count']}</td>"
        f"<td>{_num(c['mean'])}</td><td>{_num(c['std'])}</td><td>{_num(c['min'],0)}–{_num(c['max'],0)}</td>"
        f"<td>{_num(c['r_total'],3)} <span class='muted'>（{_h(c['r_label'])}）</span></td></tr>"
        for c in comps
    )
    return ('<table class="comp"><thead><tr><th>分项</th><th>占比</th><th>有效人数</th><th>均值</th>'
            '<th>标准差</th><th>范围</th><th>与总分相关 r</th></tr></thead><tbody>' + rows + "</tbody></table>")


def _sliders(pcts):
    comps = [("u", "平时", pcts.get("usual", 0) or 0),
             ("e", "实验", pcts.get("experiment", 0) or 0),
             ("f", "期末", pcts.get("final", 0) or 0)]
    out = []
    for key, label, val in comps:
        disabled = " disabled" if (val or 0) <= 0 else ""
        v = int(val or 0)
        out.append(
            f'<div class="slider"><label for="num-{key}">{_h(label)}</label>'
            f'<input type="range" id="sl-{key}" min="0" max="100" step="1" value="{v}" data-key="{key}"{disabled}>'
            f'<input type="number" class="wnum" id="num-{key}" min="0" max="100" step="1" value="{v}"{disabled}>'
            f'<span class="pct">%</span></div>'
        )
    out.append('<div class="wsum">三项合计 <b id="wsum">100</b>% <span id="wtip" class="muted">调整至 100% 自动重算</span></div>')
    out.append('<div class="wbtns"><button id="wreset" type="button" class="ghost">重置为本次构成</button></div>')
    return "".join(out)


def _paginate_class_data(records):
    """供 JS 使用的记录（只含分量与班级，不含姓名/学号）。"""
    out = []
    for r in records:
        out.append({
            "i": r.get("id"), "c": r.get("cls"),
            "u": r.get("u"), "e": r.get("e"), "f": r.get("f"),
        })
    return out



def _attain_html(stats):
    """课程目标/知识点达成度（仅提供大纲时渲染）。"""
    at = (stats or {}).get("attainment") or {}
    objs = at.get("objectives") or []
    if not objs:
        return ""
    rows = []
    for o in objs:
        m = o.get("mean")
        pct = 0 if m is None else max(0, min(100, m))
        cls = {"达成": "ok", "基本达成": "warn", "未达成": "bad"}.get(o.get("level"), "warn")
        w = "、".join("%s %g%%" % ({"usual": "平时", "experiment": "实验", "final": "期末"}.get(k, k), v * 100)
                      for k, v in (o.get("weights") or {}).items())
        rows.append(
            '<div class="orow"><div class="oid">%s</div>'
            '<div class="odesc">%s<br><span class="muted">%s</span></div>'
            '<div class="otrack"><div class="ofill %s" style="width:%.0f%%"></div></div>'
            '<div class="oval">%s</div>'
            '<div class="olevel"><span class="pill %s">%s</span></div></div>'
            % (o.get("id"), o.get("desc") or "—", w, cls, pct,
               _num(m, 1) if m is not None else "—", cls, o.get("level") or "—")
        )
    all_kps = at.get("knowledge_points") or []
    kps = [k for k in all_kps if k.get("mean") is not None]
    outline_kps = [k for k in all_kps if k.get("mean") is None]
    kp_html = ""
    if not kps and outline_kps:
        items = "".join("<li>%s %s%s</li>" % (k.get("id"), _h(k.get("name") or ""),
                                              ("（%g 学时）" % k["hours"]) if k.get("hours") else "")
                        for k in outline_kps[:12])
        kp_html = ('<div class="card" style="margin-top:16px"><h3>知识点提纲（未赋分）</h3>'
                   '<p class="muted" style="font-size:12px">大纲按章节列出 %d 个知识点，未给分值或环节权重；'
                   '本次未提供知识点得分（或大纲未给环节权重），本卡只列清单，不计算掌握度，也不据此下“薄弱”结论。</p><ul class="evtx">%s</ul></div>'
                   % (len(outline_kps), items))
    if kps:
        krows = "".join(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><span class=\"pill %s\">%s</span></td></tr>"
            % (k.get("id"), k.get("name") or "—", k.get("objective") or "—", _num(k.get("mean"), 1),
               {"达成": "ok", "基本达成": "warn", "未达成": "bad"}.get(k.get("level"), "warn"), k.get("level"))
            for k in kps
        )
        kp_html = ('<div class="card" style="margin-top:16px"><h3>知识点掌握（环节级）</h3>'
                   '<table><thead><tr><th>知识点</th><th>名称</th><th>对应目标</th><th>得分率</th><th>评价</th></tr></thead>'
                   '<tbody>' + krows + '</tbody></table></div>')
    warn = ""
    if at.get("warnings"):
        warn = '<p class="muted" style="font-size:12px">大纲提示：' + "；".join(_h(str(w)) for w in at["warnings"][:4]) + '</p>'
    return ('<div class="card" style="margin-top:16px"><h3>课程目标达成度</h3>'
            '<p class="muted" style="font-size:12px">按大纲“考核环节:权重”加权学生分项得分（环节级映射，非题级）；'
            '达成度=加权均分/100，≥0.70 达成、0.60–0.70 基本达成、&lt;0.60 未达成。</p>'
            '<div class="objs">' + "".join(rows) + '</div>' + warn + '</div>' + kp_html)


def _learners_html(stats):
    """个体学情：分层计数 + 风险最高 12 人；完整画像在 report.json。"""
    block = (stats or {}).get("learners") or {}
    tiers = block.get("tiers") or []
    if not tiers:
        return ""
    cards = "".join(
        '<div class="kpi"><div class="kv">%s</div><div class="kl">%s</div></div>'
        % (t.get("count", 0), t.get("name"))
        for t in tiers
    )
    wl = block.get("watchlist") or []
    groups, seen = [], {}
    for p in wl:
        key = (p.get("advice") or "").strip()
        if key not in seen:
            seen[key] = []
            groups.append((key, seen[key]))
        seen[key].append(p)
    rows = []
    for gi, (advice, ps) in enumerate(groups, 1):
        flags = "、".join(ps[0].get("flags") or []) or "—"
        members = "、".join("%s（%s/%s）" % (p.get("id"), _num(p.get("total")), p.get("rank") or "—") for p in ps)
        rows.append(
            "<tr><td>组%s：%s</td><td>%s人</td><td>%s</td><td>%s</td></tr>"
            % (gi, _h(flags), len(ps), members, _h(advice))
        )
    table = ("<table><thead><tr><th>组别与共同特征</th><th>人数</th>"
             "<th>成员（编号·总分/名次）</th><th>统一建议</th></tr></thead><tbody>"
             + "".join(rows) + "</tbody></table>") if rows else "<p class=\"muted\">未触发预警。</p>"
    sm = block.get("summary") or {}
    head = ("共 %s 人：纳入加权 %s 人、未纳入 %s 人；高风险 %s 人、中风险 %s 人。"
            % (sm.get("n_profiles", 0), sm.get("n_included", 0), sm.get("n_excluded", 0),
               sm.get("n_high_risk", 0), sm.get("n_medium_risk", 0)))
    return (
        '<section><h2>四、个体学情与分层</h2>'
        '<div class="kpis">' + cards + '</div>'
        '<p class="muted" style="font-size:12px;margin-top:10px">' + head +
        ' 下表按风险由高到低取前 ' + str(len(wl)) +
        ' 人；完整逐生画像（分项、标记、建议）见 report.json 的 learners.profiles。</p>'
        '<div class="card" style="margin-top:10px"><h3>重点关注名单</h3>' + table +
        '<p class="note" style="margin-top:10px">画像仅依据成绩与分项结构，不涉及姓名学号；'
        '建议用于谈话与补练，不作为处分或标签依据。</p></div>'
        + _process_html(stats) + '</section>'
    )


def _scope_line(stats):
    provided = ['成绩表']
    if stats.get('attainment'):
        provided.append('课程大纲')
    if (stats.get('knowledge') or {}).get('available'):
        provided.append('知识点得分')
    if (stats.get('process') or {}).get('available'):
        provided.append('过程性数据')
    if (stats.get('history_comparison') or {}).get('available'):
        provided.append('上期结果')
    optional = ['课程大纲', '知识点得分', '过程性数据', '上期结果']
    missing = [x for x in optional if x not in provided]
    txt = '本次输入：' + '、'.join(provided)
    if missing:
        txt += '；未提供：' + '、'.join(missing) + '，页面不呈现对应分析'
    return txt + '。'


def _knowledge_html(stats):
    """知识点掌握卡（成绩表知识点列/长表）。"""
    kn = (stats or {}).get("knowledge") or {}
    items = kn.get("items") or []
    if not kn.get("available") or not items:
        return ""
    rows = []
    for i in items:
        weak = " weak" if i.get("weak") else ""
        rows.append('<tr class="%s"><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                    % (weak.strip(), _h(i.get("name")), _num(i.get("mean")), _num(i.get("pass_rate")),
                       _num(i.get("r")) if i.get("r") is not None else "—",
                       "薄弱" if i.get("weak") else ("参照" if i.get("reference") else "—")))
    cov = kn.get("coverage") or {}
    note = ""
    if cov.get("missing"):
        note = '<p class="muted" style="font-size:12px">大纲中有 %s 个知识点没有对应成绩：%s。</p>' % (
            len(cov["missing"]), _h("、".join(str(x) for x in cov["missing"][:5])))
    src = '<p class="muted" style="font-size:12px">来源：%s；知识点得分不参与加权总分，只用于结构诊断。</p>' % _h(
        "、".join(kn.get("sources") or []) or "成绩表知识点列")
    return ('<div class="card" style="margin-top:16px"><h3>知识点掌握</h3>'
            '<table><thead><tr><th>知识点</th><th>平均得分率</th><th>及格率</th>'
            '<th>与总分 r</th><th>状态</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table>'
            + src + note + '</div>')


def _process_html(stats):
    """过程性证据块（出勤/作业/实验完成度）。放在个体学情分区内。"""
    pr = (stats or {}).get("process") or {}
    if not pr.get("available"):
        return ""
    risk = pr.get("at_risk") or []
    _prof = ((stats or {}).get("learners") or {}).get("profiles") or []
    _idmap = {str(x.get("student_id")).strip(): x.get("id") for x in _prof
              if isinstance(x, dict) and x.get("student_id")}
    rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (_h(_idmap.get(str(p.get("student_id") or "").strip()) or "—"),
           _num(p.get("index")), _h("、".join(p.get("flags") or [])), _h(p.get("advice") or ""))
        for p in risk[:8])
    body = ('<table><thead><tr><th>编号</th><th>过程性指数</th><th>标记</th><th>建议</th></tr></thead><tbody>'
            + rows + '</tbody></table>') if rows else '<p class="muted">未发现过程性预警。</p>'
    q = pr.get("quality") or {}
    _extra = ""
    if q.get("missing"):
        _extra += (f"过程数据覆盖 {_h(q.get('coverage'))} 人（{_h(q.get('coverage_pct'))}%），"
                   f"{_h(q.get('missing'))} 人无可用数据、未纳入；")
    if q.get("out_of_range_count"):
        _extra += f"{_h(q.get('out_of_range_count'))} 个越界/量纲不明值已隔离；"
    if pr.get("at_risk_truncated"):
        _extra += f"预警名单共 {_h(pr.get('at_risk_count'))} 人，此处列前 {len(risk[:8])} 人（完整名单见 report.json）。"
    return ('<div class="card" style="margin-top:16px"><h3>过程性证据（出勤/作业/实验完成度）</h3>'
            '<p class="muted" style="font-size:12px">过程性指数为各项完成率的加权均值；'
            '与总分的相关 r=%s，预警 %s 人。%s过程数据只用于补充判断，不改变加权总分。</p>'
            % (_num(pr.get("corr_total")) if pr.get("corr_total") is not None else "—",
               pr.get("at_risk_count", 0), _extra) + body + '</div>')


def _history_section_html(stats):
    body = _history_html(stats)
    if not body:
        return ""
    return '<section><h2>六、与上期对比（复诊）</h2>' + body + '</section>'


def _history_html(stats):
    """与上期对比（复诊）：支持 json/docx/html 三种上期输入。"""
    hc = (stats or {}).get("history_comparison") or {}
    if not hc.get("available"):
        if hc.get("reason"):
            return '<div class="card"><p class="muted">%s</p></div>' % _h(hc["reason"])
        return ""
    ov = hc.get("overall") or {}
    comp = bool(hc.get("composition_changed"))
    om = hc.get("overall_matched") or {}

    def cell(v):
        return _num(v) if v is not None else "—"

    rows = []
    if ov.get("mean_now") is not None:
        rows.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%+.2f</td></tr>"
                    % ("总体平均分（样本构成不同，不宜直接比较）" if comp else "平均分",
                       cell(ov.get("mean_prev")), cell(ov.get("mean_now")), ov.get("delta_mean") or 0))
    if comp and om.get("mean_now") is not None:
        rows.append("<tr><td>同一批可匹配学生（%s 人）</td><td>%s</td><td>%s</td><td>%+.2f</td></tr>"
                    % (om.get("count"), cell(om.get("mean_prev")), cell(om.get("mean_now")),
                       om.get("delta_mean") or 0))
    if ov.get("pass_rate_now") is not None:
        rows.append("<tr><td>%s</td><td>%s%%</td><td>%s%%</td><td>%+.1f</td></tr>"
                    % ("总体及格率（样本构成不同，不宜直接比较）" if comp else "及格率",
                       cell(ov.get("pass_rate_prev")), cell(ov.get("pass_rate_now")), ov.get("delta_pass_rate") or 0))
    if comp and om.get("pass_rate_now") is not None:
        rows.append("<tr><td>同一批学生及格率</td><td>%s%%</td><td>%s%%</td><td>%+.1f</td></tr>"
                    % (cell(om.get("pass_rate_prev")), cell(om.get("pass_rate_now")),
                       om.get("pass_rate_now") - om.get("pass_rate_prev", 0)))
    if ov.get("count_now") is not None:
        rows.append("<tr><td>参与人数</td><td>%s</td><td>%s</td><td>%+d</td></tr>"
                    % (cell(ov.get("count_prev")), cell(ov.get("count_now")), ov.get("delta_count") or 0))
    classes = []
    cls_map = hc.get("classes") or {}
    for cname, c in (cls_map.items() if isinstance(cls_map, dict) else []):
        classes.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%+.2f</td></tr>"
                       % (_h(cname), cell(c.get("mean_prev")), cell(c.get("mean_now")), c.get("delta_mean") or 0))
    stu = hc.get("students") or {}
    stu_html = ""
    if stu.get("available"):
        def lst(items, cls):
            return "".join("<li>%s：%s → %s（%+.1f）</li>" % (
                _h(p.get("sid_label") or "（未编号）"), cell(p.get("prev")), cell(p.get("now")), p.get("delta") or 0)
                for p in items) or '<li class="muted">无</li>'
        stu_html = ('<h4>逐人变化</h4><div class="grid2"><div><p class="muted">进步 ≥3 分</p><ul class="hl">%s</ul></div>'
                    '<div><p class="muted">退步 ≥3 分</p><ul class="hl">%s</ul></div></div>'
                    % (lst(stu.get("progress") or [], "up"), lst(stu.get("decline") or [], "down")))
    body = ('<table><thead><tr><th>指标</th><th>上期</th><th>本期</th><th>变化</th></tr></thead><tbody>'
            + "".join(rows) + ('</tbody></table>' if rows else ''))
    cls_tbl = ('<h4>班级对比</h4><table><thead><tr><th>班级</th><th>上期均分</th><th>本期均分</th><th>变化</th></tr></thead><tbody>'
               + "".join(classes) + '</tbody></table>') if classes else ''
    note = ('<p class="muted" style="font-size:12px">上期来源：%s；%s</p>'
            % ({"json": "report.json", "docx": "报告 docx", "html": "看板 html"}.get(hc.get("source_kind"), "文件"),
               _h(hc.get("source_note") or "逐人对比仅在上期为 report.json 时可用。")))
    if comp and hc.get("composition_note"):
        note = '<p class="muted" style="font-size:12px;color:#b45309">样本构成提示：%s</p>' % _h(hc["composition_note"]) + note
    return body + cls_tbl + stu_html + note


def render_dashboard(stats, records, course_name="", semester="", mode="single_class"):
    """生成单文件 HTML 字符串。stats 为 stats 输出（单班或多元班级 out）。"""
    is_multi = "classes" in stats and "overall" in stats
    overall = stats.get("overall") if is_multi else stats
    diag = (stats.get("diagnosis") if is_multi else stats.get("diagnosis")) or (overall or {}).get("diagnosis") or {}
    config = stats.get("config") or {}
    pcts = {"usual": config.get("usual_pct", 40), "experiment": config.get("experiment_pct", 0),
            "final": config.get("final_pct", 60)}
    classes = stats.get("classes") if is_multi else {}
    dist = (overall or {}).get("distribution") or {}
    n = (overall or {}).get("count") or 0

    disc = (overall or {}).get("discrimination") or {}
    diff = (overall or {}).get("difficulty") or {}
    title = (semester or "") + ("《" + course_name + "》" if course_name else "") + "学情看板"
    class_names = stats.get("class_names") or []
    class_line = " · ".join(class_names) if class_names else (stats.get("course_name") or "")
    mode_label = f"{len(classes)} 个班级" if is_multi else "单班级"
    gen_time = time.strftime("%Y-%m-%d %H:%M")

    _rank = {"high": 0, "medium": 1, "low": 2, "info": 3}
    _tm = [f for f in (diag.get("findings") or [])
           if f.get("severity") in ("high", "medium") and f.get("id") not in ("F1", "F13")]
    _tm = _tm or [f for f in (diag.get("findings") or []) if f.get("severity") in ("high", "medium")]
    top = sorted(_tm, key=lambda f: _rank.get(f.get("severity"), 9))[:3]
    conclusions = "".join(f"<li><b>{_h(f.get('title'))}</b>：{_h(f.get('claim'))}</li>" for f in top) \
        or "<li>当前数据未触发结构性预警；建议结合课程目标与过程数据继续观察。</li>"

    kpis = "".join([
        _kpi("纳入统计", f"{n} 人", f"原始 {overall.get('total_records')} 条"),
        _kpi("平均分", _num(overall.get("mean")), f"中位 {_num(overall.get('median'))}"),
        _kpi("及格率", f"{_num(overall.get('pass_rate'),1)}%", f"不及格 {_num(overall.get('fail_rate'),1)}%"),
        _kpi("优秀率", f"{_num(overall.get('excellent_rate'),1)}%", "≥90 分"),
        _kpi("标准差", _num(overall.get("std")), "分数离散程度"),
        _kpi("难度 P", _num(diff.get("total_p")), "均值/100"),
        _kpi("区分度 D", _num(disc.get("D")), "27% 高低分组"),
        _kpi("证据层级", "L1 · L%d" % ((diag.get("readiness") or {}).get("level") or 2),
             "结果 + 结构" + (" + 目标" if ((diag.get("readiness") or {}).get("level") or 2) >= 3 else "")),
    ])

    payload = {
        "records": _paginate_class_data(records),
        "weights": {"u": pcts["usual"], "e": pcts["experiment"], "f": pcts["final"]},
        "baseline": {
            "mean": overall.get("mean"), "pass": overall.get("pass_rate"),
            "excellent": overall.get("excellent_rate"), "std": overall.get("std"),
            "dist": [dist.get(k, {}).get("count", 0) for k in ["0-9", "10-19", "20-29", "30-39", "40-49",
                                                               "50-59", "60-69", "70-79", "80-89", "90-100"]],
        },
    }
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    static_js = """
<script>
(function(){
  const D = JSON.parse(document.getElementById('dash-data').textContent);
  const recs = D.records, base = D.baseline;
  const labels = ['0-9','10-19','20-29','30-39','40-49','50-59','60-69','70-79','80-89','90-100'];
  const el = id => document.getElementById(id);
  function readW(){
    const g = k => { const n = el('num-'+k); return (n && !n.disabled) ? Math.max(0, Math.min(100, Math.round(+n.value||0))) : 0; };
    return {u:g('u'), e:g('e'), f:g('f')};
  }
  function tipFor(w, sum){
    return sum === 100 ? ('已按 ' + w.u + '/' + w.e + '/' + w.f + ' 自动重算')
                       : ('当前合计 ' + sum + '%，需为 100% 才能重算');
  }
  function syncSum(){
    const w = readW(), sum = w.u + w.e + w.f;
    el('wsum').textContent = sum;
    el('wsum').style.color = sum === 100 ? '#1d7f4f' : '#b42318';
    el('wtip').textContent = tipFor(w, sum);
    el('wtip').style.color = sum === 100 ? '#1d7f4f' : '#b42318';
    const nums = el('wi-nums'); if (nums) nums.classList.toggle('stale', sum !== 100);
    return w;
  }
  function setOne(k, v){
    v = Math.max(0, Math.min(100, Math.round(+v||0)));
    if (el('num-'+k).disabled) return;
    el('num-'+k).value = v; el('sl-'+k).value = v;
    const w = syncSum();
    if (w.u + w.e + w.f === 100) update();
  }
  function resetW(){
    const w = D.weights || {u:0,e:0,f:0};
    ['u','e','f'].forEach(k => { if(!el('num-'+k).disabled){ el('num-'+k).value = w[k]; el('sl-'+k).value = w[k]; } });
    syncSum(); update();
  }
  function weights(){
    const w = readW(); const sum = w.u + w.e + w.f;
    if (sum <= 0) return {u:0,e:0,f:0};
    return {u:w.u/sum*100, e:w.e/sum*100, f:w.f/sum*100};
  }
  function compute(){
    const w = weights();
    const active = Object.keys(w).filter(k=>w[k]>0);
    const vals=[];
    for(const r of recs){
      let ok=true, sum=0, den=0;
      for(const k of active){
        const v=r[k]; if(v===null||v===undefined||v<0||v>100){ ok=false; break; }
        sum += v*w[k]; den += w[k];
      }
      if(ok && den>0) vals.push(sum/den);
    }
    vals.sort((a,b)=>a-b);
    const n=vals.length;
    const mean = n? vals.reduce((a,b)=>a+b,0)/n : 0;
    const pass = n? vals.filter(x=>x>=60).length/n*100 : 0;
    const exc = n? vals.filter(x=>x>=90).length/n*100 : 0;
    const hist = new Array(10).fill(0);
    vals.forEach(x=>{ hist[Math.min(9, Math.floor(x/10))]++; });
    return {n, mean, pass, exc, hist};
  }
  function paint(hist, maxc){
    const bars = document.querySelectorAll('#hist-live rect');
    bars.forEach((b,i)=>{ const h = maxc? (hist[i]/maxc)*170 : 0; b.setAttribute('y', String(200-h)); b.setAttribute('height', String(h)); b.setAttribute('opacity', hist[i]?1:0.25); });
    const txt = document.querySelectorAll('#hist-live text.hv');
    txt.forEach((t,i)=>t.textContent = hist[i]?String(hist[i]):'');
  }
  function update(){
    const r = compute();
    el('wi-n').textContent = r.n;
    el('wi-mean').textContent = r.mean.toFixed(2);
    el('wi-pass').textContent = r.pass.toFixed(1)+'%';
    el('wi-exc').textContent = r.exc.toFixed(1)+'%';
    const dm = Math.abs(r.mean - base.mean) < 0.005 ? 0 : (r.mean - base.mean);
    const dp = Math.abs(r.pass - base.pass) < 0.05 ? 0 : (r.pass - base.pass);
    el('wi-dmean').textContent = dm.toFixed(2);
    el('wi-dpass').textContent = dp.toFixed(1);
    const maxc = Math.max(1, ...r.hist);
    paint(r.hist, maxc);
  }
  ['u','e','f'].forEach(k=>{
    el('sl-'+k).addEventListener('input', e=> setOne(k, e.target.value));
    el('num-'+k).addEventListener('input', e=> setOne(k, e.target.value));
  });
  el('wreset').addEventListener('click', resetW);
  syncSum();
  update();
})();
</script>
"""

    # What-if 静态柱图（初始值）
    base_hist = payload["baseline"]["dist"]
    maxc = max(1, max(base_hist) if base_hist else 1)
    hist_rects = []
    for i, c in enumerate(base_hist):
        h = (c / maxc) * 170
        x = 30 + i * 52
        hist_rects.append(f'<rect x="{x}" y="{200-h:.1f}" width="34" height="{h:.1f}" rx="2" class="bar"></rect>'
                          f'<text class="hv" x="{x+17}" y="{195-h:.1f}" text-anchor="middle">{c or ""}</text>'
                          f'<text x="{x+17}" y="215" text-anchor="middle" class="lab">{labels_txt(i)}</text>')
    hist_svg = ('<svg id="hist-live" viewBox="0 0 560 225" class="chart" role="img" aria-label="模拟分布">'
                + "".join(hist_rects) + "</svg>")

    _hist_html = _history_section_html(stats)
    _wi_no = "七" if _hist_html else "六"
    _dq_no = "八" if _hist_html else "七"
    html = (HTML_HEAD.replace("__TITLE__", _h(title))
            .replace("__COURSE__", _h(course_name or stats.get("course_name") or "课程"))
            .replace("__SEMESTER__", _h(semester or "未填写学期"))
            .replace("__CLASSES__", _h(class_line or "—"))
            .replace("__MODE__", _h(mode_label))
            .replace("__TIME__", _h(gen_time))
            .replace("__CONCLUSIONS__", conclusions)
            .replace("__KPIS__", kpis)
            .replace("__DIST__", _svg_bars(dist, n))
            .replace("__CLASSBARS__", _svg_class_bars(classes))
            .replace("__COMPS__", _components_table(diag.get("components") or []))
            .replace("__CORR__", _corr_table(diag.get("correlation") or {}))
            .replace("__ATTAIN__", _attain_html(stats))
            .replace("__KNOW__", _knowledge_html(stats))
            .replace("__SCOPE__", _h(_scope_line(stats)))
            .replace("__HISTSECTION__", _hist_html)
            .replace("__WI_NO__", _wi_no)
            .replace("__DQ_NO__", _dq_no)
            .replace("__LEARNERS__", _learners_html(stats))
            .replace("__FINDINGS__", _finding_cards(diag.get("findings") or []))
            .replace("__RX__", _rx_table(diag.get("prescriptions") or []))
            .replace("__READY__", _readiness(diag.get("readiness") or {}))
            .replace("__QUALITY__", _quality(overall or {}, stats))
            .replace("__EVIDENCE__", _evidence_table(payload["records"], pcts))
            .replace("__SLIDERS__", _sliders(pcts))
            .replace("__WI_N__", str(n))
            .replace("__WI_MEAN__", _num(overall.get("mean")))
            .replace("__WI_PASS__", _num(overall.get("pass_rate"), 1) + "%")
            .replace("__WI_EXC__", _num(overall.get("excellent_rate"), 1) + "%")
            .replace("__HIST__", hist_svg)
            .replace("__DATA__", data_json)
            .replace("__JS__", static_js))
    return html


def labels_txt(i):
    return ["0","10","20","30","40","50","60","70","80","90"][i]


def write_dashboard(stats, records, path, course_name="", semester="", mode="single_class"):
    # 写入前校验：拒绝系统目录/盘符根/裸设备名/目录路径/上级非目录；工作目录外绝对路径仅提示
    path = path_guard.ensure(path, "看板文件")
    html = render_dashboard(stats, records, course_name=course_name, semester=semester, mode=mode)
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


HTML_HEAD = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--ink:#1a1f26;--muted:#5b6472;--line:#e3e7ee;--bg:#f7f8fa;--card:#fff;--blue:#1f6feb;--green:#1a7f37;--amber:#9a6700;--red:#b42318}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:28px 22px 64px}
header.top{border-bottom:3px solid var(--ink);padding-bottom:14px;margin-bottom:22px}
header.top h1{font-size:26px;margin:0 0 6px}
.meta{color:var(--muted);font-size:13px;display:flex;flex-wrap:wrap;gap:6px 18px}
.badge{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:1px 10px;background:#fff}
h2{font-size:19px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--ink)}
h3{font-size:15px;margin:0 0 6px}
p{margin:6px 0}
.muted{color:var(--muted)}.note{color:var(--muted);font-size:13px;background:#fff;border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi .kv{font-size:24px;font-weight:700;letter-spacing:-.5px}
.kpi .kl{font-size:12px;color:var(--muted)}
.kpi .ks{font-size:11px;color:var(--muted);min-height:16px}
.concl{background:#fff;border:1px solid var(--line);border-left:4px solid var(--blue);border-radius:8px;padding:8px 16px;margin:14px 0}
.concl ol{margin:6px 0;padding-left:20px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:760px){.grid2{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
table{border-collapse:collapse;width:100%;font-size:13px;background:#fff}
th,td{border-bottom:1px solid var(--line);padding:7px 8px;text-align:left;vertical-align:top}
th{background:#fbfcfd;font-weight:600;color:#39424e}
.matrix td{text-align:center;font-variant-numeric:tabular-nums}
.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:#eef1f5;stroke-width:1}
.chart .bar{fill:#c9d6ea}.chart .bar.hi{fill:#1f6feb}
.chart .val{font-size:11px;fill:#39424e}.chart .lab{font-size:10px;fill:#7a8494}
.objs{display:flex;flex-direction:column;gap:10px;margin-top:8px}
.orow{display:grid;grid-template-columns:44px 1fr 180px 56px 76px;gap:10px;align-items:center;font-size:12.5px}
.oid{font-weight:600;color:#1f3a5f}
.odesc{line-height:1.5}
.otrack{height:8px;background:#eef2f7;border-radius:999px;overflow:hidden}
.ofill{height:100%;border-radius:999px;background:#4472c4}
.ofill.warn{background:#d98b00}.ofill.bad{background:#c0392b}
.oval{text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
.cbars{margin:2px 0 6px}
.cbar{display:grid;grid-template-columns:112px 1fr 56px;align-items:center;gap:10px;margin:9px 0}
.cname{font-size:12px;color:#39424e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ctrack{background:#eef1f5;border-radius:6px;height:14px;overflow:hidden}
.cfill{height:100%;background:linear-gradient(90deg,#1f6feb,#7aa7ff);border-radius:6px}
.cval{font-size:12px;font-weight:600;text-align:right;color:#1f3b63;font-variant-numeric:tabular-nums}
.finding{border:1px solid var(--line);border-left:4px solid var(--muted);border-radius:8px;padding:12px 14px;margin:10px 0;background:#fff}
.finding.high{border-left-color:var(--red)}.finding.medium{border-left-color:#c98a00}.finding.low{border-left-color:var(--blue)}.finding.info{border-left-color:var(--green)}
.finding .tag{float:right;font-size:11px;border-radius:999px;padding:1px 9px;color:#fff;background:var(--muted)}
.finding .tag.high{background:var(--red)}.finding .tag.medium{background:#c98a00}.finding .tag.low{background:var(--blue)}.finding .tag.info{background:var(--green)}
details{margin-top:6px}
summary{cursor:pointer;color:var(--blue);font-size:13px}
.evi{margin-top:8px}
.hint{font-size:12px;color:var(--muted);margin-top:6px}
.ladder{display:grid;gap:8px}
.layer{display:grid;grid-template-columns:1.2fr 1fr auto;gap:10px;align-items:center;background:#fff;border:1px solid var(--line);border-radius:8px;padding:9px 12px}
.layer .lsrc{color:var(--muted);font-size:12px}
.layer .lbadge{font-size:11px;border-radius:999px;padding:1px 9px;border:1px solid var(--line)}
.lbadge.ok{background:#e9f7ee;color:var(--green);border-color:#bfe6cb}
.lbadge.warn{background:#fff6e0;color:var(--amber);border-color:#f0d48a}
.lbadge.off{background:#f3f4f6;color:var(--muted)}
.need{grid-column:1/3;font-size:12px;color:var(--amber)}
.limits{font-size:13px;color:var(--muted)}
.quality{display:grid;grid-template-columns:max-content 1fr;gap:3px 18px;background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:0}
.quality dt{color:var(--muted);font-size:13px}.quality dd{margin:0;font-size:13px}
.slider{margin:8px 0;display:grid;grid-template-columns:64px 1fr 66px 16px;align-items:center;gap:8px}
.slider label{font-size:13px;color:#39424e}
.slider input[type=range]{width:100%}
.wnum{width:66px;padding:5px 6px;border:1px solid #cfd6e0;border-radius:6px;font:inherit;text-align:right}
.wsum{margin:10px 0 0;font-size:13px}
.wbtns{display:flex;gap:8px;margin-top:8px}
.wbtns button{padding:6px 14px;border:0;border-radius:8px;background:#2f6fed;color:#fff;font:inherit;cursor:pointer}
.wbtns button:disabled{background:#b9c6dd;cursor:not-allowed}
.wbtns button.ghost{background:#fff;color:#2f6fed;border:1px solid #b9c6ff}
.slider output{font-variant-numeric:tabular-nums;font-weight:600}
input[type=range]{width:100%;accent-color:var(--blue)}
.wi{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.wi .nums{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.wi .nums div{background:#fbfcfd;border:1px solid var(--line);border-radius:8px;padding:8px 10px}
.wi .nums b{font-size:20px;display:block}
footer{margin-top:40px;padding-top:12px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}
.tagline{font-size:12px;color:var(--muted)}
code{background:#f3f5f8;border-radius:4px;padding:0 4px;font-size:12px}
.caps{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:8px 0 2px;font-size:12px;color:var(--muted)}
.cap{border:1px solid var(--line);border-radius:999px;padding:1px 9px;background:#fff}
.cap.k{border-color:var(--ink);color:var(--ink);font-weight:600}
.evhave{margin:2px 0 4px}
.ev{display:flex;gap:9px;align-items:center;background:#f2fbf5;border:1px solid #cdebd7;border-radius:8px;padding:7px 10px;margin:5px 0}
.evdot{width:8px;height:8px;border-radius:50%;background:var(--green);flex:none}
.evtx{display:flex;flex-direction:column;line-height:1.35}
.evtx b{font-size:13px}.evtx span{font-size:11.5px;color:var(--muted)}
.optbox{margin-top:12px;border-top:1px dashed var(--line);padding-top:9px}
.sub{font-size:12px;color:var(--muted);font-weight:600;margin:2px 0 5px}
.sub2{font-weight:400;margin-left:8px;color:#8a93a3}
.optrow{display:grid;grid-template-columns:1.05fr 1fr auto;gap:8px;align-items:center;padding:4px 2px;border-bottom:1px dotted #eef1f5;font-size:12px}
.optrow b{font-weight:500;color:#6b7280}.optrow span{color:#8a93a3}
.optrow em{font-style:normal;font-size:10.5px;color:#8a93a3;border:1px solid var(--line);border-radius:999px;padding:0 7px}
.qsum{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px}
.nums.stale{opacity:.45;transition:opacity .15s}
.qsum b{font-size:26px}.qsum span{color:var(--muted);font-size:12px}
.pill{font-size:11.5px;border-radius:999px;padding:2px 10px;border:1px solid transparent}
.pill.ok{background:#e9f7ee;color:var(--green);border-color:#bfe6cb}
.pill.warn{background:#fff6e0;color:var(--amber);border-color:#f0d48a}
.pill.bad{background:#fdecea;color:var(--red);border-color:#f5c2bd}
.qsec{font-size:11.5px;color:var(--muted);margin:9px 0 2px;padding-top:7px;border-top:1px solid #f0f2f6;display:flex;gap:8px;align-items:baseline}
.qsec span{font-size:11px;color:#9aa3b2}
.qlist{display:flex;flex-direction:column}
.qrow{display:grid;grid-template-columns:112px 1fr;gap:10px;font-size:12.5px;padding:3.5px 0;border-bottom:1px dotted #eef1f5}
.qrow span{color:var(--muted)}.qrow b{font-weight:500}
@media print{body{background:#fff}.wrap{max-width:none}.kpi,table,.card,.finding{break-inside:avoid}details{display:block}details>summary{display:none}details>*{display:block}}
</style>
</head>
<body>
<div class="wrap">
<header class="top">
<h1>__TITLE__</h1>
<div class="meta">
<span class="badge">课程：__COURSE__</span>
<span class="badge">学期：__SEMESTER__</span>
<span class="badge">班级：__CLASSES__</span>
<span class="badge">__MODE__</span>
<span class="muted">生成：__TIME__</span>
</div>
<p class="tagline">本看板为本地单文件，不加载任何外部资源、不上传数据；页面内记录已脱敏（仅编号）。</p>
<p class="tagline" style="margin-top:4px"><b>数据边界：</b>__SCOPE__</p>
<div class="caps"><span class="cap k">本次分析</span><span class="cap">结果画像</span><span class="cap">结构诊断</span><span class="cap">证据核查</span><span class="cap">What-if 模拟</span><span class="cap">教学处方</span></div>
</header>

<section class="concl"><b>先看结论</b><ol>__CONCLUSIONS__</ol></section>

<section><h2>一、总体画像</h2><div class="kpis">__KPIS__</div></section>

<section><h2>二、分布与班级</h2>
<div class="grid2">
<div class="card"><h3>成绩分布</h3>__DIST__</div>
<div class="card"><h3>班级均分</h3>__CLASSBARS__<p class="note" style="margin-top:10px">均分只描述位置，不描述差异是否“显著”；班际差异见下方诊断。</p></div>
</div></section>

<section><h2>三、结构诊断</h2>
<div class="card"><h3>分项画像</h3><p class="muted">“与总分相关 r”是分项与加权总分的 Pearson 相关，可作为分项区分度的补充证据；r&lt;0.2 说明该项与整体掌握程度关系弱。“有效人数”为该项有有效成绩的记录数，可能多于“纳入加权统计”人数（后者要求三项齐全）。</p>__COMPS__</div>
<div class="grid2" style="margin-top:16px">
<div class="card"><h3>相关矩阵</h3>__CORR__<p class="muted" style="font-size:12px">蓝色为正相关，越深越强；样本为分项齐全的记录。</p></div>
<div class="card"><h3>证据范围</h3>__READY__</div>
</div>__ATTAIN__</section>
__KNOW__

__LEARNERS__

<section><h2>五、发现与处方</h2>
<p class="muted" style="font-size:12px">每条发现都附证据字段，点“查看证据”可展开；处方是按发现映射的可执行动作，不是泛泛建议；第__DQ_NO__章“记录级证据”可逐条核对加权总分。</p>
__FINDINGS__
<h3 style="margin-top:20px">改进处方</h3>__RX__</section>

__HISTSECTION__

<section><h2>__WI_NO__、What-if 模拟</h2>
<div class="card"><p class="muted">拖动滑杆或直接输入数值，三项合计达到 100% 时自动重算加权总分、及格率与分布；合计不是 100% 时右侧结果保持上一次并置灰。模拟只改变权重，不改动原始数据；不完整记录始终不参与计算。</p>
<div class="wi">
<div>__SLIDERS__<p class="note" style="margin-top:10px">拖动或输入只改当前项，不会自动调整其他项；未启用的分项已禁用。</p></div>
<div class="nums" id="wi-nums">
<div>参与人数<b id="wi-n">__WI_N__</b></div><div>平均分<b id="wi-mean">__WI_MEAN__</b></div>
<div>及格率<b id="wi-pass">__WI_PASS__</b></div><div>优秀率<b id="wi-exc">__WI_EXC__</b></div>
<div>均分变化<b id="wi-dmean">—</b></div><div>及格率变化<b id="wi-dpass">—</b> 个百分点</div>
</div>
</div>
__HIST__
</div></section>

<section><h2>__DQ_NO__、数据质量与证据</h2>
<div class="grid2"><div class="card"><h3>质量摘要</h3>__QUALITY__</div>
<div class="card" id="evidence"><h3>记录级证据</h3><p class="muted" style="font-size:12px">按统计口径重算的加权总分；已去除姓名与学号。</p>__EVIDENCE__</div></div></section>

<footer>依据当前成绩数据生成；结论强度受数据完备度与样本量限制。目标达成度与过程性归因属可选增强，补充课程大纲/过程数据后可重跑，不影响本次结论。</footer>
</div>
<script type="application/json" id="dash-data">__DATA__</script>
__JS__
</body>
</html>
"""
