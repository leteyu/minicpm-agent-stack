#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generate_docx.py — 正式教务行政 Word 报告（单班级 + 多班级合并，七章结构）
规范依据：references/report-reference.md（结构/语言/表格/图表/页眉页脚/落款）
功能：八章结构（课程及考核基本情况/考核情况分析/成绩统计分析/成绩层次分布与课程目标达成度/个体学情与分层建议/存在问题分析/改进措施与教学建议/总结），
问题-建议一一对应，表/图动态编号，--exam-form/--exam-info 可选参数；
第二章含难度系数/区分度指数量化分析；第三章含与上次考核纵向对比小节（数据源 stats.py --history）；
极端占比（单类别≥95%）饼图改文字说明；脏数据隔离呈现（越界值剔除出统计集，先隔离再计算）；
数据质量说明节含有效记录口径/学号序号查重/总成绩一致性/姓名异常；有脏数据或缺失时禁止"数据完整有效"表述。
纯本地计算，禁止网络调用。
"""
import sys, json, os, time, tempfile, re, zipfile
from decimal import Decimal, ROUND_HALF_UP
from xml.sax.saxutils import escape as _xml_escape

import path_guard

__version__ = "9.0.7"

try:
    from docx import Document
    from docx.shared import Pt, Cm, Inches
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_ALIGN_VERTICAL
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement, parse_xml
    HAS_DOCX = True
except ImportError:
    HAS_DOCX = False
    # B1: 缺 python-docx 时的纯标准库兜底桩（仅服务于最小 docx 后端 _MiniDocument）
    def Pt(v): return v
    def Cm(v): return v
    def Inches(v): return v
    class WD_ALIGN_PARAGRAPH:
        CENTER = 'center'; LEFT = 'left'; RIGHT = 'right'; JUSTIFY = 'both'
    class WD_ALIGN_VERTICAL:
        CENTER = 'center'
    def qn(tag): return tag
    def OxmlElement(tag): return _MiniElement(tag)
    def parse_xml(x): raise RuntimeError('python-docx 缺失，parse_xml 不可用')

try:
    import matplotlib; matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    HAS_MPL = True
except ImportError:
    HAS_MPL = False

# 配色（report-reference.md §5.2）
C_BAR = '#4472C4'       # 柱状图主色
C_PASS = '#4472C4'      # 饼图及格
C_FAIL = '#ED7D31'      # 饼图不及格
C_MULTI = ['#4472C4', '#ED7D31', '#70AD47', '#FFC000', '#5B9BD5', '#A5A5A5']

HEADER_BG = 'D9D9D9'
ROW_EVEN_BG = 'F2F2F2'

# B1: 最小 docx 兜底模式开关（_generate_minimal_docx 置 True，此时跳过图表）
_MINIMAL = {'on': False}

# 间距规范（磅）：图表与前后文字间距12磅；表题与表6磅；图题与图6磅
SP = {'img_before': 12, 'img_after': 6, 'figcap_before': 0, 'figcap_after': 12,
      'tabcap_before': 12, 'tabcap_after': 6, 'h1_before': 12, 'h1_after': 6,
      'h2_before': 6, 'h2_after': 3, 'title_before': 24, 'title_after': 12,
      'sig_before': 24}


def _font(run, name='宋体', size=12, bold=False):
    run.font.name = name; run.font.size = Pt(size); run.font.bold = bold
    rpr = run._element.get_or_add_rPr()
    rf = rpr.find(qn('w:rFonts'))
    if rf is None:
        rf = OxmlElement('w:rFonts'); rpr.append(rf)
    rf.set(qn('w:eastAsia'), name)


# ==================== 中文日期 ====================
CN_DIG = '〇一二三四五六七八九'

def _cn_date(iso):
    """'2026-10-23' → '二〇二六年十月二十三日'"""
    try:
        y, m, d = iso[:10].split('-')
    except Exception:
        return iso
    ys = ''.join(CN_DIG[int(c)] for c in y)
    def md(v):
        v = int(v)
        if v < 10: return CN_DIG[v]
        if v == 10: return '十'
        if v < 20: return '十' + CN_DIG[v % 10]
        tens, ones = divmod(v, 10)
        s = CN_DIG[tens] + '十'
        return s + (CN_DIG[ones] if ones else '')
    return f'{ys}年{md(m)}月{md(d)}日'


# ==================== 段落工具 ====================
def add_para(doc, text, fname='宋体', fsize=12, bold=False, align=None,
             before=0, after=0, indent_chars=0):
    p = doc.add_paragraph()
    if align is not None: p.alignment = align
    run = p.add_run(text)
    _font(run, fname, fsize, bold)
    pf = p.paragraph_format
    pf.space_before = Pt(before); pf.space_after = Pt(after); pf.line_spacing = 1.5
    if indent_chars:
        pPr = p._element.get_or_add_pPr()
        ind = pPr.find(qn('w:ind'))
        if ind is None:
            ind = OxmlElement('w:ind'); pPr.append(ind)
        ind.set(qn('w:firstLineChars'), str(indent_chars * 100))
        ind.set(qn('w:firstLine'), str(indent_chars * 240))
    return p

def add_title(doc, t):
    return add_para(doc, t, '黑体', 16, True, WD_ALIGN_PARAGRAPH.CENTER, SP['title_before'], SP['title_after'])

def add_h1(doc, t):
    p = add_para(doc, t, '黑体', 14, True, None, SP['h1_before'], SP['h1_after'])
    p.paragraph_format.keep_with_next = True  # 标题不与后续内容分离
    return p

def add_h2(doc, t):
    p = add_para(doc, t, '楷体', 12, True, None, SP['h2_before'], SP['h2_after'])
    p.paragraph_format.keep_with_next = True
    return p

def add_body(doc, t):
    return add_para(doc, t, '宋体', 12, False, None, 0, 0, 2)

def add_table_caption(doc, t):
    """表题：黑体五号，居中，表上方，与表间距6磅。keep_with_next 防与表分离。"""
    p = add_para(doc, t, '黑体', 10.5, False, WD_ALIGN_PARAGRAPH.CENTER, SP['tabcap_before'], SP['tabcap_after'])
    p.paragraph_format.keep_with_next = True
    return p

def add_fig_caption(doc, t):
    """图题：黑体五号，居中，图下方，与图间距6磅。"""
    return add_para(doc, t, '黑体', 10.5, False, WD_ALIGN_PARAGRAPH.CENTER, SP['figcap_before'], SP['figcap_after'])

def add_image(doc, path, width_cm):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf = p.paragraph_format; pf.space_before = Pt(SP['img_before']); pf.space_after = Pt(SP['img_after'])
    pf.keep_with_next = True   # P2-9: 图片与图题不分离
    pf.keep_together = True
    p.add_run().add_picture(path, width=Cm(width_cm))
    return p


# ==================== 表格 ====================
# P1-4 列宽预设（cm，总宽≤16cm 版心）
COL_WIDTHS = {
    'basic':    [4, 12],                                   # 基本情况表：项目/内容
    'dist':     [5, 5, 6],                                 # 成绩分布表：分数段/人数/占比
    'core':     [6, 10],                                   # 核心指标表：指标/数值
    'cls_cmp':  [3.0, 2.3, 2.0, 2.0, 2.0, 2.1, 2.1],      # 分班对比：班级/纳入原始/均值/最高/最低/及格率/优秀率
    'watch':    [4.6, 1.4, 6.0, 4.0],                      # 重点关注：组别/人数/成员/统一建议
    'cls_dist': [3.6, 2.5, 2.5, 2.5, 2.5, 2.4],            # 分班分布：班级/5段
    'comp':     [2.5, 1.8, 1.8, 2.2, 2.2, 2.2, 2.2],       # 构成项：构成项/比例/人数/均值/标准差/最高/最低
    'cls_comp': [4, 4, 4, 4],                              # 分班构成：班级/平时/实验/期末
    'goal':     [2.2, 2.4, 1.8, 2.0, 7.6],                  # 达成度表：层次/分数段/人数/占比/达成描述
}


def _set_row_height(row, pt=20):
    trPr = row._tr.get_or_add_trPr()
    h = OxmlElement('w:trHeight')
    h.set(qn('w:val'), str(int(pt * 20)))  # twips
    h.set(qn('w:hRule'), 'atLeast')
    trPr.append(h)


def _fix_row_pagination(row, is_header=False):
    """P1-2: cantSplit 禁止行内断页；表头行加 tblHeader 跨页重复。"""
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement('w:cantSplit'))
    if is_header:
        th = OxmlElement('w:tblHeader')
        th.set(qn('w:val'), 'true')
        trPr.append(th)


def _shade(cell, color):
    tcPr = cell._element.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear'); shd.set(qn('w:color'), 'auto'); shd.set(qn('w:fill'), color)
    tcPr.append(shd)


def _table_spacer(doc):
    """P1-5: 表格后 6 磅间距（小空段）。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before = Pt(0); pf.space_after = Pt(6); pf.line_spacing = 1.0
    r = p.add_run(''); r.font.size = Pt(1)
    return p


def make_table(doc, headers, rows, bold_rows=(), widths_key=None, first_col_left=True):
    """表格样式（report-reference.md §4.2）：
    - 表头加粗+D9D9D9底纹，跨页重复（tblHeader）
    - 所有行禁止行内断页（cantSplit），行高20磅
    - 数据行宋体小四；垂直居中；首列左对齐（first_col_left=False 时全居中）其余居中
    - 交替底纹 F2F2F2（偶数数据行）；全框线0.5pt
    - 列宽按 widths_key 预设；表后加6磅间距空段"""
    t = doc.add_table(rows=1 + len(rows), cols=len(headers))
    t.autofit = False
    tblPr = t._tbl.tblPr
    borders = OxmlElement('w:tblBorders')
    for e in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        el = OxmlElement(f'w:{e}')
        el.set(qn('w:val'), 'single'); el.set(qn('w:sz'), '4'); el.set(qn('w:space'), '0'); el.set(qn('w:color'), '000000')
        borders.append(el)
    tblPr.append(borders)
    jc = OxmlElement('w:jc'); jc.set(qn('w:val'), 'center'); tblPr.append(jc)
    # 固定布局使列宽生效
    layout = OxmlElement('w:tblLayout'); layout.set(qn('w:type'), 'fixed'); tblPr.append(layout)

    widths = COL_WIDTHS.get(widths_key) if widths_key else None

    # 表头行
    _set_row_height(t.rows[0])
    _fix_row_pagination(t.rows[0], is_header=True)
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]; c.text = str(h)
        _shade(c, HEADER_BG)
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER  # P1-3 垂直居中
        if widths: c.width = Cm(widths[i])
        for p in c.paragraphs:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for r in p.runs: _font(r, '宋体', 12, True)

    # 数据行
    for ri, rd in enumerate(rows):
        row = t.rows[ri + 1]
        _set_row_height(row)
        _fix_row_pagination(row)
        is_bold = ri in bold_rows
        if ri % 2 == 1:  # P2-8: 偶数数据行（含表头的第2/4/…行）F2F2F2 底纹，全部表格统一
            for c in row.cells: _shade(c, ROW_EVEN_BG)
        for ci, v in enumerate(rd):
            c = row.cells[ci]; c.text = str(v) if v is not None else '—'
            c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER  # P1-3: 垂直居中
            if widths and ci < len(widths): c.width = Cm(widths[ci])
            for p in c.paragraphs:
                # P1-3: 数据行首列左对齐（可选），其余居中
                if ci == 0 and first_col_left:
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                else:
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for r in p.runs: _font(r, '宋体', 12, is_bold)
    for c in t.rows[0].cells:
        for p in c.paragraphs:
            p.paragraph_format.keep_with_next = True
    # 允许表格跨页：只保证“表头随首行”，不再整表绑定，避免放不下时整块下移造成大段空白
    _table_spacer(doc)  # P1-5: 表后6磅
    return t


# ==================== 页眉页脚 ====================
def setup_header(doc, user_text):
    """页眉：'{学院名}教学简报'，宋体小五居中，下边框0.75pt。未提供则留空。"""
    if not user_text:
        return
    section = doc.sections[0]
    hdr = section.header; hdr.is_linked_to_previous = False
    for p in hdr.paragraphs: p.clear()
    hp = hdr.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = hp.add_run(user_text)
    _font(r, '宋体', 9)
    pPr = hp._element.get_or_add_pPr()
    pBdr = OxmlElement('w:pBdr')
    btm = OxmlElement('w:bottom')
    btm.set(qn('w:val'), 'single'); btm.set(qn('w:sz'), '6'); btm.set(qn('w:space'), '1'); btm.set(qn('w:color'), '000000')
    pBdr.append(btm); pPr.append(pBdr)


def setup_footer(doc):
    """页脚：'- PAGE -' 居中，Times New Roman 小五，PAGE 域五段完整结构。"""
    section = doc.sections[0]
    ftr = section.footer; ftr.is_linked_to_previous = False
    fp = ftr.paragraphs[0]; fp.clear()
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = fp.add_run('- '); r1.font.size = Pt(9); r1.font.name = 'Times New Roman'
    rp = fp.add_run(); rp.font.size = Pt(9); rp.font.name = 'Times New Roman'
    fc1 = OxmlElement('w:fldChar'); fc1.set(qn('w:fldCharType'), 'begin'); rp._element.append(fc1)
    it = OxmlElement('w:instrText'); it.set(qn('xml:space'), 'preserve'); it.text = ' PAGE '; rp._element.append(it)
    fc2 = OxmlElement('w:fldChar'); fc2.set(qn('w:fldCharType'), 'separate'); rp._element.append(fc2)
    dv = OxmlElement('w:t'); dv.text = '1'; rp._element.append(dv)
    fc3 = OxmlElement('w:fldChar'); fc3.set(qn('w:fldCharType'), 'end'); rp._element.append(fc3)
    r2 = fp.add_run(' -'); r2.font.size = Pt(9); r2.font.name = 'Times New Roman'


def add_signature(doc, unit_name, date_iso):
    """落款：单位+中文日期，右对齐，与正文间距2行。严禁 AI 字样。"""
    add_para(doc, '', before=SP['sig_before'])
    add_para(doc, unit_name or '开课单位', '宋体', 12, False, WD_ALIGN_PARAGRAPH.RIGHT)
    add_para(doc, _cn_date(date_iso), '宋体', 12, False, WD_ALIGN_PARAGRAPH.RIGHT)


# ==================== 图表 ====================
# B2: CJK 字体探测（目标环境 Windows 优先，兼容 Linux/macOS）
CJK_FONT_CANDIDATES = [
    # Windows 常见
    'Microsoft YaHei', 'SimHei', 'DengXian', 'Microsoft JhengHei', 'SimSun', 'NSimSun', 'KaiTi', 'FangSong',
    # Linux 常见
    'WenQuanYi Micro Hei', 'WenQuanYi Zen Hei', 'Noto Sans CJK SC', 'Noto Sans CJK JP', 'Noto Sans CJK',
    'Source Han Sans SC', 'Source Han Sans CN', 'AR PL UMing CN', 'AR PL UKai CN',
    # macOS 常见
    'PingFang SC', 'Hiragino Sans GB', 'STHeiti', 'Heiti SC',
]
_CJK_KEYWORDS = ('cjk', 'hei', 'song', 'kai', 'ming', 'yahei', 'pingfang', 'han sans', 'han serif',
                 'dengxian', 'fangsong', 'zhongsong', 'uming', 'ukai')
_MPL_STATE = {'checked': False, 'font': None}


def _detect_cjk_font():
    """探测系统可用 CJK 字体：先按候选名单精确匹配（Windows 字体优先），再按关键词宽松匹配。返回字体名或 None。"""
    try:
        from matplotlib import font_manager
        names = {f.name for f in font_manager.fontManager.ttflist}
    except Exception:
        return None
    for c in CJK_FONT_CANDIDATES:
        if c in names:
            return c
    for n in sorted(names):
        low = n.lower()
        if any(k in low for k in _CJK_KEYWORDS):
            return n
    return None


def _mpl_ready():
    """图表可用 = 已装 matplotlib + 非最小模式 + 存在可用中文字体。
    首次调用时探测字体并固化结果；探测不到任何中文字体时与缺 matplotlib 同路径降级（跳过图表、纯表格）。"""
    global HAS_MPL
    if _MINIMAL['on'] or not HAS_MPL:
        if not _MPL_STATE['checked'] and not _MINIMAL['on']:
            _MPL_STATE['checked'] = True
            print('提示：未安装 matplotlib，图表已跳过（降级为纯表格呈现）。'
                  '如需图表请安装: pip install matplotlib', file=sys.stderr)
        return False
    if not _MPL_STATE['checked']:
        _MPL_STATE['checked'] = True
        font = _detect_cjk_font()
        if font is None:
            print('提示：未检测到可用中文字体，图表已跳过（降级为纯表格呈现）。'
                  'Windows 可安装 SimHei/微软雅黑，Linux 可安装 Noto Sans CJK 或文泉驿字体后重试。', file=sys.stderr)
            HAS_MPL = False
            return False
        _MPL_STATE['font'] = font
        plt.rcParams.update({'font.sans-serif': [font] + [c for c in CJK_FONT_CANDIDATES if c != font] + ['DejaVu Sans'],
                             'axes.unicode_minus': False, 'figure.dpi': 150, 'savefig.dpi': 150})
    return True

def _save(fig):
    # 弃用的临时文件名 API 存在 TOCTOU 竞态，改用 NamedTemporaryFile 原子创建；
    # delete=False 保证返回路径后文件保留，由上层 os.unlink 清理。
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
        fp = tf.name
    fig.savefig(fp, bbox_inches='tight', facecolor='white')
    plt.close(fig)
    return fp


def chart_distribution(dist):
    """分数段分布柱状图：#4472C4，无空段，标签水平，Y轴整数。"""
    if not _mpl_ready(): return None
    bins = ['90-100','80-89','70-79','60-69','50-59','40-49','30-39','20-29','10-19','0-9']
    nz = [(b, dist.get(b, {'count':0,'pct':0})['count'], dist.get(b, {'count':0,'pct':0})['pct']) for b in bins if dist.get(b, {'count':0})['count'] > 0]
    if not nz: return None
    labels = [x[0] for x in nz]; counts = [x[1] for x in nz]; pcts = [x[2] for x in nz]
    fig, ax = plt.subplots(figsize=(10, 5))
    bars = ax.bar(labels, counts, color=C_BAR, width=0.6, edgecolor='white', linewidth=0.5)
    for bar, c, pct in zip(bars, counts, pcts):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + max(counts)*0.02,
                f'{c}人({pct}%)', ha='center', va='bottom', fontsize=9)
    ax.set_ylabel('人数', fontsize=11)
    ax.set_ylim(0, max(counts) * 1.25)
    ax.yaxis.set_major_locator(plt.MaxNLocator(integer=True))
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    ax.tick_params(axis='x', rotation=0)
    plt.tight_layout()
    return _save(fig)


def chart_pass_pie(count, pass_rate, fail_rate):
    """及格/不及格饼图：及格#4472C4 / 不及格#ED7D31。
    P2-7: 单类别100%（全员及格或全员不及格）时返回 None，由报告改用文字说明。
    单类别占比≥95%的极端比例同样返回 None（饼图信息量过低），由报告改用文字说明。"""
    if not _mpl_ready(): return None
    pc = int(round(count * pass_rate / 100)); fc = count - pc
    if pc == 0 or fc == 0:
        return None  # 单类别无信息量，跳过饼图
    if count > 0 and (pc / count >= 0.95 or fc / count >= 0.95):
        return None  # 极端占比（单类别≥95%），饼图信息量过低，跳过改文字说明
    fig, ax = plt.subplots(figsize=(6, 5))
    labels = [f'及格\n{pc}人（{pass_rate}%）', f'不及格\n{fc}人（{fail_rate}%）']
    ax.pie([pc, fc], labels=labels, colors=[C_PASS, C_FAIL], explode=(0, 0.05),
           startangle=90, textprops={'fontsize': 11}, wedgeprops={'edgecolor': 'white', 'linewidth': 1})
    ax.set_title(f'总人数：{count}人', fontsize=12, pad=12)
    plt.tight_layout()
    return _save(fig)


def chart_component_compare(u_mean, f_mean, t_mean, u_std, f_std, t_std, e_mean=None, e_std=None):
    """构成项均值对比柱状图：多色，标注均值，误差线。"""
    if not _mpl_ready(): return None
    cats = ['平时成绩', '期末成绩', '加权总分']; means = [u_mean, f_mean, t_mean]
    stds = [u_std or 0, f_std or 0, t_std or 0]; cols = [C_MULTI[0], C_MULTI[1], C_MULTI[5]]
    if e_mean is not None:
        cats.insert(1, '实验成绩'); means.insert(1, e_mean); stds.insert(1, e_std or 0); cols.insert(1, C_MULTI[2])
    fig, ax = plt.subplots(figsize=(8, 5))
    bars = ax.bar(cats, means, color=cols, width=0.5, yerr=stds, capsize=5, error_kw={'linewidth': 1})
    for bar, m in zip(bars, means):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 1, f'{m:.2f}',
                ha='center', va='bottom', fontsize=11, fontweight='bold')
    ax.set_ylabel('均值（分）', fontsize=11); ax.set_ylim(0, 105)
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    plt.tight_layout()
    return _save(fig)


def chart_class_means(class_stats):
    """分班级均值对比柱状图：多色，图例上方，Y轴从0，标注数值。"""
    if not _mpl_ready(): return None
    names = sorted(class_stats.keys())
    means = [class_stats[n]['mean'] for n in names]
    fig, ax = plt.subplots(figsize=(8, 5))
    cols = [C_MULTI[i % len(C_MULTI)] for i in range(len(names))]
    bars = ax.bar(names, means, color=cols, width=0.5)
    for bar, m in zip(bars, means):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.8, f'{m:.2f}',
                ha='center', va='bottom', fontsize=11, fontweight='bold')
    ax.set_ylabel('加权总分均值（分）', fontsize=11)
    ax.set_ylim(0, max(means) * 1.2 if means else 100)
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    plt.tight_layout()
    return _save(fig)


def chart_class_distribution(class_stats):
    """分班级分数段分布对比：分组柱状图，每组一个分数段，每班一色。"""
    if not _mpl_ready(): return None
    names = sorted(class_stats.keys())
    bins = ['90-100','80-89','70-79','60-69','50-59','40-49']
    # 仅保留有数据的段
    active = [b for b in bins if any(class_stats[n]['distribution'].get(b, {'count':0})['count'] > 0 for n in names)]
    if not active: return None
    x = np.arange(len(active)); w = 0.8 / len(names)
    fig, ax = plt.subplots(figsize=(10, 5))
    for i, n in enumerate(names):
        vals = [class_stats[n]['distribution'].get(b, {'count':0})['count'] for b in active]
        ax.bar(x + i*w, vals, w, label=n, color=C_MULTI[i % len(C_MULTI)], edgecolor='white', linewidth=0.5)
    ax.set_xticks(x + w*(len(names)-1)/2); ax.set_xticklabels(active)
    ax.set_ylabel('人数', fontsize=11)
    ax.yaxis.set_major_locator(plt.MaxNLocator(integer=True))
    ax.legend(loc='upper center', bbox_to_anchor=(0.5, 1.12), ncol=len(names), frameon=False, fontsize=10)
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    plt.tight_layout()
    return _save(fig)


def chart_class_components(class_stats):
    """分班级构成对比（≤3班）：平时/期末均值分组柱状图。"""
    if not _mpl_ready(): return None
    names = sorted(class_stats.keys())
    if len(names) > 3: return None
    x = np.arange(len(names)); w = 0.35
    u_means = [class_stats[n]['parts']['usual'].get('mean') or 0 for n in names]
    f_means = [class_stats[n]['parts']['final'].get('mean') or 0 for n in names]
    fig, ax = plt.subplots(figsize=(8, 5))
    b1 = ax.bar(x - w/2, u_means, w, label='平时成绩均值', color=C_MULTI[0], edgecolor='white')
    b2 = ax.bar(x + w/2, f_means, w, label='期末成绩均值', color=C_MULTI[1], edgecolor='white')
    for bars in (b1, b2):
        for bar in bars:
            ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.8, f'{bar.get_height():.1f}',
                    ha='center', va='bottom', fontsize=9)
    ax.set_xticks(x); ax.set_xticklabels(names)
    ax.set_ylabel('均值（分）', fontsize=11); ax.set_ylim(0, 105)
    ax.legend(loc='upper center', bbox_to_anchor=(0.5, 1.12), ncol=2, frameon=False, fontsize=10)
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    plt.tight_layout()
    return _save(fig)


# ==================== 数据辅助 ====================
def _dist_rows(dist, count):
    """分布表行：90-100/80-89/70-79/60-69/60以下/合计（reference §4.3模板）。"""
    rows = []
    for b in ['90-100','80-89','70-79','60-69']:
        d = dist.get(b, {'count':0,'pct':0.0})
        rows.append([b, d['count'], _p1(d['pct'])])
    below = _below60_n(dist)
    below_pct = round(below / count * 100, 1) if count else 0
    rows.append(['60以下', below, f'{below_pct}'])
    rows.append(['合计', count, '100.0'])
    return rows


def _pass_n(count, rate):
    return int(round(count * rate / 100))


def _f2(v):
    """均值/中位数/标准差/差值显示格式：保留两位小数（reference §3.4）；None 显示为破折号（D4），其他非数值原样返回。"""
    if v is None:
        return '—'
    try:
        return str(Decimal(str(float(v))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    except (TypeError, ValueError):
        return v


def _p1(v):
    """百分比显示格式：保留一位小数（reference §3.4）；None 显示为破折号（D4），其他非数值原样返回。"""
    if v is None:
        return '—'
    try:
        return str(Decimal(str(float(v))).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))
    except (TypeError, ValueError):
        return v


def _mean_cell(v):
    """构成表均值单元格：缺失显示'—'，否则'X.XX分'（D4）。"""
    return '—' if v is None else f'{_f2(v)}分'


def _below60_n(dist):
    """60分以下人数（由 stats.py distribution 输出确定性求和）。"""
    return sum(dist.get(b, {'count': 0})['count'] for b in ['50-59','40-49','30-39','20-29','10-19','0-9'])


class _Num:
    """表/图动态编号器：条件图表跳过时编号自动顺延，不得断号。"""
    def __init__(self):
        self._t = 0
        self._f = 0
    def tab(self):
        self._t += 1
        return f'表{self._t}'
    def fig(self):
        self._f += 1
        return f'图{self._f}'


# 成绩层次映射（第四章：分数段→层次，仅作成绩分布展示，不等同课程目标达成度）
GOAL_LEVELS = [
    ('优秀', '90-100', '全面掌握课程核心知识与能力'),
    ('良好', '80-89', '较好掌握课程主要内容'),
    ('中等', '70-79', '基本掌握课程基础知识'),
    ('及格', '60-69', '达到课程最低要求'),
]


def _goal_rows(dist, count):
    """成绩层次分布统计表行（第四章）。人数/占比由 stats.py distribution 确定性计算。"""
    rows = []
    for name, band, desc in GOAL_LEVELS:
        d = dist.get(band, {'count': 0, 'pct': 0.0})
        rows.append([name, band, d['count'], f'{_p1(d["pct"])}%', desc])
    b = _below60_n(dist)
    bp = round(b / count * 100, 1) if count else 0
    rows.append(['未达标', '60以下', b, f'{bp}%', '未达到课程基本要求，需重点关注'])
    return rows


def _good_above(dist, count):
    """良好及以上（80分以上）人数与占比（第四章成绩层次评价）。"""
    n = dist.get('90-100', {'count': 0})['count'] + dist.get('80-89', {'count': 0})['count']
    pct = round(n / count * 100, 1) if count else 0.0
    return n, pct


def _teaching_problems(count, std, min_v, max_v, dist, um, fm, parts_info, disc_d=None):
    """教学层面问题诊断（第六章）：
    每条 = (kind, 现象描述+数据支撑+可能原因分析, ctx)。全部数字来自 stats.py 输出及本脚本确定性计算。
    规则：平时-期末均值差>10分 / 标准差>15 / 单分数段占比>40% / 区分度指数<0.20/ 最薄弱构成项（恒输出）/
          极差>30分且标准差未超限 / 60-79分低分及格带占比>30%（或不足2条时兜底补足）。
    um/fm 允许为 None（整列缺失），此时跳过均值差类规则（D4）；disc_d 允许为 None（无区分度数据）。"""
    problems = []
    if um is not None and fm is not None and um - fm > 10:
        problems.append(('gap', f'期末成绩均值（{_f2(fm)}分）较平时成绩均值（{_f2(um)}分）低{_f2(um - fm)}分，'
                                f'提示部分学生平时学习投入不足、期末突击复习效果有限，也可能与期末试题侧重综合应用、难度相对偏高有关。', None))
    elif um is not None and fm is not None and fm - um > 10:
        problems.append(('usual_low', f'平时成绩均值（{_f2(um)}分）较期末成绩均值（{_f2(fm)}分）低{_f2(fm - um)}分，'
                                      f'提示过程性考核的区分度或评定标准有待复核，平时学习任务的完成质量需进一步核实。', None))
    if std > 15:
        problems.append(('spread', f'加权总分标准差为{_f2(std)}，超过15的判定阈值，最高分{max_v}分与最低分{min_v}分相差{_f2(max_v - min_v)}分，'
                                   f'学生间学习水平分化明显，统一教学进度可能难以兼顾不同基础的学生。', None))
    max_b = max(dist.items(), key=lambda x: x[1]['count']) if dist else None
    if max_b and max_b[1]['count'] > 0 and max_b[1]['pct'] > 40:
        problems.append(('concentrate', f'"{max_b[0]}"分数段人数达{max_b[1]["count"]}人，占比{_p1(max_b[1]["pct"])}%，超过40%的集中度判定阈值，'
                                        f'成绩高度集中，考核区分度可能不足；也需对照课程大纲核实是否存在教学内容覆盖盲区。', None))
    if disc_d is not None and disc_d < 0.20:
        problems.append(('low_disc', f'加权总分区分度指数为{_f2(disc_d)}，低于0.20的判定阈值，考核对不同水平学生的鉴别能力不足，'
                                     f'可能与试题难度梯度设置不足或平时成绩评定标准偏宽有关。', None))
    if len(parts_info) >= 2:
        weak_name, weak_mean = min(parts_info, key=lambda x: x[1])
        problems.append(('weak_part', f'各构成项中{weak_name}均值最低（{_f2(weak_mean)}分），'
                                      f'可能与该环节的评分尺度或学生掌握情况有关，需结合评分标准核实后再判断教学薄弱点。', weak_name))
    if (max_v - min_v) > 30 and std <= 15:
        problems.append(('range', f'最高分{max_v}分、最低分{min_v}分，极差达{_f2(max_v - min_v)}分，'
                                  f'学生个体差异较大，需同时关注高分段学生的发展潜力与低分段学生的基础薄弱问题。', None))
    n_low_pass = dist.get('60-69', {'count': 0})['count'] + dist.get('70-79', {'count': 0})['count']
    low_pass_pct = round(n_low_pass / count * 100, 1) if count else 0
    if low_pass_pct > 30 or (len(problems) < 2 and n_low_pass > 0):
        problems.append(('low_pass', f'处于60-79分区间的学生共{n_low_pass}人，占全体学生的{low_pass_pct}%，'
                                     f'该部分学生仅达到基本要求或基本掌握基础知识，知识掌握的上行空间有限，存在成绩回落风险。', None))
    return problems


def _advice_for(idx, kind, ctx):
    """第六章建议文本：与第六章编号问题一一对应，格式'针对问题X，建议……'。"""
    m = {
        'gap': '在期末前两周安排集中答疑与综合练习，强化知识整合与综合应用训练；同时优化平时成绩构成，增加阶段性测验比重，引导学生将学习投入分布在平时',
        'usual_low': '完善过程性考核体系，明确平时任务的评定标准与反馈机制，提高平时考核的区分度与严肃性，使过程性评价真实反映学生学习投入',
        'spread': '实施分层教学，针对基础薄弱学生开设辅导答疑与补弱训练，为学有余力的学生提供拓展性学习任务，兼顾不同层次学生的学习需求',
        'concentrate': '优化命题设计，合理调整易、中、难题目比例以提升考核区分度，并对照教学大纲核查考核范围与教学内容的一致性，消除覆盖盲区',
        'low_disc': '优化试题难度梯度设计，适当增加综合性、应用性题目比重，并复核平时成绩的评定标准与给分尺度，提升考核对不同水平学生的鉴别能力',
        'range': '建立学情跟踪机制，分别关注高分段学生的发展潜力与低分段学生的基础薄弱问题，开展个性化指导，逐步缩小个体差距',
        'low_pass': '关注60-79分区间学生的学习巩固，通过阶段性测验、课后拓展任务与及时讲评，推动该部分学生向更高层次进阶，防止成绩回落',
    }
    if kind == 'weak_part':
        act = {
            '平时成绩': '强化课堂互动、作业讲评与及时反馈，督促学生重视日常学习环节',
            '实验成绩': '加强实验指导与动手训练，增加开放性、综合性实验任务，提升实验教学质量',
            '期末成绩': '加强综合应用与知识整合能力训练，增加案例分析与综合性练习',
        }.get(ctx, '加强该构成环节的教学投入与训练强度')
        return f'针对问题{idx}，建议{act}，并持续跟踪该环节成绩的变化情况。'
    return f'针对问题{idx}，建议{m.get(kind, "结合教学实际制定针对性改进措施")}。'


def _small_sample_note(count):
    """小样本提示（grade-rules.md 样本量阈值<30），并入数据质量说明。"""
    if count < 30:
        return f'需要说明的是，本次考核参考人数为{count}人，属于小样本（少于30人），统计意义受限，相关指标仅供趋势参考。'
    return ''


def _quality_extra_lines(qs):
    """数据质量校验项文案（学号查重/总成绩一致性/序号查重/姓名异常）。
    qs 为 stats dict（单班级）或 overall dict（多班级）。仅生成说明文案，不修改任何数据。"""
    lines = []
    dup_sid = qs.get('duplicate_student_ids') or {}
    if dup_sid.get('count'):
        det = '、'.join(f'{d.get("id")}（出现{d.get("count")}次）' for d in dup_sid.get('details', [])[:3])
        lines.append(f'检测到{dup_sid["count"]}组重复学号：{det}，请核实是否为同一学生重复录入或录入错误')
    dup_seq = qs.get('duplicate_sequence') or {}
    if dup_seq.get('count'):
        within = dup_seq.get('scope') == 'within_class'

        def _seq_lbl(d):
            pre = (str(d.get('class')) + ' ') if d.get('class') else ''
            return f'{pre}序号{d.get("seq")}（出现{d.get("count")}次）'

        det = '、'.join(_seq_lbl(d) for d in dup_seq.get('details', [])[:3])
        kind = '班内重复序号' if within else '重复序号'
        lines.append(f'检测到{dup_seq["count"]}组{kind}：{det}，请核实原始数据是否存在重复行')
    we = qs.get('weighted_excluded') or {}
    if we.get('count'):
        _det = we.get('details', [])[:5]
        def _why(d):
            if d.get('missing_detail'):
                return '（' + '、'.join(d['missing_detail']) + '）'
            if d.get('missing'):
                return f"（缺{'、'.join(d['missing'])}）"
            return ''
        _txt = '、'.join(str(d.get('student_id') or f"第{d.get('record')}条") + _why(d) for d in _det)
        lines.append(f'{we["count"]}条记录因分项缺失或越界未纳入加权总分统计（{_txt}），'
                     f'这些记录不参与均值、分布、及格率等统计，避免"剩余分项直接相加"低估成绩')
    sg = qs.get('sequence_gaps') or {}
    if sg.get('count'):
        _miss = '、'.join(str(x) for x in (sg.get('missing') or [])[:10])
        _dup = (f'；另有 {sg.get("duplicate_count")} 个重复序号'
                if sg.get("duplicate_count") else '')
        _ms = sg.get("missing") or []
        _where = (f'缺 {_miss}' if len(_ms) <= 3
                  else f'{sg.get("min")}–{sg.get("max")} 之间缺 {len(_ms)} 个（{_miss}）')
        lines.append(f'检测到序号断号{sg["count"]}个：{_where}{_dup}，'
                     f'实际读取{sg.get("record_count")}条记录；断号可能意味着原始表格删行、漏读或重复编号，'
                     f'请先与班级名单/教务系统核对；若该序号是按班级列异常等已知口径主动剔除，'
                     f'请在报告中写明剔除依据，再使用本报告结论')
    sid = qs.get('student_id_issues') or {}
    if sid.get('count'):
        _det = '、'.join(f'第{d.get("record")}条{d.get("student_id")}（{d.get("issue")}）'
                        for d in sid.get('details', [])[:3])
        lines.append(f'检测到{sid["count"]}条学号格式异常：{_det}，统计按原值识别、未自动改写，请核实学籍数据')
    tc = qs.get('total_consistency') or {}
    if tc.get('checked') and tc.get('inconsistency_count'):
        _skip = f'；另有{tc["skipped_incomplete"]}条因分项不全未参与校验' if tc.get('skipped_incomplete') else ''
        lines.append(f'检测到{tc["inconsistency_count"]}条总成绩与分项加权重算不一致（最大偏差{_f2(tc.get("max_diff") or 0)}分）{_skip}，本报告以分项重算值为准，原始总成绩列仅作参考')
    ni = qs.get('name_issues') or {}
    if ni.get('count'):
        det = '、'.join(f'第{d.get("record")}条{d.get("issue")}' for d in ni.get('details', [])[:3])
        lines.append(f'检测到{ni["count"]}条姓名字段异常（{det}），仅提示、不修改原始数据')
    return lines


# ==================== 考核质量量化解读与纵向对比 ====================
def _num_txt(v):
    try:
        return f'{float(v):g}'
    except (TypeError, ValueError):
        return str(v)


def _interpret_difficulty(p):
    """难度系数解读（教学测量学通行口径，阈值见 grade-rules.md）：
    P≥0.85 偏易；0.70≤P<0.85 适中；0.60≤P<0.70 偏难；P<0.60 过难。"""
    if p is None:
        return None
    if p >= 0.85:
        return '试题偏易，建议关注考核的挑战度，适当增加综合性、应用性题目比重'
    if p >= 0.70:
        return '试题难度适中，难度设置基本合理'
    if p >= 0.60:
        return '试题偏难，但仍处于可接受区间，需关注低分段学生的学习情况'
    return '试题明显偏难，建议复核命题难度设置与教学目标的匹配度'


def _interpret_disc(d):
    """区分度指数解读（27%高低分组法，教学测量学通行口径）：
    D≥0.40 优秀；0.30≤D<0.40 良好；0.20≤D<0.30 尚可；D<0.20 差。"""
    if d is None:
        return None
    if d >= 0.40:
        return '区分度优秀，考核能够有效鉴别不同水平的学生'
    if d >= 0.30:
        return '区分度良好，考核具有合理的水平鉴别能力'
    if d >= 0.20:
        return '区分度尚可、有待提升，建议优化试题难度梯度'
    return '区分度较差，考核的水平鉴别能力不足，建议复核命题设计与平时成绩评定标准'


def _fmt_score_delta(delta):
    """分数变化文本（纵向对比）。"""
    if delta > 0: return f'提高{_f2(delta)}分'
    if delta < 0: return f'下降{_f2(abs(delta))}分'
    return '持平'


def _fmt_pct_delta(delta):
    """百分点变化文本（纵向对比）。"""
    if delta > 0: return f'提高{_p1(delta)}个百分点'
    if delta < 0: return f'下降{_p1(abs(delta))}个百分点'
    return '持平'


def _history_section(doc, hc, multi=False, label='（六）'):
    """（四）与上次考核纵向对比。history_comparison.available=true 时渲染，
    未提供 --history 或无法对比时静默跳过（降级规则见 edge-cases E22）。全部数字来自 stats.py 输出。"""
    if not hc or not hc.get('available'):
        return
    add_h2(doc, label + '与上期对比（复诊）')
    ov = hc.get('overall') or {}
    label = hc.get('previous_label') or '上次考核'
    comp = bool(hc.get('composition_changed'))
    om = hc.get('overall_matched') or {}
    parts_txt = []
    if 'mean_now' in ov:
        if comp:
            parts_txt.append(f'两期参与人数不同（上期{ov.get("count_prev", "—")}人、本期{ov.get("count_now", "—")}人），'
                             f'总体均值分别为{_f2(ov["mean_prev"])}分与{_f2(ov["mean_now"])}分，'
                             f'因样本构成变化不宜直接比较')
        else:
            parts_txt.append(f'总体加权总分均值由{_f2(ov["mean_prev"])}分变为{_f2(ov["mean_now"])}分，{_fmt_score_delta(ov["delta_mean"])}')
    if 'pass_rate_now' in ov:
        if comp:
            parts_txt.append(f'总体及格率由{_p1(ov["pass_rate_prev"])}%变为{_p1(ov["pass_rate_now"])}%'
                             f'（样本构成不同，不宜直接比较）')
        else:
            parts_txt.append(f'及格率由{_p1(ov["pass_rate_prev"])}%变为{_p1(ov["pass_rate_now"])}%，{_fmt_pct_delta(ov["delta_pass_rate"])}')
    if 'excellent_rate_now' in ov:
        if comp:
            parts_txt.append(f'总体优秀率由{_p1(ov["excellent_rate_prev"])}%变为{_p1(ov["excellent_rate_now"])}%'
                             f'（样本构成不同，不宜直接比较）')
        else:
            parts_txt.append(f'优秀率由{_p1(ov["excellent_rate_prev"])}%变为{_p1(ov["excellent_rate_now"])}%，{_fmt_pct_delta(ov["delta_excellent_rate"])}')
    if not comp and 'count_now' in ov and ov.get('count_prev') != ov.get('count_now'):
        parts_txt.append(f'参考人数由{ov["count_prev"]}人变为{ov["count_now"]}人')
    if parts_txt:
        add_body(doc, f'与上次考核（{label}）相比，' + '；'.join(parts_txt) + '。')
    if comp:
        if hc.get('composition_note'):
            add_body(doc, hc['composition_note'])
        if om.get('mean_now') is not None:
            _mt = (f'按同一批可匹配学生口径（两期均有总分、共{om.get("count")}人）：加权总分均值由'
                   f'{_f2(om.get("mean_prev"))}分变为{_f2(om.get("mean_now"))}分，'
                   f'{_fmt_score_delta(om.get("delta_mean"))}')
            if om.get('pass_rate_now') is not None:
                _mt += (f'；及格率由{_p1(om.get("pass_rate_prev"))}%变为{_p1(om.get("pass_rate_now"))}%，'
                        f'{_fmt_pct_delta(round(om["pass_rate_now"] - om["pass_rate_prev"], 1))}')
            if om.get('excellent_rate_now') is not None:
                _mt += (f'；优秀率由{_p1(om.get("excellent_rate_prev"))}%变为{_p1(om.get("excellent_rate_now"))}%，'
                        f'{_fmt_pct_delta(round(om["excellent_rate_now"] - om["excellent_rate_prev"], 1))}')
            add_body(doc, _mt + '；该口径回答的是"同一批学生进退步"，与上方总体均值不可混用。')
    dm = (om.get('delta_mean') if comp and om.get('mean_now') is not None else ov.get('delta_mean'))
    dp = (round(om.get('pass_rate_now', 0) - om.get('pass_rate_prev', 0), 1)
          if comp and om.get('pass_rate_now') is not None else ov.get('delta_pass_rate'))
    if dm is not None and dp is not None:
        if dm > 0 and dp >= 0:
            add_body(doc, '总体来看，本次成绩较上次有所提升，教学改进措施初见成效，呈持续向好态势。')
        elif dm < 0 and dp <= 0:
            add_body(doc, '总体来看，本次成绩较上次有所回落，需结合教学进度、生源构成与考核难度进一步分析原因，制定针对性改进措施。')
        else:
            add_body(doc, '总体来看，各项指标互有升降，需结合各成绩构成项的变化与教学实际进一步分析。')
    elif dm is not None and comp and abs(dm) < 3:
        add_body(doc, '按同一批可匹配学生口径，本次成绩与上次基本持平；总体均值的变化主要来自样本构成，不宜解读为教学效果变化。')
    if hc.get('config_match') is False:
        cp = hc.get('config_prev') or {}; cn = hc.get('config_now') or {}
        add_body(doc, f'需要说明的是，两次考核的成绩构成比例不一致（上次为平时{cp.get("usual_pct", "—")}%/实验{cp.get("experiment_pct", "—")}%/期末{cp.get("final_pct", "—")}%，'
                      f'本次为平时{cn.get("usual_pct", "—")}%/实验{cn.get("experiment_pct", "—")}%/期末{cn.get("final_pct", "—")}%），对比结果仅供趋势参考。')
    if multi and hc.get('classes'):
        cls_items = []
        for cname in sorted(hc['classes'].keys()):
            cc = hc['classes'][cname]
            if not cc.get('matched'):
                continue
            frag = f'{cname}均值{_fmt_score_delta(cc.get("delta_mean", 0))}'
            if cc.get('matched_by') == '班号':
                frag += '（按班号匹配）'
            if 'delta_pass_rate' in cc:
                frag += f'、及格率{_fmt_pct_delta(cc["delta_pass_rate"])}'
            cls_items.append(frag)
        if cls_items:
            add_body(doc, '分班级纵向变化如下：' + '；'.join(cls_items) + '。')
        unmatched = hc.get('unmatched_classes') or []
        if unmatched:
            add_body(doc, f'{"、".join(unmatched)}在历史报告中无对应数据，未进行班级层面纵向对比。')
    stu = hc.get('students') or {}
    if stu.get('available'):
        up = '、'.join(f"{p.get('sid_label') or '（未编号）'}（{p['delta']:+.1f}）" for p in (stu.get('progress') or [])[:5]) or '无'
        down = '、'.join(f"{p.get('sid_label') or '（未编号）'}（{p['delta']:+.1f}）" for p in (stu.get('decline') or [])[:5]) or '无'
        add_body(doc, f'逐人变化：与上期相比进步3分以上 {up}；退步3分以上 {down}。'
                      '逐人对比仅在上期为 report.json 时可用；报告/看板只能做总体与班级对比。')
    kp = hc.get('knowledge') or {}
    if kp.get('available') and kp.get('items'):
        worst = sorted([x for x in kp['items'] if x.get('delta') is not None], key=lambda x: x['delta'])[:5]
        if worst:
            add_body(doc, '知识点纵向变化（降幅前5）：' + '；'.join(
                f"{x['name']} {_f2(x.get('prev'))}→{_f2(x.get('now'))}（{x['delta']:+.2f}）" for x in worst) + '。')


def _exam_section(doc, comp, ep, exam_info, multi=False, n_cls=0, qd=None):
    """第二章 考核情况分析：
    合理性说明 + 构成项考核内容描述 + 覆盖面说明 + 试卷结构分析（用户提供才写，否则输出推断注明）
    + 考核质量量化分析（难度系数/区分度指数，数字来自 stats.py 输出，qd 为统计数据 dict）。
    多班级模式追加各班考核方式一致性说明。严禁编造题型分值。"""
    if ep > 0:
        add_body(doc, f'本次考核采用"{comp}"的加权方式，平时成绩主要考核学生的出勤情况、作业完成质量与课堂参与度，'
                      f'实验成绩主要考核学生的实验操作规范、实验报告质量与动手解决问题的能力，'
                      f'期末成绩主要考核学生对课程核心知识的综合掌握与应用能力，涵盖了过程性评价与终结性评价，考核方式较为全面。')
        cover = '平时、实验与期末相结合的模式贯穿课程教学全过程，覆盖了课堂教学、实验实践与综合复习等主要教学环节'
    else:
        add_body(doc, f'本次考核采用"{comp}"的加权方式，平时成绩主要考核学生的出勤情况、作业完成质量与课堂参与度，'
                      f'期末成绩主要考核学生对课程核心知识的综合掌握与应用能力，涵盖了过程性评价与终结性评价，考核方式较为全面。')
        cover = '平时与期末相结合的模式贯穿课程教学全过程，覆盖了课堂教学与综合复习等主要教学环节'
    if exam_info:
        add_body(doc, f'期末考试试卷结构为：{exam_info}。其题型与分值设置是否覆盖课程主要教学内容、是否与考核目标匹配，需结合课程大纲逐项核对。')
        add_body(doc, f'从考核形式看，{cover}；但覆盖面是否完整、与课程目标是否匹配，仅凭成绩数据无法判定，需结合课程大纲与试卷逐题分析核实，本报告不作“无盲区”结论。')
    else:
        add_body(doc, f'从考核形式看，{cover}；但覆盖面是否完整、与课程目标是否匹配，仅凭成绩数据无法判定，需结合课程大纲与试卷逐题分析核实，本报告不作“无盲区”结论。')
    # 考核质量量化分析（难度系数/区分度指数，数字全部来自 stats.py 输出）
    if qd:
        diff = qd.get('difficulty') or {}
        disc = qd.get('discrimination') or {}
        p_final = diff.get('final_p'); p_total = diff.get('total_p')
        if p_final is not None:
            p_use, p_name = p_final, '期末考试'
        elif p_total is not None:
            p_use, p_name = p_total, '加权总分'
        else:
            p_use = None
        if p_use is not None:
            itp = _interpret_difficulty(p_use)
            _p_txt = f'从考核质量的量化指标来看，本次{p_name}难度系数为{_f2(p_use)}，{itp}。'
            if p_final is not None and p_total is not None and _f2(p_final) != _f2(p_total):
                _p_txt += f'（按加权总分计难度系数为{_f2(p_total)}，两者口径不同，勿混用）'
            add_body(doc, _p_txt)
        D = disc.get('D')
        if D is not None:
            itd = _interpret_disc(D)
            add_body(doc, f'加权总分的区分度指数为{_f2(D)}（按高低分组各27%的方法计算，高低分组各{disc.get("group_n")}人），{itd}。')
    if multi:
        add_body(doc, f'各教学班（共{n_cls}个）均采用统一的考核方式与成绩构成比例；'
                      f'但评分尺度是否一致仍需结合班际差异诊断核实，不宜直接据此判定教学水平高低。')


def _diagnosis_block(doc, qd):
    """第六章"学情诊断要点"：与 HTML 学情看板同源，列出高/中/提示等级发现及验证指标（教学发现优先，数据口径发现殿后）。

    qd 为单班 stats 或多元班级的 overall 字典；诊断块由 stats.py 调用 diagnostics.py 生成。
    """
    diag = (qd or {}).get('diagnosis') or {}
    findings = diag.get('findings') or []
    rank = {'high': 0, 'medium': 1, 'info': 2}
    data_ids = {'F1', 'F8', 'F13'}   # 数据口径类发现排在教学发现之后，避免挤占教学要点
    teach = sorted([f for f in findings if f.get('severity') in rank and f.get('id') not in data_ids],
                   key=lambda f: rank[f['severity']])
    data = sorted([f for f in findings if f.get('severity') in rank and f.get('id') in data_ids],
                  key=lambda f: rank[f['severity']])
    top = (teach + data)[:4]
    if not top:
        add_body(doc, '本次数据未触发结构性预警。建议结合课程目标、过程性数据与学情访谈继续观察，不据此判定教学效果优劣。')
        return
    rx = {r.get('id'): r for r in (diag.get('prescriptions') or [])}
    add_body(doc, f'以下要点与学情看板同源（共 {len(findings)} 条发现，按教学发现优先、数据口径发现殿后选取 {len(top)} 条），'
                  f'每条均附证据字段，便于核对：')
    for i, f in enumerate(top, 1):
        ev = '；'.join(f'{e.get("label")}={e.get("value")}' for e in (f.get('evidence') or [])[:3])
        add_body(doc, f'要点{i}（{f.get("title")}）：{f.get("claim")}' + (f'证据：{ev}。' if ev else ''))
        r = rx.get('P-' + f.get('id', ''))
        if r:
            add_body(doc, f'改进方向：{r.get("action")}；验证指标：{r.get("metric")}。')



def _provenance_section(doc, s):
    """数据来源与口径：把每个分析块对应的输入列清楚，未提供就写明未提供。"""
    rows = [
        ['成绩统计与分布', '成绩表（学号、分项成绩、总成绩）', '已提供'],
        ['个体画像与分层', '成绩表（加权总分与分项）', '已提供'],
        ['课程目标达成度', '课程大纲（目标—考核环节权重）',
         '已提供' if s.get('attainment') else '未提供，不生成'],
        ['知识点掌握', '知识点得分（成绩表知识点列或长表）',
         '已提供' if ((s.get('knowledge') or {}).get('available')) else '未提供，只列提纲'],
        ['过程性证据', '出勤、作业、实验完成度等过程数据',
         '已提供' if ((s.get('process') or {}).get('available')) else '未提供，不生成'],
        ['纵向复诊', '上学期 report.json / 报告 docx / 看板 html',
         '已提供' if ((s.get('history_comparison') or {}).get('available')) else '未提供，不生成'],
    ]
    add_h1(doc, '附录  数据来源与口径')
    add_body(doc, '本报告所有数字均由下列输入直接计算或按明示权重推导；未提供的材料不生成对应分析，也不做补值或推断。')
    make_table(doc, ['分析内容', '数据来源', '本次状态'], rows, widths_key=None, first_col_left=True)


def _scope_text(s):
    provided = ['成绩表']
    if s.get('attainment'):
        provided.append('课程大纲')
    if ((s.get('knowledge') or {}).get('available')):
        provided.append('知识点得分')
    if ((s.get('process') or {}).get('available')):
        provided.append('过程性数据')
    if ((s.get('history_comparison') or {}).get('available')):
        provided.append('上期结果')
    optional = ['课程大纲', '知识点得分', '过程性数据', '上期结果']
    missing = [x for x in optional if x not in provided]
    txt = '本次输入为：' + '、'.join(provided)
    if missing:
        txt += '；未提供：' + '、'.join(missing) + '，报告不呈现对应分析'
    return txt + '。'


def _attainment_blocks(doc, at, num, obj_no='二', kp_no='三'):
    """课程目标与知识点达成度（环节级映射）。"""
    objs = at.get("objectives") or []
    if not objs:
        return
    comp_name = {"usual": "平时", "experiment": "实验", "final": "期末"}
    add_h2(doc, f'（{obj_no}）课程目标达成度')
    rows = []
    for o in objs:
        w = "、".join(f"{comp_name.get(k, k)}{round(v * 100)}%" for k, v in (o.get("weights") or {}).items())
        rows.append([o.get("id"), (o.get("desc") or "—"), w,
                     _f2(o.get("mean")) if o.get("mean") is not None else "—",
                     f"{o.get('rate')}%" if o.get("rate") is not None else "—", o.get("level") or "—"])
    t = num.tab()
    add_table_caption(doc, f'{t}  课程目标达成度统计表（环节级）')
    make_table(doc, ['目标', '目标描述', '支撑环节', '达成度', '达成率', '评价'], rows)
    add_body(doc, '达成度按大纲给定的“考核环节:权重”加权学生分项得分计算（百分制），为环节级映射（未含题级得分）；'
                  '达成度≥70 分记为“达成”，60–70 分为“基本达成”，低于 60 分为“未达成”；'
                  '达成率=该目标加权得分≥60 分的学生占比。')
    if any('统一映射' in str(w) for w in (at.get('warnings') or [])):
        add_body(doc, '注：本次大纲未给出课程目标与考核环节的逐一对应关系，按课程总评构成统一映射到全部目标；'
                      '各目标达成度相同属口径结果，不代表各目标实际达成情况一致，建议后续补齐“目标—环节”映射后重算。')
    weak = [o for o in objs if o.get("mean") is not None and o["mean"] < 60]
    if weak:
        add_body(doc, '未达成目标：' + '、'.join(f"{o['id']}（{_f2(o['mean'])}分）" for o in weak) +
                      '。建议逐项核对支撑环节与评分标准，安排补偿教学并在下次考核中复测；'
                      '本节结论只到考核环节，不指向具体题目。')
    else:
        add_body(doc, '各课程目标均达到基本达成及以上水平；仍需结合支撑环节的评分标准复核，避免“分数达标但能力未达”的误判。')

    all_kps = at.get("knowledge_points") or []
    kps = [k for k in all_kps if k.get("mean") is not None]
    outline_kps = [k for k in all_kps if k.get("mean") is None]
    if not kps and outline_kps:
        add_h2(doc, f'（{kp_no}）知识点提纲')
        add_body(doc, f'大纲按章节列出 {len(outline_kps)} 个知识点；本次未提供知识点得分（或大纲未给环节权重），'
                      f'本节只列提纲，不计算掌握度，也不据此下“薄弱”结论：'
                      + '；'.join(f"{k.get('id')} {k.get('name')}" for k in outline_kps[:12]) + '。')
    if kps:
        add_h2(doc, f'（{kp_no}）知识点掌握情况')
        _env_kps = [k for k in kps if str(k.get('method') or '') != '成绩表知识点得分']
        rows = [[k.get("id"), k.get("name") or "—", k.get("objective") or "—",
                 _f2(k.get("mean")), f"{k.get('rate')}%",
                 (k.get("level") or "—") + ("（环节级推断）" if k in _env_kps else "")]
                for k in kps]
        t = num.tab()
        _lvl = ('题级' if not _env_kps
                else ('题级，缺失项为环节级推断' if len(_env_kps) < len(kps) else '环节级'))
        add_table_caption(doc, f'{t}  知识点掌握统计表（{_lvl}）')
        make_table(doc, ['知识点', '名称', '对应目标', '得分率', '及格率', '评价'], rows)
        if _env_kps:
            add_body(doc, f'其中 {len(_env_kps)} 个知识点在成绩表中没有题级得分，得分率由大纲支撑环节加权推断，'
                          f'属环节级参考；这部分知识点只能说明“所在环节的总体表现”，不能判断具体题目的掌握情况。')
        weak_kp = [k for k in kps if k["mean"] < 60]
        if weak_kp:
            add_body(doc, '得分率低于 60% 的知识点：' +
                          '、'.join(f"{k['id']}（{k['name'] or ''}，{_f2(k['mean'])}分）" for k in weak_kp[:6]) +
                          '。建议安排专题复习与变式练习，并在下次形成性测验中复测。')
        if outline_kps:
            add_body(doc, '另有 ' + str(len(outline_kps)) + ' 个知识点只出现在章节提纲中，未赋分/未映射环节，不计算掌握度：'
                          + '；'.join(f"{k.get('id')} {k.get('name')}" for k in outline_kps[:10]) + '。')
    if at.get("warnings"):
        add_body(doc, '大纲校验提示：' + '；'.join(str(w) for w in at["warnings"][:5]) + '。')


_SEC_CN = '一二三四五六七八九十'


def _optional_section_labels(s, start=4):
    """第三章可选小节连续编号：知识点掌握 / 过程性证据 / 与上期对比。

    三节各自按数据可用性跳过，编号必须按“实际渲染顺序”顺延，否则 history 有、process 无时
    会出现（四）→（六）跳号（评审 P3 复现项）。
    """
    kn = s.get('knowledge') or {}
    flags = [
        ('knowledge', bool(kn.get('available') and kn.get('items'))),
        ('process', bool((s.get('process') or {}).get('available'))),
        ('history', bool((s.get('history_comparison') or {}).get('available'))),
    ]
    out, i = {}, start
    for key, ok in flags:
        if not ok:
            continue
        out[key] = f'（{_SEC_CN[i - 1]}）' if i - 1 < len(_SEC_CN) else f'（{i}）'
        i += 1
    return out


def _knowledge_section(doc, kn, num, label='（四）'):
    """知识点掌握（来自成绩表知识点列/长表；与大纲达成度互补）。"""
    items = (kn or {}).get("items") or []
    if not (kn or {}).get("available") or not items:
        return False
    add_h2(doc, f'{label}知识点掌握情况（按成绩表）')
    rows = [[i.get('name'), _f2(i.get('mean')), f"{i.get('pass_rate')}%",
             ('%.2f' % i['r']) if i.get('r') is not None else '—',
             '薄弱' if i.get('weak') else ('参照' if i.get('reference') else '—')] for i in items]
    t = num.tab()
    add_table_caption(doc, f'{t}  知识点得分统计表')
    make_table(doc, ['知识点', '平均得分率', '及格率', '与总分相关 r', '状态'], rows)
    add_body(doc, '知识点得分不参与加权总分，只用于拆分结构：平均得分率低于 60% 记为薄弱；'
                  '与总分相关 r 过低说明该知识点得分与整体掌握程度不一致，需复核评分或教学覆盖。')
    cov = (kn or {}).get('coverage') or {}
    if cov.get('missing'):
        add_body(doc, '大纲中的以下知识点没有对应成绩数据，未纳入本表：' +
                      '、'.join(str(x) for x in cov['missing'][:8]) + '。')
    return True


def _process_section(doc, s, num, label='（五）'):
    """过程性证据（出勤/作业/实验完成度）：补充判断，不改变加权总分。"""
    pr = (s or {}).get('process') or {}
    if not pr.get('available'):
        return
    add_h2(doc, label + '过程性证据（出勤/作业/实验完成度）')
    q = pr.get('quality') or {}
    _body = (f'过程性指数均值 {pr.get("index_mean")}，与加权总分的相关 r={_f2(pr.get("corr_total"))}；'
             f'过程数据只用于补充判断，不改变加权总分与分层结果。')
    if q.get('missing'):
        _body += (f' 过程性数据覆盖 {q.get("coverage")} 人（{q.get("coverage_pct")}%），'
                  f'{q.get("missing")} 人无可用过程数据、未纳入本次预警。')
    if q.get('out_of_range_count'):
        _samples = q.get('out_of_range_samples') or []
        _s = f'（如 {_samples[0].get("column")} "{_samples[0].get("value")}"，{_samples[0].get("reason")}）' if _samples else ''
        _body += (f' 另有 {q.get("out_of_range_count")} 个越界/量纲不明值已隔离，不参与过程指数计算{_s}；'
                  f'请按 0–1 或 0–100 统一量纲后重跑。')
    add_body(doc, _body)
    risk = pr.get('at_risk') or []
    total = int(pr.get('at_risk_count') or len(risk))
    if risk:
        shown = risk[:10]
        t = num.tab()
        _cap = f'过程性预警名单（共 {total} 人' + (f'，列出前 {len(shown)} 人' if total > len(shown) else '') + '）'
        add_table_caption(doc, f'{t}  {_cap}')
        rows = [[p.get('id') or f'第{p.get("record")}条', _f2(p.get('index')),
                 '、'.join(p.get('flags') or []) or '—',
                 p.get('advice') or '按标记项逐人核对，安排补做/约谈并留痕']
                for p in shown]
        make_table(doc, ['编号', '过程性指数', '标记', '建议'], rows)
        add_body(doc, '建议逐人核对缺勤、欠交与实验未完成项，安排补做并留痕；过程数据缺失的学生不进预警名单，覆盖与隔离情况见上。'
                      + (f' 完整预警名单（{total} 人）见 report.json 的 process.at_risk_all。' if total > len(shown) else ''))


def _learners_chapter(doc, block, num):
    """第五章：个体学情与分层建议（逐生画像 + 重点关注名单）。

    画像数据来自 stats["learners"]；报告只呈现编号，姓名/学号不进入文档。
    """
    if not block or not (block.get("profiles") or []):
        return
    sm = block.get("summary") or {}
    np = sm.get("n_profiles") or 0
    add_h1(doc, '五、个体学情与分层建议')
    add_body(doc, f'在总体与班级统计之外，本次对 {np} 条记录逐生形成画像：按“总分 + 分项短板 + 临界/分项均衡”规则划分层次，并给出风险等级与可执行建议。'
                  f'其中纳入加权统计 {sm.get("n_included", 0)} 人、未纳入 {sm.get("n_excluded", 0)} 人；'
                  f'高风险 {sm.get("n_high_risk", 0)} 人、中风险 {sm.get("n_medium_risk", 0)} 人、不及格 {sm.get("n_fail", 0)} 人。')

    add_table_caption(doc, f'{num.tab()}  学情分层统计表')
    desc = {'拔尖': '总分≥90，或处于前列且无短板',
            '良好': '总分80–89，整体达标',
            '达标': '总分60–79，需关注薄弱分项',
            '预警': '总分<60，优先干预',
            '未纳入': '分项缺失/越界，需先核对原始数据'}
    rows = []
    for t in (block.get('tiers') or []):
        cnt = t.get('count', 0)
        pct = (cnt / np * 100) if np else 0
        rows.append([t.get('name'), f'{cnt}人', f'{pct:.1f}%', desc.get(t.get('name'), '')])
    make_table(doc, ['层次', '人数', '占比', '口径说明'], rows)

    add_body(doc, '分层只用于教学组织与资源投放，不作为处分、评优或标签依据；同一学生可同时存在“总分达标”与“分项短板”，需结合画像逐条查看。')

    wl = (block.get('watchlist') or [])[:10]
    if wl:
        groups, seen = [], {}
        for p in wl:
            key = (p.get('advice') or '').strip()
            if key not in seen:
                seen[key] = []
                groups.append((key, seen[key]))
            seen[key].append(p)
        add_table_caption(doc, f'{num.tab()}  重点关注名单（{len(wl)} 人，按建议动作归并为 {len(groups)} 组）')
        wrows = []
        for gi, (advice, ps) in enumerate(groups, 1):
            flags = '、'.join(ps[0].get('flags') or []) or '—'
            members = '、'.join(f"{p.get('id')}（{p.get('total'):.1f}/{p.get('rank') or '—'}）"
                                if p.get('total') is not None else f"{p.get('id')}（—/{p.get('rank') or '—'}）"
                                for p in ps)
            wrows.append([f'组{gi}：{flags}', f'{len(ps)}人', members, advice])
        make_table(doc, ['组别与共同特征', '人数', '成员（编号·总分/名次）', '统一建议'], wrows, widths_key='watch')
        add_body(doc, '同组学生的问题形态与建议动作一致，故合并呈现。')

    add_body(doc, '建议按“预警—临界—短板—拔尖”的顺序使用名单：先对预警学生一对一谈话并安排两周补偿练习，再对临界与短板学生做专项训练，最后给拔尖学生补充拓展任务；两周后用小测或作业复查，形成“识别—干预—复诊”的闭环。')

# ==================== 单班级报告（八章） ====================
def _generate_single(s, doc, course_name, semester, unit_name, teacher="", exam_form="", exam_info=""):
    count = s['count']; mean = s['mean']; median = s['median']; std = s['std']
    min_v = s['min']; max_v = s['max']
    er = s['excellent_rate']; pr = s['pass_rate']; fr = s['fail_rate']
    u = s['parts']['usual']; f = s['parts']['final']; ex = s['parts'].get('experiment', {})
    cfg = s.get('config', {}); up = cfg.get('usual_pct', 40); fpct = cfg.get('final_pct', 60); ep = cfg.get('experiment_pct', 0)
    dist = s.get('distribution', {}); norm = s.get('normalization', {})
    um_raw = u.get('mean'); fm_raw = f.get('mean')
    um = um_raw or 0; fm = fm_raw or 0; diff_v = round(abs(um - fm), 2)
    has_fail = fr > 15; has_diff = diff_v > 15
    charts = []
    num = _Num()

    # 开篇（reference §3.1/§9.1）
    raw_total = s.get('total_records', count)
    excluded_n = (s.get('weighted_excluded') or {}).get('count', 0)
    add_body(doc, f'为准确掌握《{course_name}》课程的教学效果，全面了解学生的学习情况，现对{semester}该课程{raw_total}条成绩记录（其中{count}人纳入加权统计）进行统计分析，具体情况如下。')

    # 一、课程及考核基本情况
    add_h1(doc, '一、课程及考核基本情况')
    comp = f'平时成绩×{up:g}%' + (f' + 实验成绩×{ep:g}%' if ep > 0 else '') + f' + 期末成绩×{fpct:g}%'
    # 用户未提供的字段整行省略，禁止[待填写]占位符
    info_rows = [['课程名称', course_name], ['学期', semester]]
    if teacher:
        info_rows.append(['授课教师', teacher])
    info_rows += [['参考人数（原始记录）', f'{raw_total}人'], ['纳入加权统计', f'{count}人'],
                  ['考核方式', exam_form or '过程性评价与终结性评价相结合'], ['成绩构成', comp]]
    make_table(doc, ['项目', '内容'], info_rows, widths_key='basic', first_col_left=False)
    # 有脏数据/缺失时禁止写"数据完整有效"
    if s.get('data_completeness') == '完整':
        add_body(doc, f'本课程共有{count}名学生参加考核，成绩数据完整有效。总成绩按"{comp}"加权计算。')
    else:
        add_body(doc, f'本课程原始成绩记录{raw_total}条，其中{excluded_n}条因分项缺失或越界未纳入加权统计，实际纳入{count}人。'
                      f'总成绩按"{comp}"加权计算，数据清洗与校验详情见第六章数据质量说明。')
    add_body(doc, _scope_text(s))
    if exam_form:
        form_txt = f'本课程考核采用{exam_form}方式，考核方案兼顾过程性评价与终结性评价；'
    else:
        form_txt = '本课程考核采用过程性评价与终结性评价相结合的方式；'
    if s.get('attainment'):
        add_body(doc, form_txt + '已接入课程大纲，按大纲给出的考核环节权重计算课程目标达成度（环节级，见第四章）；命题覆盖面仍需结合试卷核对。')
    else:
        add_body(doc, form_txt + '其与课程目标的匹配度及命题覆盖面，需结合课程大纲进一步核对（本报告未接入大纲）。')

    # 二、考核情况分析（含难度/区分度量化分析）
    add_h1(doc, '二、考核情况分析')
    _exam_section(doc, comp, ep, exam_info, qd=s)

    # 三、成绩统计分析
    add_h1(doc, '三、成绩统计分析')

    add_h2(doc, '（一）总体统计')
    t1 = num.tab()
    add_table_caption(doc, f'{t1}  总体统计指标表')
    make_table(doc, ['指标', '数值'], [
        ['参与加权统计人数', f'{count}人' + (f'（原始{s.get("total_records")}条）' if s.get("total_records") and s.get("total_records") != count else '')],
        ['未纳入加权统计', f'{(s.get("weighted_excluded") or {}).get("count", 0)}人（分项缺失/越界）'],
        ['加权总分均值', f'{_f2(mean)}分'], ['中位数', f'{_f2(median)}分'],
        ['最高分', f'{max_v}分'], ['最低分', f'{min_v}分'], ['标准差', f'{_f2(std)}'],
        ['及格率(≥60分)', f'{_p1(pr)}%（{_pass_n(count, pr)}人）'],
        ['优秀率(≥90分)', f'{_p1(er)}%（{_pass_n(count, er)}人）'],
        ['不及格率(<60分)', f'{_p1(fr)}%（{_pass_n(count, fr)}人）'],
    ], widths_key='core')
    add_body(doc, f'从{t1}可以看出，本课程加权总分均值为{_f2(mean)}分，中位数为{_f2(median)}分，标准差为{_f2(std)}。最高分{max_v}分，最低分{min_v}分，极差{_f2(max_v - min_v)}分。及格率为{_p1(pr)}%（{_pass_n(count, pr)}人），不及格率为{_p1(fr)}%（{_pass_n(count, fr)}人）。')

    add_h2(doc, '（二）分数段分布')
    c1 = chart_distribution(dist)
    f1 = None
    if c1:
        charts.append(c1)
        f1 = num.fig()
        add_image(doc, c1, 13)
        add_fig_caption(doc, f'{f1}  成绩分布统计图')
    t2 = num.tab()
    add_table_caption(doc, f'{t2}  成绩分布统计表')
    make_table(doc, ['分数段', '人数', '占比(%)'], _dist_rows(dist, count), bold_rows=(5,), widths_key='dist')
    max_b = max(dist.items(), key=lambda x: x[1]['count']) if dist else ('—', {'count': 0, 'pct': 0})
    lead = f'由{f1}及{t2}可知，' if f1 else f'从{t2}可以看出，'
    below60 = _below60_n(dist)
    txt = f'{lead}本次考核成绩主要集中于"{max_b[0]}"分数段，共{max_b[1]["count"]}人，占{_p1(max_b[1]["pct"])}%。'
    if has_fail:
        txt += f'60分以下不及格人数为{below60}人，不及格率为{_p1(fr)}%，超过15%的预警阈值，需引起关注。'
    else:
        txt += f'60分以下不及格人数为{below60}人，不及格率为{_p1(fr)}%，未超过15%的预警阈值。'
    add_body(doc, txt)
    c2 = chart_pass_pie(count, pr, fr)
    if c2:
        charts.append(c2)
        f2 = num.fig()
        add_image(doc, c2, 8)
        add_fig_caption(doc, f'{f2}  及格与不及格占比图')
        add_body(doc, f'由{f2}可知，及格学生{_pass_n(count, pr)}人，占{_p1(pr)}%；不及格学生{_pass_n(count, fr)}人，占{_p1(fr)}%。')
    else:
        # 单类别100%时不生成饼图，改用文字说明；单类别≥95%的极端占比同样改用文字说明
        if _pass_n(count, fr) == 0:
            add_body(doc, f'本次考核全员及格，不及格人数为0人，及格率100%。')
        elif _pass_n(count, pr) == 0:
            add_body(doc, f'本次考核全员不及格，及格人数为0人，不及格率100%，需引起高度关注。')
        elif pr >= 95:
            add_body(doc, f'本次考核及格率为{_p1(pr)}%，仅{_pass_n(count, fr)}人不及格，及格与不及格占比高度集中，不再以饼图形式展示。')
        elif fr >= 95:
            add_body(doc, f'本次考核不及格率为{_p1(fr)}%，仅{_pass_n(count, pr)}人及格，及格与不及格占比高度集中，不再以饼图形式展示，需引起高度关注。')

    add_h2(doc, '（三）成绩构成分析')
    t3 = num.tab()
    add_table_caption(doc, f'{t3}  各构成项统计表')
    crows = [['平时成绩', f'{up}%', u['count'], _mean_cell(um_raw), _f2(u['std']), u['max'], u['min']]]
    if ep > 0 and ex.get('count', 0) > 0:
        crows.append(['实验成绩', f'{ep}%', ex['count'], _mean_cell(ex.get('mean')), _f2(ex.get('std')), ex.get('max'), ex.get('min')])
    crows.append(['期末成绩', f'{fpct}%', f['count'], _mean_cell(fm_raw), _f2(f['std']), f['max'], f['min']])
    crows.append(['加权总分', '100%', count, _mean_cell(mean), _f2(std), max_v, min_v])
    make_table(doc, ['构成项', '比例', '人数', '均值', '标准差', '最高分', '最低分'], crows, bold_rows=(len(crows)-1,), widths_key='comp')
    c3 = chart_component_compare(um, fm, mean, u.get('std'), f.get('std'), std,
                                 e_mean=(ex.get('mean') if ep > 0 and ex.get('count', 0) > 0 else None),
                                 e_std=(ex.get('std') if ep > 0 else None))
    f3 = None
    if c3:
        charts.append(c3)
        f3 = num.fig()
        add_image(doc, c3, 13)
        add_fig_caption(doc, f'{f3}  构成项均值对比图')
    lead3 = f'由{f3}及{t3}可知，' if f3 else f'从{t3}可以看出，'
    if um_raw is None or fm_raw is None:
        t3txt = f'{lead3}部分构成项无有效成绩数据（整列缺失），构成项均值对比受限；加权总分均值为{_mean_cell(mean)}。'
    else:
        t3txt = f'{lead3}平时成绩均值为{_f2(um)}分，期末成绩均值为{_f2(fm)}分，两者相差{_f2(diff_v)}分。'
        if has_diff:
            t3txt += '差异超过15分的预警阈值，反映出过程考核与终结考核存在明显差距，可能与期末试卷难度偏高或学生期末复习投入不足有关。'
        elif diff_v > 10:
            t3txt += '平时成绩整体高于期末成绩，反映出部分学生在期末复习阶段投入不足，或期末考试难度相对偏高。'
        else:
            t3txt += f'该差值低于15分的预警阈值，未出现明显脱节；是否连贯仍需结合两次考核的内容覆盖对照判断。'
    add_body(doc, t3txt)
    _sec = _optional_section_labels(s)
    _knowledge_section(doc, s.get('knowledge'), num, _sec.get('knowledge', '（四）'))
    _process_section(doc, s, num, _sec.get('process', '（五）'))
    _history_section(doc, s.get('history_comparison'), label=_sec.get('history', '（六）'))

    # 四、成绩层次分布（+ 可选课程目标/知识点达成度）
    at = s.get('attainment') or {}
    add_h1(doc, ('四、成绩层次分布与课程目标达成度' + ('（目标环节级 / 知识点题级）' if any(str(k.get('method') or '') == '成绩表知识点得分' for k in (at.get('knowledge_points') or [])) else '（环节级）')) if at else '四、成绩层次分布')
    add_h2(doc, '（一）成绩层次分布')
    t4 = num.tab()
    add_table_caption(doc, f'{t4}  成绩层次分布统计表' + ('' if at else '（达成度替代）'))
    goal_rows = _goal_rows(dist, count)
    make_table(doc, ['分数层次', '分数段', '人数', '占比', '层次描述'], goal_rows, widths_key='goal')
    good_n, good_pct = _good_above(dist, count)
    fail_n = _pass_n(count, fr)
    high_achv = good_pct >= 50
    eval_txt = f'从{t4}可以看出，达到良好及以上水平（80分以上）的学生共{good_n}人，占{_p1(good_pct)}%，'
    eval_txt += '表明成绩分布重心偏上。' if high_achv else '表明成绩分布重心偏中低段，仍有较大提升空间。'
    if fail_n > 0:
        # 分布偏上时用转折“但仍有”；分布偏中低时不及格学生为同向证据，改用“其中仍有”，避免转折逻辑不顺
        conj = '但仍有' if high_achv else '其中仍有'
        eval_txt += f'{conj}{fail_n}名学生未达到基本要求（不及格率{_p1(fr)}%），需在后续教学中重点关注。'
    else:
        eval_txt += '全体学生均达到课程基本要求。'
    add_body(doc, eval_txt)
    top = max(goal_rows, key=lambda r: r[2])
    add_body(doc, f'从层次分布来看，"{top[0]}"层次（{top[1]}分）人数最多，共{top[2]}人，占{top[3]}，'
                  f'该层次学生{top[4]}。建议在巩固基础的同时，通过综合性、挑战性学习任务推动更多学生向良好及以上层次进阶。')
    if not at:
        add_body(doc, '本节不计算课程目标达成度：表中层次由分数段映射而来，仅反映成绩分布；真实达成度需课程目标与考核点支撑矩阵。')
    _attainment_blocks(doc, at, num)

    _learners_chapter(doc, s.get('learners'), num)

    # 六、存在问题分析
    add_h1(doc, '六、存在问题分析')
    add_h2(doc, '（一）不及格率分析')
    if has_fail:
        add_body(doc, f'本次考核不及格率为{_p1(fr)}%，超过15%的预警阈值，需引起关注。不及格学生共{_pass_n(count, fr)}人，建议任课教师关注低分段学生的薄弱环节，在后续教学中加强针对性辅导，并对不及格学生逐一分析原因（基础知识薄弱、学习方法不当、缺课较多等），制定帮扶方案。')
    else:
        add_body(doc, f'本次考核不及格率为{_p1(fr)}%，未超过15%的预警阈值，整体情况正常。')
    add_h2(doc, '（二）成绩分化分析')
    if um_raw is None or fm_raw is None:
        add_body(doc, '平时或期末成绩无有效数据（整列缺失），无法进行两者一致性比对。')
    elif has_diff:
        add_body(doc, f'平时成绩均值（{_f2(um)}分）与期末成绩均值（{_f2(fm)}分）相差{_f2(diff_v)}分，超过15分的预警阈值。建议审视期末试卷的难度和区分度是否合理，确保考核内容与课程教学目标一致，并适当提升平时考核的区分度。')
    else:
        add_body(doc, f'平时成绩均值（{_f2(um)}分）与期末成绩均值（{_f2(fm)}分）相差{_f2(diff_v)}分，未超过15分的预警阈值，平时考核与期末考核具有较好的一致性。')
    add_h2(doc, '（三）教学层面问题诊断')
    parts_info = []
    if um_raw is not None:
        parts_info.append(('平时成绩', um_raw))
    if ep > 0 and ex.get('count', 0) > 0 and ex.get('mean') is not None:
        parts_info.append(('实验成绩', ex.get('mean')))
    if fm_raw is not None:
        parts_info.append(('期末成绩', fm_raw))
    problems = _teaching_problems(count, std, min_v, max_v, dist, um_raw, fm_raw, parts_info,
                                  disc_d=(s.get('discrimination') or {}).get('D'))
    add_body(doc, '基于成绩数据模式，从教学层面诊断出以下问题：')
    for i, p in enumerate(problems, 1):
        add_body(doc, f'问题{i}：{p[1]}')
    add_h2(doc, '（四）课程层面诊断要点')
    _diagnosis_block(doc, s)
    add_h2(doc, '（五）数据质量说明')
    # 有效记录口径固定披露（有脏数据/缺失时不再写"数据完整有效"）
    total_rec = s.get('total_records', count)
    dirty_n = s.get('dirty_records_excluded', 0)
    q_open = f'本次分析基于{count}名学生的加权成绩（原始数据共{total_rec}条'
    q_open += f'，其中{dirty_n}条记录含越界成绩，越界值已隔离、不参与任何统计量' if dirty_n else ''
    q_open += '）。'
    miss = s.get('missing', {}); qps = []
    if miss:
        qps.append('存在少量数据缺失（' + '、'.join([f'{k}缺失{v}条' for k, v in miss.items()]) + '），已按统计规则处理')
    nn = s.get('non_numeric') or {}
    if nn.get('count'):
        sm = nn.get('samples', [])[:5]
        desc = '、'.join([f'第{x.get("row")}条"{x.get("col")}"列值"{x.get("value")}"' for x in sm])
        qps.append(f'检测到{nn["count"]}条非数值成绩记录（{desc}），已按缺失处理，请核对原始数据')
    for a in s.get('anomalies', []):
        if a.get('type') == '成绩超出0-100范围':
            sm = a.get('samples', [])[:5]
            desc = '、'.join([f'第{x.get("record")}条"{x.get("col")}"值{_num_txt(x.get("value"))}' for x in sm])
            # 越界值已剔除出统计计算（先隔离再计算）
            qps.append(f'检测到{a.get("value")}成绩记录超出0-100范围（{desc}），已剔除出统计计算、不参与任何统计量，请核对原始数据')
    qps.extend(_quality_extra_lines(s))   # 学号查重/序号查重/总成绩一致性/姓名异常
    nfw = norm.get('fullwidth_normalized', 0); npct = norm.get('percent_normalized', 0)
    if nfw or npct:
        pp = []
        if nfw: pp.append(f'{nfw}处全角数字')
        if npct: pp.append(f'{npct}处百分号格式')
        qps.append(f'数据预处理中自动修正了{"、".join(pp)}')
    if qps:
        # 数据质量说明分项成段（避免单段过长导致下游抽取/渲染截断）
        add_body(doc, q_open + '上述异常项已按"先隔离再计算"原则处理，全部统计量仅基于干净数据子集。')
        for q in qps:
            add_body(doc, q + '。')
        add_body(doc, '建议核对原始数据后确认分析结论。' + _small_sample_note(count))
    else:
        add_body(doc, q_open + '经检测，本次考核成绩数据质量良好，未发现缺失或异常数据。' + _small_sample_note(count))

    # 七、改进措施与教学建议（与第六章问题一一对应）
    add_h1(doc, '七、改进措施与教学建议')
    add_body(doc, '针对第六章诊断出的问题，逐条提出以下改进建议：')
    for i, p in enumerate(problems, 1):
        add_body(doc, _advice_for(i, p[0], p[2]))
    add_body(doc, '此外，建议教研室对本课程考核情况进行专题研讨，重点讨论考核方式的科学性、命题的合理性和过程考核的有效性，将考核分析结果纳入课程教学档案，作为下一轮教学调整的参考依据。')

    # 八、总结
    add_h1(doc, '八、总结')
    add_body(doc, f'总体来看，本次《{course_name}》课程考核结果基本反映了学生的实际学习情况。加权总分均值为{_f2(mean)}分，及格率为{_p1(pr)}%' + (f'，但不及格率为{_p1(fr)}%，偏高，需要引起教学单位的重视。' if has_fail else '，整体成绩处于正常水平。'))
    add_body(doc, '下一阶段，需持续关注学生的学习情况和考核表现，坚持"学生中心、成果导向、持续改进"理念，将考核分析结果应用于教学改进，形成"考核—分析—反馈—改进"的持续改进闭环管理，切实提升教学质量。')
    return charts


# ==================== 多班级报告（八章，reference §2） ====================
def _generate_multi(s, doc, course_name, semester, unit_name, teacher="", exam_form="", exam_info=""):
    classes = s['classes']; overall = s['overall']; cmp_ = s['class_comparison']
    names = sorted(classes.keys())
    n_cls = len(names)
    o_count = overall['count']; o_mean = overall['mean']; o_median = overall['median']; o_std = overall['std']
    o_min = overall['min']; o_max = overall['max']
    o_er = overall['excellent_rate']; o_pr = overall['pass_rate']; o_fr = overall['fail_rate']
    o_dist = overall['distribution']
    cfg = s.get('config', {}); up = cfg.get('usual_pct', 40); fpct = cfg.get('final_pct', 60); ep = cfg.get('experiment_pct', 0)
    norm = s.get('normalization', {})
    charts = []
    num = _Num()
    hi = cmp_.get('highest_mean_class'); lo = cmp_.get('lowest_mean_class'); md = cmp_.get('max_mean_diff') or 0

    # 开篇（reference §9.1 多班级模板）
    raw_total = overall.get('total_records', o_count)
    excluded_n = (overall.get('weighted_excluded') or {}).get('count', 0)
    add_body(doc, f'为准确掌握《{course_name}》课程的教学效果，全面了解学生的学习情况，现对{semester}该课程{n_cls}个教学班共{raw_total}条成绩记录（其中{o_count}人纳入加权统计）进行统计分析，具体情况如下。')

    # 一、课程及考核基本情况
    add_h1(doc, '一、课程及考核基本情况')
    def _cls_lbl(n):
        cs = classes[n]
        raw = cs.get('total_records', cs['count'])
        return f'{n}（{cs["count"]}人）' if raw == cs['count'] else f'{n}（纳入{cs["count"]}/原始{raw}）'
    cls_list = '、'.join(_cls_lbl(n) for n in names)
    comp = f'平时成绩×{up:g}%' + (f' + 实验成绩×{ep:g}%' if ep > 0 else '') + f' + 期末成绩×{fpct:g}%'
    # 未提供字段整行省略，禁止占位符
    info_rows = [['课程名称', course_name], ['学期', semester]]
    if teacher:
        info_rows.append(['授课教师', teacher])
    info_rows += [['教学班数', f'{n_cls}个'], ['班级列表', cls_list],
                  ['原始记录', f'{raw_total}条'], ['纳入加权统计', f'{o_count}人'],
                  ['考核方式', exam_form or '过程性评价与终结性评价相结合'], ['成绩构成', comp]]
    make_table(doc, ['项目', '内容'], info_rows, widths_key='basic', first_col_left=False)
    _ex_txt = (f'，其中{excluded_n}条因分项缺失或越界未纳入加权统计，实际纳入{o_count}人'
               if excluded_n else f'，纳入加权统计{o_count}人')
    add_body(doc, f'本课程共{n_cls}个教学班、原始成绩记录{raw_total}条{_ex_txt}。总成绩按"{comp}"加权计算。')
    add_body(doc, _scope_text(s))
    if exam_form:
        form_txt = f'本课程考核采用{exam_form}方式，考核方案兼顾过程性评价与终结性评价；'
    else:
        form_txt = '本课程考核采用过程性评价与终结性评价相结合的方式；'
    if s.get('attainment'):
        add_body(doc, form_txt + '已接入课程大纲，按大纲给出的考核环节权重计算课程目标达成度（环节级，见第四章）；命题覆盖面仍需结合试卷核对。')
    else:
        add_body(doc, form_txt + '其与课程目标的匹配度及命题覆盖面，需结合课程大纲进一步核对（本报告未接入大纲）。')

    # 二、考核情况分析（含各班一致性说明与难度/区分度量化分析）
    add_h1(doc, '二、考核情况分析')
    _exam_section(doc, comp, ep, exam_info, multi=True, n_cls=n_cls, qd=overall)

    # 三、成绩统计分析
    add_h1(doc, '三、成绩统计分析')
    add_h2(doc, '（一）总体统计')
    t1 = num.tab()
    add_table_caption(doc, f'{t1}  总体成绩分布统计表')
    make_table(doc, ['分数段', '人数', '占比(%)'], _dist_rows(o_dist, o_count), bold_rows=(5,), widths_key='dist')
    c1 = chart_distribution(o_dist)
    f1 = None
    if c1:
        charts.append(c1)
        f1 = num.fig()
        add_image(doc, c1, 13)
        add_fig_caption(doc, f'{f1}  总体成绩分布统计图')
    max_b = max(o_dist.items(), key=lambda x: x[1]['count']) if o_dist else ('—', {'count': 0, 'pct': 0})
    lead = f'从{t1}' + (f'及{f1}' if f1 else '') + '可以看出，'
    below60 = _below60_n(o_dist)
    t = f'{lead}总体成绩主要集中于"{max_b[0]}"分数段，共{max_b[1]["count"]}人，占{_p1(max_b[1]["pct"])}%。60分以下不及格人数为{below60}人，不及格率为{_p1(o_fr)}%，'
    t += '超过15%的预警阈值，需引起关注。' if o_fr > 15 else '未超过15%的预警阈值。'
    add_body(doc, t)

    t2 = num.tab()
    add_table_caption(doc, f'{t2}  总体核心指标汇总表')
    make_table(doc, ['指标', '数值'], [
        ['参与加权统计人数', f'{o_count}人' + (f'（原始{overall.get("total_records")}条）' if overall.get("total_records") and overall.get("total_records") != o_count else '')],
        ['未纳入加权统计', f'{(overall.get("weighted_excluded") or {}).get("count", 0)}人（分项缺失/越界）'],
        ['加权总分均值', f'{_f2(o_mean)}分'], ['中位数', f'{_f2(o_median)}分'],
        ['最高分', f'{o_max}分'], ['最低分', f'{o_min}分'], ['标准差', f'{_f2(o_std)}'],
        ['及格率(≥60分)', f'{_p1(o_pr)}%（{_pass_n(o_count, o_pr)}人）'],
        ['优秀率(≥90分)', f'{_p1(o_er)}%（{_pass_n(o_count, o_er)}人）'],
        ['不及格率(<60分)', f'{_p1(o_fr)}%（{_pass_n(o_count, o_fr)}人）'],
    ], widths_key='core')
    c2 = chart_pass_pie(o_count, o_pr, o_fr)
    f2 = None
    if c2:
        charts.append(c2)
        f2 = num.fig()
        add_image(doc, c2, 8)
        add_fig_caption(doc, f'{f2}  总体及格与不及格占比图')
    t2txt = f'从{t2}可以看出，总体加权均值为{_f2(o_mean)}分，标准差为{_f2(o_std)}，及格率为{_p1(o_pr)}%，优秀率为{_p1(o_er)}%。'
    if f2:
        t2txt += f'由{f2}可知，及格学生{_pass_n(o_count, o_pr)}人，不及格学生{_pass_n(o_count, o_fr)}人。'
    elif _pass_n(o_count, o_fr) == 0:
        # 全员及格时饼图跳过，文字说明
        t2txt += '本次考核全员及格，不及格人数为0人。'
    elif _pass_n(o_count, o_pr) == 0:
        t2txt += '本次考核全员不及格，需引起高度关注。'
    elif o_pr >= 95:
        # 单类别占比≥95%的极端比例，饼图跳过改文字说明
        t2txt += f'本次考核及格率为{_p1(o_pr)}%，仅{_pass_n(o_count, o_fr)}人不及格，及格与不及格占比高度集中，不再以饼图形式展示。'
    elif o_fr >= 95:
        t2txt += f'本次考核不及格率为{_p1(o_fr)}%，仅{_pass_n(o_count, o_pr)}人及格，占比高度集中，不再以饼图形式展示，需引起高度关注。'
    add_body(doc, t2txt)

    add_h2(doc, '（二）分班级对比分析')
    t3 = num.tab()
    add_table_caption(doc, f'{t3}  分班级核心指标对比表')
    rows3 = []
    for n in names:
        cs = classes[n]
        _r = cs.get('total_records', cs['count'])
        _cnt = f'{cs["count"]}' if _r == cs['count'] else f'{cs["count"]}/{_r}'
        rows3.append([n, _cnt, _f2(cs['mean']), cs['max'], cs['min'], f'{_p1(cs["pass_rate"])}%', f'{_p1(cs["excellent_rate"])}%'])
    _ro = overall.get('total_records', o_count)
    _ocnt = f'{o_count}' if _ro == o_count else f'{o_count}/{_ro}'
    rows3.append(['总体', _ocnt, _f2(o_mean), o_max, o_min, f'{_p1(o_pr)}%', f'{_p1(o_er)}%'])
    make_table(doc, ['班级', '纳入/原始', '均值', '最高分', '最低分', '及格率', '优秀率'], rows3, bold_rows=(len(rows3)-1,), widths_key='cls_cmp')
    c3 = chart_class_means(classes)
    f3 = None
    if c3:
        charts.append(c3)
        f3 = num.fig()
        add_image(doc, c3, 13)
        add_fig_caption(doc, f'{f3}  分班级加权总分均值对比图')
    t4 = num.tab()
    add_table_caption(doc, f'{t4}  分班级成绩分布对比表')
    bins4 = ['90-100','80-89','70-79','60-69','60以下']
    rows4 = []
    for n in names:
        d = classes[n]['distribution']
        r = [n]
        for b in bins4[:-1]:
            r.append(d.get(b, {'count': 0})['count'])
        r.append(_below60_n(d))
        rows4.append(r)
    make_table(doc, ['班级'] + bins4, rows4, widths_key='cls_dist')

    # 对比分析文字（reference §9.6 句式）
    if hi and lo:
        t3txt = f'从{t3}' + (f'及{f3}' if f3 else '') + f'可以看出，{hi}的加权总分均值为{_f2(classes[hi]["mean"])}分，{lo}的加权总分均值为{_f2(classes[lo]["mean"])}分，两者相差{_f2(md)}分。'
        t3txt += f'{hi}的及格率为{_p1(classes[hi]["pass_rate"])}%，{lo}的及格率为{_p1(classes[lo]["pass_rate"])}%。'
        if cmp_.get('significant_diff'):
            t3txt += f'班级间均值差超过5分，班级间差异显著，建议关注{lo}的教学进度与学生基础差异。'
        else:
            t3txt += '各班均值差异在5分以内，班级间教学水平基本均衡。'
    else:
        t3txt = f'从{t3}可以看出各班核心指标的具体情况，可结合分布对比进一步分析各班成绩结构差异。'
    add_body(doc, t3txt)
    c4 = chart_class_distribution(classes)
    if c4:
        charts.append(c4)
        f4 = num.fig()
        add_image(doc, c4, 13)
        add_fig_caption(doc, f'{f4}  分班级成绩分布对比图')
        add_body(doc, f'由{f4}可知，各班成绩分布形态总体相近，可结合{t4}进一步分析各班高分段与低分段人数结构差异。')

    add_h2(doc, '（三）成绩构成分析')
    t5 = num.tab()
    add_table_caption(doc, f'{t5}  各构成项总体均值对比表')
    ou = overall['parts']['usual']; of = overall['parts']['final']; oe = overall['parts'].get('experiment', {})
    rows5 = [['平时成绩', f'{up}%', ou['count'], _f2(ou['mean']), _f2(ou['std']), ou['max'], ou['min']]]
    if ep > 0 and oe.get('count', 0) > 0:
        rows5.append(['实验成绩', f'{ep}%', oe['count'], _f2(oe.get('mean')), _f2(oe.get('std')), oe.get('max'), oe.get('min')])
    rows5.append(['期末成绩', f'{fpct}%', of['count'], _f2(of['mean']), _f2(of['std']), of['max'], of['min']])
    rows5.append(['加权总分', '100%', o_count, _f2(o_mean), _f2(o_std), o_max, o_min])
    make_table(doc, ['构成项', '比例', '人数', '均值', '标准差', '最高分', '最低分'], rows5, bold_rows=(len(rows5)-1,), widths_key='comp')
    _pc = {'平时': ou.get('count'), '实验': oe.get('count') if ep > 0 else None, '期末': of.get('count')}
    _pc_txt = '、'.join(f'{k}{v}人' for k, v in _pc.items() if v is not None)
    if any(v is not None and v != o_count for v in _pc.values()):
        add_body(doc, f'注：表中各分项"人数"为该分项有有效成绩的人数（{_pc_txt}），加权总分人数为{o_count}人；'
                      f'分项人数与总分人数不一致，是因为分项缺失/越界的记录不纳入加权总分统计。')
    c5 = chart_component_compare(ou['mean'], of['mean'], o_mean, ou.get('std'), of.get('std'), o_std,
                                 e_mean=(oe.get('mean') if ep > 0 and oe.get('count', 0) > 0 else None),
                                 e_std=(oe.get('std') if ep > 0 else None))
    f5 = None
    if c5:
        charts.append(c5)
        f5 = num.fig()
        add_image(doc, c5, 13)
        add_fig_caption(doc, f'{f5}  构成项均值对比图')
    oum_raw = ou.get('mean'); ofm_raw = of.get('mean')
    oum = oum_raw or 0; ofm = ofm_raw or 0; odiff = round(abs(oum - ofm), 2)
    t5lead = f'从{t5}' + (f'及{f5}' if f5 else '') + '可以看出，'
    if oum_raw is None or ofm_raw is None:
        t5txt = f'{t5lead}部分构成项无有效成绩数据（整列缺失），构成项均值对比受限。'
    else:
        t5txt = f'{t5lead}平时成绩均值为{_f2(oum)}分，期末成绩均值为{_f2(ofm)}分，两者相差{_f2(odiff)}分。'
        if odiff > 15:
            t5txt += '差异超过15分的预警阈值，反映出过程考核与终结考核存在明显差距，可能与期末试卷难度偏高或学生期末复习投入不足有关。'
        elif odiff > 10:
            t5txt += '平时成绩整体高于期末成绩，反映出部分学生在期末复习阶段投入不足，或期末考试难度相对偏高。'
        else:
            t5txt += (f'该差值低于15分的预警阈值，未出现明显脱节；'
                      '是否连贯仍需结合两次考核的内容覆盖对照判断。')
    add_body(doc, t5txt)
    c6 = chart_class_components(classes)
    if len(names) <= 3:
        # 分班构成表独立于图表生成（B1：最小模式下图表跳过但表格文字仍须保留）
        t6 = num.tab()
        add_table_caption(doc, f'{t6}  分班级构成项对比表')
        rows6 = []
        for n in names:
            cs = classes[n]
            row6 = [n, _f2(cs['parts']['usual'].get('mean', '—')), _f2(cs['parts']['final'].get('mean', '—'))]
            if ep > 0: row6.insert(2, _f2(cs['parts'].get('experiment', {}).get('mean', '—')))
            rows6.append(row6)
        hdr6 = ['班级', '平时均值', '期末均值']
        if ep > 0: hdr6.insert(2, '实验均值')
        make_table(doc, hdr6, rows6, widths_key='cls_comp' if len(hdr6) == 4 else 'dist')
        if c6:
            charts.append(c6)
            f6 = num.fig()
            add_image(doc, c6, 13)
            add_fig_caption(doc, f'{f6}  分班级构成项均值对比图')
            add_body(doc, f'从{t6}和{f6}可以看出各班构成项均值的具体情况，可结合各班教学实际进一步分析构成差异的成因。')
        else:
            add_body(doc, f'从{t6}可以看出各班构成项均值的具体情况，可结合各班教学实际进一步分析构成差异的成因。')
    _sec = _optional_section_labels(s)
    _knowledge_section(doc, s.get('knowledge'), num, _sec.get('knowledge', '（四）'))
    _process_section(doc, s, num, _sec.get('process', '（五）'))
    _history_section(doc, s.get('history_comparison'), multi=True, label=_sec.get('history', '（六）'))

    # 四、成绩层次分布（含分班对比 + 可选课程目标/知识点达成度）
    at = s.get('attainment') or {}
    add_h1(doc, ('四、成绩层次分布与课程目标达成度' + ('（目标环节级 / 知识点题级）' if any(str(k.get('method') or '') == '成绩表知识点得分' for k in (at.get('knowledge_points') or [])) else '（环节级）')) if at else '四、成绩层次分布')
    add_h2(doc, '（一）成绩层次分布')
    t7 = num.tab()
    add_table_caption(doc, f'{t7}  总体成绩层次分布统计表' + ('' if at else '（达成度替代）'))
    make_table(doc, ['分数层次', '分数段', '人数', '占比', '层次描述'], _goal_rows(o_dist, o_count), widths_key='goal')
    good_n, good_pct = _good_above(o_dist, o_count)
    fail_n = _pass_n(o_count, o_fr)
    high_achv = good_pct >= 50
    eval_txt = f'从{t7}可以看出，总体达到良好及以上水平（80分以上）的学生共{good_n}人，占{_p1(good_pct)}%，'
    eval_txt += '表明成绩分布重心偏上。' if high_achv else '表明成绩分布重心偏中低段，仍有较大提升空间。'
    if fail_n > 0:
        # 分布偏上时用转折“但仍有”；分布偏中低时不及格学生为同向证据，改用“其中仍有”
        conj = '但仍有' if high_achv else '其中仍有'
        eval_txt += f'{conj}{fail_n}名学生未达到基本要求（不及格率{_p1(o_fr)}%），需在后续教学中重点关注。'
    else:
        eval_txt += '全体学生均达到课程基本要求。'
    add_body(doc, eval_txt)
    add_h2(doc, '（二）分班级成绩层次对比')
    cls_goods = []
    for n in names:
        gn, gp = _good_above(classes[n]['distribution'], classes[n]['count'])
        cls_goods.append((n, gp))
    cmp_txt = '分班级来看，' + '；'.join([f'{n}良好及以上率为{gp}%' for n, gp in cls_goods]) + '。'
    if len(cls_goods) >= 2:
        hi_g = max(cls_goods, key=lambda x: x[1]); lo_g = min(cls_goods, key=lambda x: x[1])
        if hi_g[0] != lo_g[0] and round(hi_g[1] - lo_g[1], 1) > 0:
            cmp_txt += (f'其中{hi_g[0]}良好及以上率最高（{round(hi_g[1], 1)}%），{lo_g[0]}最低（{round(lo_g[1], 1)}%），'
                        f'两者相差{round(hi_g[1] - lo_g[1], 1)}个百分点，该差异与均值差异趋势基本一致。')
        else:
            cmp_txt += '各班良好及以上率基本相当。'
    if not at:
        cmp_txt += '本节不计算课程目标达成度：表中层次由分数段映射而来，仅反映成绩分布；真实达成度需课程目标与考核点支撑矩阵。'
    add_body(doc, cmp_txt)
    _attainment_blocks(doc, at, num, '三', '四')

    _learners_chapter(doc, s.get('learners'), num)

    # 六、存在问题分析
    add_h1(doc, '六、存在问题分析')
    add_h2(doc, '（一）总体层面预警')
    warns = []
    if o_fr > 15: warns.append(f'总体不及格率为{_p1(o_fr)}%，超过15%的预警阈值')
    if odiff > 15: warns.append(f'平时与期末均值差为{_f2(odiff)}分，超过15分的预警阈值')
    if warns:
        add_body(doc, '本次考核检测到以下需要重点关注的情况：' + '；'.join(warns) + '。建议教学单位组织专题分析，查明原因并制定改进措施。')
    else:
        add_body(doc, f'总体层面未触发预警：不及格率{_p1(o_fr)}%（阈值15%）、平时期末均值差{_f2(odiff)}分（阈值15分）均在正常范围内。')
    add_h2(doc, '（二）班级间差异分析')
    if hi and lo and cmp_.get('significant_diff'):
        add_body(doc, f'{hi}与{lo}的加权总分均值差为{_f2(md)}分，超过5分的判定阈值，班级间差异显著，可能与各班教学进度、学生基础或课堂吸收情况不同有关，需重点关注{lo}的教学情况。')
    elif hi and lo:
        add_body(doc, f'各班加权总分均值差为{_f2(md)}分，在5分的判定阈值以内，班级间教学水平基本均衡，未发现显著差异。')
    else:
        add_body(doc, '本次分析未产生有效的班级间对比结果，暂不作班级间差异判定。')
    add_h2(doc, '（三）分班级层面预警')
    alerts = cmp_.get('fail_rate_alerts', [])
    cls_warn_txt = []
    for n in names:
        cs = classes[n]
        if cs['fail_rate'] > 15:
            cls_warn_txt.append(f'{n}不及格率为{_p1(cs["fail_rate"])}%，超过15%的预警阈值')
    for a in alerts:
        item = f'{a["class"]}不及格率（{_p1(a["fail_rate"])}%）高于总体（{_p1(a["overall_fail_rate"])}%）10个百分点以上，需单独关注'
        if item not in cls_warn_txt: cls_warn_txt.append(item)
    if cls_warn_txt:
        for wtxt in cls_warn_txt:
            add_body(doc, wtxt + '。建议任课教师针对该班学情开展专项分析，重点帮扶低分段学生。')
    else:
        add_body(doc, '各班不及格率均未超过15%的预警阈值，也未出现某班不及格率高于总体10个百分点以上的情况，分班级层面无需单独预警。')
    add_h2(doc, '（四）教学层面问题诊断')
    parts_info = []
    if oum_raw is not None:
        parts_info.append(('平时成绩', oum_raw))
    if ep > 0 and oe.get('count', 0) > 0 and oe.get('mean') is not None:
        parts_info.append(('实验成绩', oe.get('mean')))
    if ofm_raw is not None:
        parts_info.append(('期末成绩', ofm_raw))
    problems = _teaching_problems(o_count, o_std, o_min, o_max, o_dist, oum_raw, ofm_raw, parts_info,
                                  disc_d=(overall.get('discrimination') or {}).get('D'))
    add_body(doc, '基于总体成绩数据模式，从教学层面诊断出以下问题：')
    for i, p in enumerate(problems, 1):
        add_body(doc, f'问题{i}：{p[1]}')
    add_h2(doc, '（五）课程层面诊断要点')
    _diagnosis_block(doc, overall)
    add_h2(doc, '（六）数据质量说明')
    miss_all = {}
    for n in names:
        for k, v in classes[n].get('missing', {}).items():
            miss_all[k] = miss_all.get(k, 0) + v
    # 有效记录口径固定披露（以合并总体 overall 为准）
    total_rec = overall.get('total_records', o_count)
    dirty_n = overall.get('dirty_records_excluded', 0)
    q_open = f'本次分析基于{o_count}名学生的加权成绩（原始数据共{total_rec}条'
    q_open += f'，其中{dirty_n}条记录含越界成绩，越界值已隔离、不参与任何统计量' if dirty_n else ''
    q_open += '）。'
    qps = []
    if miss_all:
        qps.append('存在少量数据缺失（' + '、'.join([f'{k}缺失{v}条' for k, v in miss_all.items()]) + '），已按统计规则处理')
    nn = s.get('non_numeric') or {}
    if nn.get('count'):
        sm = nn.get('samples', [])[:5]
        desc = '、'.join([f'第{x.get("row")}条"{x.get("col")}"列值"{x.get("value")}"' for x in sm])
        qps.append(f'检测到{nn["count"]}条非数值成绩记录（{desc}），已按缺失处理，请核对原始数据')
    for a in overall.get('anomalies', []):
        if a.get('type') == '成绩超出0-100范围':
            sm = a.get('samples', [])[:5]
            desc = '、'.join([f'第{x.get("record")}条"{x.get("col")}"值{_num_txt(x.get("value"))}' for x in sm])
            # 越界值已剔除出统计计算（先隔离再计算）
            qps.append(f'检测到{a.get("value")}成绩记录超出0-100范围（{desc}），已剔除出统计计算、不参与任何统计量，请核对原始数据')
    qps.extend(_quality_extra_lines(overall))   # 学号查重/序号查重/总成绩一致性/姓名异常
    cci = s.get('class_column_issues') or {}
    if cci.get('count'):
        _det = '、'.join(f'{d.get("file")} 学号{d.get("student_id")}写"{d.get("class_value")}"（按文件应为{d.get("expected")}）'
                        for d in cci.get('details', [])[:3])
        qps.append(f'检测到{cci["count"]}条记录的班级列与文件所属班级不一致：{_det}；'
                   f'本报告按文件归属分班统计，请核实是否录错班级')
    cnv = s.get('class_name_variants') or {}
    if cnv:
        _det = '、'.join(' / '.join(v) + ' 视为同一班级' for v in list(cnv.values())[:3])
        qps.append(f'班级名称存在写法差异（{_det}），统计时已按去除空白后归一处理')
    nfw = norm.get('fullwidth_normalized', 0); npct = norm.get('percent_normalized', 0)
    if nfw or npct:
        pp = []
        if nfw: pp.append(f'{nfw}处全角数字')
        if npct: pp.append(f'{npct}处百分号格式')
        qps.append(f'数据预处理中自动修正了{"、".join(pp)}')
    if qps:
        # 数据质量说明分项成段（避免单段过长导致下游抽取/渲染截断）
        add_body(doc, q_open + '上述异常项已按"先隔离再计算"原则处理，全部统计量仅基于干净数据子集。')
        for q in qps:
            add_body(doc, q + '。')
        q_close = '建议核对原始数据后确认分析结论。'
    else:
        q_close = q_open + '经检测，各班考核成绩数据质量良好，未发现缺失或异常数据。'
    small_cls = [n for n in names if classes[n]['count'] < 30]
    if o_count < 30:
        q_close += f'需要说明的是，本次考核总人数为{o_count}人，属于小样本（少于30人），统计意义受限，相关指标仅供趋势参考。'
    elif small_cls:
        q_close += f'需要说明的是，{"、".join(small_cls)}参考人数少于30人，班级层面统计意义受限，相关指标仅供趋势参考。'
    add_body(doc, q_close)

    # 七、改进措施与教学建议（总体建议对应编号问题 + 分班级差异化建议）
    add_h1(doc, '七、改进措施与教学建议')
    add_h2(doc, '（一）总体建议')
    add_body(doc, '各教学单位应坚持"学生中心、成果导向、持续改进"理念，针对第六章诊断出的问题逐条改进：')
    for i, p in enumerate(problems, 1):
        add_body(doc, _advice_for(i, p[0], p[2]))
    add_body(doc, '此外，建议教研室对本课程考核情况进行专题研讨，统一各教学班的教学进度与考核标准，将考核分析结果纳入课程教学档案，确保班级间教学质量均衡。')
    add_h2(doc, '（二）分班级差异化建议')
    if hi and lo and cmp_.get('significant_diff'):
        add_body(doc, f'{hi}成绩整体较好，可进一步总结其教学经验；{lo}均值偏低（{_f2(classes[lo]["mean"])}分），建议关注该班的教学进度、课堂吸收情况与学生基础差异，必要时安排辅导答疑。')
    low_cls = [n for n in names if classes[n]['fail_rate'] > 15]
    if low_cls:
        add_body(doc, f'{"、".join(low_cls)}不及格率偏高，建议对其中的不及格学生建立帮扶机制，安排学业导师一对一辅导。')
    if not (hi and lo and cmp_.get('significant_diff')) and not low_cls:
        add_body(doc, '各班成绩水平基本均衡，无单独预警班级。建议各班任课教师结合本课程考核情况，在教研室活动中交流教学经验，共同优化教学设计与考核方案。')

    # 八、总结（多班级）
    add_h1(doc, '八、总结')
    sum1 = f'总体来看，本次《{course_name}》课程{n_cls}个教学班的考核结果基本反映了学生的实际学习情况。总体加权均值为{_f2(o_mean)}分，及格率为{_p1(o_pr)}%'
    if o_fr > 15:
        sum1 += f'，但不及格率为{_p1(o_fr)}%，偏高，需要引起教学单位的重视。'
    elif cmp_.get('significant_diff'):
        sum1 += f'，整体成绩处于正常水平，但班级间均值差达{_f2(md)}分，班级均衡性有待提升。'
    else:
        sum1 += '，整体成绩处于正常水平，各班教学水平基本均衡。'
    add_body(doc, sum1)
    add_body(doc, '下一阶段，需持续加强班级间的教学协同与经验交流，重点关注低分段学生的学习帮扶，坚持"学生中心、成果导向、持续改进"理念，将考核分析结果应用于教学改进，形成"考核—分析—反馈—改进"的持续改进闭环管理，切实提升教学质量。')
    return charts


# ==================== B1: 纯标准库最小 docx 后端（缺 python-docx 时兜底） ====================
# 设计：复用与完整版相同的章节拼装逻辑（_generate_single/_generate_multi），仅替换落盘层。
# _MiniDocument 提供 python-docx 的同名 API 子集（add_paragraph/add_table/cells/runs…），
# 配合 except ImportError 分支的 Pt/Cm/qn/OxmlElement 桩，使 make_table/add_para 等函数无感运行；
# 落盘时由 _write_minimal_docx 渲染为最小 OOXML 包（标题/章节/正文/表格文字齐全，无图表与高级排版）。

class _MiniElement:
    """轻量 OOXML 元素桩：仅记录 tag/attrib/children，落盘时渲染。"""
    def __init__(self, tag=''):
        self.tag = tag
        self.attrib = {}
        self.children = []
    def set(self, k, v):
        self.attrib[k] = v
    def append(self, child):
        self.children.append(child)
    def find(self, q):
        return None
    def _get_or_add(self, tag):
        for c in self.children:
            if c.tag == tag:
                return c
        el = _MiniElement(tag)
        self.children.append(el)
        return el
    def get_or_add_pPr(self): return self._get_or_add('w:pPr')
    def get_or_add_rPr(self): return self._get_or_add('w:rPr')
    def get_or_add_trPr(self): return self._get_or_add('w:trPr')
    def get_or_add_tcPr(self): return self._get_or_add('w:tcPr')


class _MiniParagraphFormat:
    def __init__(self):
        self.space_before = 0; self.space_after = 0; self.line_spacing = 1.5
        self.keep_with_next = False; self.keep_together = False


class _MiniFont:
    def __init__(self):
        self.name = None; self.size = None; self.bold = False


class _MiniRun:
    def __init__(self, text=''):
        self.text = text
        self.font = _MiniFont()
        self._element = _MiniElement('w:r')
    def add_picture(self, path, width=None):
        pass  # 最小 docx 不含图片（图表已在最小模式下跳过）


class _MiniParagraph:
    def __init__(self):
        self.runs = []
        self.alignment = None
        self.paragraph_format = _MiniParagraphFormat()
        self._element = _MiniElement('w:p')
    def add_run(self, text=''):
        r = _MiniRun(text)
        self.runs.append(r)
        return r
    def clear(self):
        self.runs = []
    @property
    def text(self):
        return ''.join(r.text or '' for r in self.runs)


class _MiniCell:
    def __init__(self):
        self.paragraphs = [_MiniParagraph()]
        self.width = None
        self.vertical_alignment = None
        self._element = _MiniElement('w:tc')
    @property
    def text(self):
        return '\n'.join(p.text for p in self.paragraphs)
    @text.setter
    def text(self, v):
        p = _MiniParagraph()
        p.add_run('' if v is None else str(v))
        self.paragraphs = [p]


class _MiniRow:
    def __init__(self, ncols):
        self.cells = [_MiniCell() for _ in range(ncols)]
        self._tr = _MiniElement('w:tr')


class _MiniTable:
    def __init__(self, nrows, ncols):
        self.rows = [_MiniRow(ncols) for _ in range(nrows)]
        self.autofit = True
        self._tbl = _MiniElement('w:tbl')
        self._tbl.tblPr = _MiniElement('w:tblPr')


class _MiniSection:
    def __init__(self):
        self.page_width = None; self.page_height = None
        self.top_margin = None; self.bottom_margin = None
        self.left_margin = None; self.right_margin = None


class _MiniDocument:
    def __init__(self):
        self.body = []  # [('p', para) | ('t', table)]，按创建顺序
        self.sections = [_MiniSection()]
    def add_paragraph(self):
        p = _MiniParagraph()
        self.body.append(('p', p))
        return p
    def add_table(self, rows=0, cols=0):
        t = _MiniTable(rows, cols)
        self.body.append(('t', t))
        return t


# OOXML 子元素顺序（容错排序，提升 Word/WPS 兼容性）
_TRPR_ORDER = {'w:cantSplit': 0, 'w:trHeight': 1, 'w:tblHeader': 2}
_TBLPR_ORDER = {'w:jc': 0, 'w:tblBorders': 1, 'w:tblLayout': 2}


def _mini_el_xml(el):
    """通用渲染：将 _MiniElement 记录的 tag/attrib/children 输出为 OOXML 字符串。"""
    attribs = ''.join(f' {k}="{_xml_escape(str(v), {chr(34): "&quot;"})}"' for k, v in el.attrib.items())
    inner = ''.join(_mini_el_xml(c) for c in el.children)
    if not inner and not attribs:
        return f'<{el.tag}/>'
    return f'<{el.tag}{attribs}>{inner}</{el.tag}>'


def _render_mini_pPr(p):
    pf = p.paragraph_format
    parts = []
    if getattr(pf, 'keep_with_next', False):
        parts.append('<w:keepNext/>')
    if getattr(pf, 'keep_together', False):
        parts.append('<w:keepLines/>')
    before = getattr(pf, 'space_before', 0) or 0
    after = getattr(pf, 'space_after', 0) or 0
    ls = getattr(pf, 'line_spacing', None)
    line = int(240 * ls) if isinstance(ls, (int, float)) else 240
    parts.append(f'<w:spacing w:before="{int(before * 20)}" w:after="{int(after * 20)}" w:line="{line}" w:lineRule="auto"/>')
    for ch in p._element.children:
        if ch.tag == 'w:pPr':
            for sub in ch.children:
                if sub.tag == 'w:ind':
                    attrs = ''.join(f' {k}="{v}"' for k, v in sub.attrib.items())
                    parts.append(f'<w:ind{attrs}/>')
    if p.alignment:
        parts.append(f'<w:jc w:val="{p.alignment}"/>')
    return f'<w:pPr>{"".join(parts)}</w:pPr>'


def _render_mini_p(p):
    runs = []
    for r in p.runs:
        rpr = []
        f = r.font
        if f.name:
            rpr.append(f'<w:rFonts w:ascii="{f.name}" w:eastAsia="{f.name}" w:hAnsi="{f.name}"/>')
        if f.bold:
            rpr.append('<w:b/>')
        if f.size:
            sz = int(float(f.size) * 2)
            rpr.append(f'<w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/>')
        rpr_xml = f'<w:rPr>{"".join(rpr)}</w:rPr>' if rpr else ''
        txt = _xml_escape(r.text or '', {'"': '&quot;'})
        runs.append(f'<w:r>{rpr_xml}<w:t xml:space="preserve">{txt}</w:t></w:r>')
    return f'<w:p>{_render_mini_pPr(p)}{"".join(runs)}</w:p>'


def _render_mini_table(t):
    tblPr = getattr(t._tbl, 'tblPr', None)
    if tblPr is not None and tblPr.children:
        kids = sorted(tblPr.children, key=lambda c: _TBLPR_ORDER.get(c.tag, 99))
        pr_xml = '<w:tblPr><w:tblW w:w="0" w:type="auto"/>' + ''.join(_mini_el_xml(c) for c in kids) + '</w:tblPr>'
    else:
        pr_xml = '<w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr>'
    ncols = len(t.rows[0].cells) if t.rows else 0
    grid = ''
    if ncols:
        cols = []
        for i in range(ncols):
            w = t.rows[0].cells[i].width
            tw = int(float(w) * 567) if isinstance(w, (int, float)) and w else int(9072 / ncols)
            cols.append(f'<w:gridCol w:w="{tw}"/>')
        grid = f'<w:tblGrid>{"".join(cols)}</w:tblGrid>'
    rows_xml = []
    for row in t.rows:
        trpr_kids = []
        for ch in row._tr.children:
            if ch.tag == 'w:trPr':
                trpr_kids = sorted(ch.children, key=lambda c: _TRPR_ORDER.get(c.tag, 99))
        tr_xml = f'<w:trPr>{"".join(_mini_el_xml(c) for c in trpr_kids)}</w:trPr>' if trpr_kids else ''
        cells = []
        for c in row.cells:
            tc = []
            if isinstance(c.width, (int, float)) and c.width:
                tc.append(f'<w:tcW w:w="{int(float(c.width) * 567)}" w:type="dxa"/>')
            for ch in c._element.children:
                if ch.tag == 'w:tcPr':
                    tc.extend(_mini_el_xml(sc) for sc in ch.children)
            if c.vertical_alignment:
                tc.append(f'<w:vAlign w:val="{c.vertical_alignment}"/>')
            tcPr = f'<w:tcPr>{"".join(tc)}</w:tcPr>' if tc else ''
            ps = ''.join(_render_mini_p(p) for p in c.paragraphs) or '<w:p/>'
            cells.append(f'<w:tc>{tcPr}{ps}</w:tc>')
        rows_xml.append(f'<w:tr>{tr_xml}{"".join(cells)}</w:tr>')
    return f'<w:tbl>{pr_xml}{grid}{"".join(rows_xml)}</w:tbl>'


def _write_minimal_docx(doc, path):
    """将 _MiniDocument 落盘为最小可用 .docx（zipfile + 手写 OOXML，纯标准库）。"""
    body = []
    for kind, obj in doc.body:
        body.append(_render_mini_p(obj) if kind == 'p' else _render_mini_table(obj))
    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1800" w:bottom="1440" w:left="1800" w:header="851" w:footer="992"/></w:sectPr>')
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{"".join(body)}{sect}</w:body></w:document>')
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                     '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', content_types)
        z.writestr('_rels/.rels', rels)
        z.writestr('word/document.xml', document)
    return path


def _generate_minimal_docx(stats_output, output_path, course_name, semester, unit_name="", teacher="", exam_form="", exam_info=""):
    """B1 兜底入口：章节拼装逻辑与完整版共用，仅落盘层替换为纯标准库 OOXML。"""
    _MINIMAL['on'] = True
    doc = _MiniDocument()
    add_title(doc, f'{semester}《{course_name}》期末考试成绩统计分析报告')
    if stats_output.get('mode') == 'multi_class':
        _generate_multi(stats_output, doc, course_name, semester, unit_name, teacher, exam_form, exam_info)
    else:
        _generate_single(stats_output, doc, course_name, semester, unit_name, teacher, exam_form, exam_info)
    _provenance_section(doc, stats_output)
    date_iso = stats_output.get('timestamp', time.strftime('%Y-%m-%d'))[:10]
    add_signature(doc, unit_name, date_iso)
    _write_minimal_docx(doc, output_path)
    return output_path


# ==================== 主入口 ====================
def generate_report(stats_output, output_path, course_name, semester, header_text="", unit_name="", teacher="", exam_form="", exam_info=""):
    if not HAS_DOCX:
        # B1: 纯标准库兜底，生成最小可用 docx（标题/章节/正文/表格文字齐全，无图表与高级排版）
        print("提示：缺少 python-docx 库，已降级为纯标准库生成最小可用 docx（无图表与高级排版）。如需完整排版请安装: pip install python-docx", file=sys.stderr)
        return _generate_minimal_docx(stats_output, output_path, course_name, semester, unit_name, teacher, exam_form, exam_info)
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21); section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54); section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(3.17); section.right_margin = Cm(3.17)
    style = doc.styles['Normal']
    style.font.name = '宋体'; style.font.size = Pt(12)
    style._element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')
    style.paragraph_format.line_spacing = 1.5

    # 页眉：仅用户提供时生成；页脚：始终生成
    setup_header(doc, header_text)
    setup_footer(doc)

    # 标题
    add_title(doc, f'{semester}《{course_name}》期末考试成绩统计分析报告')

    is_multi = stats_output.get('mode') == 'multi_class'
    if is_multi:
        charts = _generate_multi(stats_output, doc, course_name, semester, unit_name, teacher, exam_form, exam_info)
        date_iso = stats_output.get('timestamp', time.strftime('%Y-%m-%d'))[:10]
    else:
        charts = _generate_single(stats_output, doc, course_name, semester, unit_name, teacher, exam_form, exam_info)
        date_iso = stats_output.get('timestamp', time.strftime('%Y-%m-%d'))[:10]

    # 数据来源附录 + 落款
    _provenance_section(doc, stats_output)
    add_signature(doc, unit_name, date_iso)

    doc.save(output_path)
    for c in charts:
        if c and os.path.exists(c):
            os.unlink(c)
    return output_path


def main():
    import argparse
    p = argparse.ArgumentParser(description='生成课程成绩分析报告 Word 文档（单/多班级，七章结构）')
    p.add_argument('stats_json', help='stats.py 输出的 JSON 文件路径')
    p.add_argument('--output', '-o', required=True, help='输出 .docx 路径')
    p.add_argument('--course', default='', help='课程名称（可选；留空时自动使用 report.json 的 course_name 字段，即数据文件标题行识别结果）')
    p.add_argument('--semester', required=True, help='学期')
    p.add_argument('--header', default='', help='页眉文字（学院名+教学简报；留空则无页眉）')
    p.add_argument('--unit', default='', help='落款单位名称（留空则写"开课单位"）')
    p.add_argument('--teacher', default='', help='授课教师（可选；留空则基本情况表省略该行，不显示占位符）')
    p.add_argument('--exam-form', default='', help='考核形式（可选，如"闭卷笔试"；留空则按"过程性评价与终结性评价相结合"表述，禁止编造具体考试形式）')
    p.add_argument('--exam-info', default='', help='试卷结构信息（可选，题型/分值描述；留空则考核情况分析注明"基于成绩数据推断"）')
    p.add_argument('--yes', '-y', action='store_true', help='输出文件已存在时跳过覆盖确认（供自动化流程使用）')
    args = p.parse_args()

    # 输入路径解析——指定路径不存在时，优先查 .grade-tmp/ 约定位置，再回退当前目录同名文件
    stats_path = args.stats_json
    if not os.path.exists(stats_path):
        for _cand in (os.path.join('.grade-tmp', os.path.basename(stats_path)), os.path.basename(stats_path)):
            if os.path.exists(_cand):
                print(f'# 提示：{stats_path} 不存在，已自动使用 {_cand}', file=sys.stderr)
                stats_path = _cand
                break
    if not os.path.exists(stats_path):
        print(f'错误：找不到统计 JSON 文件: {args.stats_json}（已尝试 .grade-tmp/ 与当前目录）')
        sys.exit(2)

    # utf-8-sig 自动剥离 BOM + 编码/损坏异常捕获（E29）
    try:
        with open(stats_path, 'r', encoding='utf-8-sig') as f:
            s = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print(f'错误：无法解析 {stats_path}（编码异常或文件损坏）')
        print('建议：用文本编辑器另存为 UTF-8（无BOM）格式后重试；含 BOM 文件已自动兼容。')
        sys.exit(2)

    # 课程名解析：优先用户显式指定；未指定时回退 report.json 的 course_name（标题行优先、文件名兜底）
    course_name = (args.course or '').strip()
    if not course_name:
        course_name = str(s.get('course_name') or '').strip()
        if course_name:
            print(f'# 提示：未指定 --course，已自动采用数据文件标题行识别的课程名：《{course_name}》', file=sys.stderr)
    if not course_name:
        print('错误：未提供课程名称（--course），且 report.json 中未识别到 course_name。')
        print('建议：显式传 --course 指定课程名，或在成绩数据文件首行添加标题行（如"数据结构期末成绩（计科2101班）"）。')
        sys.exit(2)

    # 输出路径安全校验：拒绝系统目录/盘符根/裸设备名/目录路径/上级非目录
    try:
        path_guard.ensure(args.output, "docx 报告")
    except path_guard.OutputPathError as e:
        print(f'错误：{e}')
        sys.exit(2)

    # 输出覆盖确认——已存在同名文件时提示；--yes 跳过；非交互环境无 --yes 则中止防误覆盖
    if os.path.exists(args.output):
        print(f'提示：{args.output} 已存在，继续将覆盖原文件。')
        if args.yes:
            print('已指定 --yes，直接覆盖。')
        elif sys.stdin.isatty():
            _ans = input('确认覆盖？[y/N] ').strip().lower()
            if _ans not in ('y', 'yes'):
                print('已取消，未覆盖原文件。')
                sys.exit(1)
        else:
            print('非交互环境已中止以免误覆盖；确认覆盖请加 --yes 重新运行。')
            sys.exit(1)

    out = generate_report(s, args.output, course_name, args.semester, args.header, args.unit, args.teacher, args.exam_form, args.exam_info)
    print(f'报告已生成: {out}')


if __name__ == '__main__':
    main()
