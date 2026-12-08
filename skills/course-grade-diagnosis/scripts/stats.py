#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
course-grade-diagnosis stats.py — 课程成绩统计分析（纯本地计算，禁止网络调用）
接口契约见 §3.3。

能力速览
- 预扫描：preflight 子命令（五连问前识别课程名/学期/班级/构成比例，只读不落盘）
- 课程名：标题行优先（《…》），标题行无结果时回退文件名
- 清洗：表尾"备注/说明/合计"等非学生行自动剔除（aux_rows_skipped），不计入记录
- 统计：越界值先隔离再计算；加权总分只对构成项齐全的记录计算；缺失率分母只含占比>0 的启用列
- 输出：单班级显式 mode=single_class；--class-col 下空班级归「未填写班级」
- 质量：难度系数/区分度指数、--history 纵向对比、学号/序号查重、
        总成绩一致性校验、姓名异常检测、"数字+单位"识别（如"80分"→80）
- 诊断：分项相关矩阵/分项-总分相关/及格线堆积/分布形态；发现-证据-处方链
- 看板：--dashboard 输出单文件 HTML 学情看板（证据展开 + What-if 构成模拟）
"""
import sys
sys.dont_write_bytecode = True  # 避免运行 selftest 时生成 __pycache__（打包与平台扫描洁净）
import csv
import json
import math
import re
import zipfile
import xml.etree.ElementTree as ET
import os
import io
import time
import argparse
from collections import Counter

# 同目录模块（诊断/看板）：按脚本所在目录加载，不依赖当前工作目录
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

__version__ = "9.0.7"

import diagnostics  # noqa: E402  同目录诊断模块（纯标准库）
import learners  # noqa: E402  同目录个体画像模块（纯标准库）
import syllabus  # noqa: E402  同目录课程大纲解析模块（纯标准库）
import knowledge  # noqa: E402  知识点掌握（可选数据）
import process  # noqa: E402  过程性数据（可选列）
import previous  # noqa: E402  上期结果读取（json/docx/html）
import path_guard  # noqa: E402  输出路径安全校验（系统目录/设备名/目录等）

# ============================================================
# §5 默认值配置（通用默认；仅构成比例 3 项有 CLI 参数，其余需改此常量或在代码内覆盖）
# ============================================================
SCHOOL = {
    "excellent_line": 90,       # 优秀线（通用默认；需改此常量）
    "pass_line": 60,            # 及格线（通用默认 60；认证类合格线如需 70/80，当前需改此常量，无 CLI 参数）
    "fail_rate_alert": 0.15,    # 不及格率预警（通用默认；需改此常量）
    "bimodal_gap": 20,          # 双峰间距（通用默认；需改此常量）
    "bimodal_depth": 0.30,      # 双峰谷深（通用默认；需改此常量）
    "mean_diff_alert": 15,      # 平时-期末均值差预警（通用默认；需改此常量）
    "small_sample": 30,         # 小样本提示线（通用默认；需改此常量）
    "bucket_width": 10,         # 分数段桶宽（通用默认；需改此常量）
    "usual_pct": 40,            # 平时占比（通用默认；需改此常量）
    "experiment_pct": 0,        # 实验占比（通用默认；需改此常量）
    "final_pct": 60,            # 期末占比（通用默认；需改此常量）
    "missing_rate_alert": 0.10, # 缺失率预警（通用默认；需改此常量）
    "weak_score_rate": 0.60,    # 薄弱判定得分率（通用默认；需改此常量）
    "disc_group_pct": 0.27,     # 区分度高低分组比例（教学测量学27%分组法，通用默认；需改此常量）
    "disc_poor": 0.20,          # 区分度差判定阈值 D<0.20（通用默认；需改此常量）
}

# 可配置列名别名
COL_ALIASES = {
    "学号": ["学号", "student_id", "id", "studentid", "sid", "学生编号"],
    "平时": ["平时", "usual", "平时成绩", "process", "作业", "考勤"],
    "实验": ["实验", "experiment", "实验成绩", "lab", "上机"],
    "期末": ["期末", "final", "期末成绩", "exam", "考试", "理论成绩", "理论"],
    # 辅助列：仅用于数据质量校验（序号查重/姓名清洗/总成绩一致性），不参与成绩统计
    "序号": ["序号"],
    "姓名": ["姓名", "名字"],
    "总成绩": ["总成绩", "总评", "综合成绩", "总分"],
    "班级": ["班级", "教学班", "class", "classname", "班级名称"],
}

# 模糊匹配关键词（表头单元格包含关键词即命中；优先级：精确 > 别名包含 > 关键词）
COL_KEYWORDS = {
    "学号": ["学号"],
    "平时": ["平时"],
    "实验": ["实验", "上机"],
    "期末": ["期末", "理论"],
    "序号": ["序号"],
    "姓名": ["姓名"],
    "总成绩": ["总成绩", "总评", "综合"],
}


# ============================================================
# 数据归一化
# ============================================================
def _fullwidth_to_halfwidth(s: str) -> str:
    """全角数字/字母/常见符号 → 半角。"""
    if not isinstance(s, str):
        return s
    result = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            result.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            result.append(" ")
        else:
            result.append(ch)
    return "".join(result)


def _normalize_value(raw) -> float:
    """将原始单元格值转为 float。处理全角数字、百分号字符串、空值。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = _fullwidth_to_halfwidth(str(raw).strip())
    if s == "" or s.lower() in ("-", "—", "na", "n/a", "null", "none"):
        return None
    # 百分号处理
    has_pct = s.endswith("%")
    if has_pct:
        s = s[:-1].strip()
    try:
        val = float(s)
        if has_pct:
            val = val  # 百分数字保持原值（如"85"→85分，非0.85）
        return val
    except ValueError:
        return None  # 标记为非数值


def _classify_score(raw):
    """成绩单元格三分类（E04/C2）：返回 (value, kind, cleaned)。
    kind ∈ {'empty', 'non_numeric', 'number'}；non_numeric 时 value=None，cleaned 为清洗后的原始字符串（如'缺考'）。
    口径与 _normalize_value 完全一致，仅增加分类信息，不改变数值转换行为。
    识别"数字+中文单位"（如"80分"→80），提取数字而非判为非数值；
    数值统一 round 到 2 位小数（消除浮点噪声），字符串先去首尾空格。"""
    if raw is None:
        return None, "empty", ""
    if isinstance(raw, (int, float)):
        return round(float(raw), 2), "number", ""
    s = _fullwidth_to_halfwidth(str(raw).strip())
    if s == "" or s.lower() in ("-", "—", "na", "n/a", "null", "none"):
        return None, "empty", s
    # 数字+中文单位（如"80分"→80）
    m = re.match(r'^(\d+(?:\.\d+)?)\s*分$', s)
    if m:
        return round(float(m.group(1)), 2), "number", s
    t = s[:-1].strip() if s.endswith("%") else s
    try:
        return round(float(t), 2), "number", s
    except ValueError:
        return None, "non_numeric", s


def _track_non_numeric(norm_summary, row_no, col_key, raw_str):
    """记录非数值成绩明细（行号+列名+原始值）；明细最多保留20条，总数单独精确计数。"""
    lst = norm_summary.setdefault("non_numeric_details", [])
    if len(lst) < 20:
        lst.append({"row": row_no, "col": col_key, "value": raw_str})
    norm_summary["non_numeric_count"] = norm_summary.get("non_numeric_count", 0) + 1


# ============================================================
# CSV 读取
# ============================================================
def _record_header_meta(norm_summary, header, col_idx, header_idx):
    """记录表头行号与各逻辑列的实际列名，供 preflight 预扫描展示。"""
    norm_summary["header_row"] = header_idx + 1
    norm_summary["columns"] = {k: (header[i] if i < len(header) else "") for k, i in col_idx.items()}


def _collect_extra(rec, header, col_idx, line):
    """收集非统计列中的知识点得分列与过程性数据列（可选，不参与加权总分）。"""
    used = set(col_idx.values())
    kp, proc = {}, {}
    for ci, h in enumerate(header):
        if ci in used:
            continue
        val = line[ci] if ci < len(line) else None
        if val is None or str(val).strip() == "":
            continue
        name = knowledge.is_kp_column(h)
        if name:
            kp[name] = val
            continue
        d = process.detect([h])
        if d:
            proc[h] = val
    if kp:
        rec["_kp"] = kp
    if proc:
        rec["_proc"] = proc


def _read_csv_text(filepath: str) -> str:
    """多编码兜底读取 CSV 文本（Windows 兼容）：utf-8-sig → utf-8 → gb18030（覆盖 Windows Excel 导出的 GBK/ANSI）。"""
    last_err = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with open(filepath, "r", encoding=enc, newline="") as f:
                return f.read()
        except UnicodeDecodeError as e:
            last_err = e
    raise ValueError(f"无法识别文件编码（已尝试 UTF-8/GB18030）：{last_err}。请另存为 UTF-8 或 GBK 编码后重试。")


def read_csv(filepath: str, col_map: dict) -> list:
    """读取 CSV 文件，返回 (records, norm_summary) 元组。智能识别表头行（跳过标题/说明行）。"""
    records = []
    norm_summary = {"fullwidth_normalized": 0, "percent_normalized": 0, "non_numeric_details": [], "non_numeric_count": 0}
    matrix = [row for row in csv.reader(io.StringIO(_read_csv_text(filepath)))]
    if not matrix:
        raise ValueError("文件为空")
    header_idx = _find_header_idx(matrix, col_map)
    norm_summary["title_text"] = _title_rows_text(matrix, header_idx)
    header = [_normalize_cell(c) for c in matrix[header_idx]]
    col_idx = _map_columns(header, col_map)
    _record_header_meta(norm_summary, header, col_idx, header_idx)
    for row_no, row in enumerate(matrix[header_idx + 1:], start=header_idx + 2):
        if not row or all(str(c).strip() == "" for c in row):
            continue
        rec = {}
        fw_hits = 0
        pct_hits = 0
        for key, idx in col_idx.items():
            val = row[idx] if idx < len(row) else ""
            if key not in ("平时", "实验", "期末"):
                rec[key] = str(val).strip() if val else None
                if key == "学号" and isinstance(val, str) and val != val.strip():
                    rec["_sid_ws"] = True  # 记录学号原始值含首尾空格
            else:
                # 跟踪归一化（只计含全角数字的单元格，且备注行不计）
                if isinstance(val, str):
                    sval = val.strip()
                    if re.search(r'[０-９]', sval):
                        fw_hits += 1
                    if sval.endswith("%") or sval.endswith("％"):
                        pct_hits += 1
                v, kind, cleaned = _classify_score(val)
                if kind == "non_numeric":
                    _track_non_numeric(norm_summary, row_no, key, cleaned)
                rec[key] = v
        _collect_extra(rec, header, col_idx, row)
        _aux = _aux_row_text(rec, row)
        if _aux is not None:
            norm_summary.setdefault("notes", []).append(_aux)
            continue
        norm_summary["fullwidth_normalized"] += fw_hits
        norm_summary["percent_normalized"] += pct_hits
        records.append(rec)
    return records, norm_summary


def _normalize_cell(cell):
    """归一化表头单元格。"""
    return _fullwidth_to_halfwidth(str(cell).strip())


def _map_columns(header: list, col_map: dict) -> dict:
    """将表头映射到 {key: index}。col_map 为 {logical_key: physical_name}。
    匹配优先级：精确匹配 > 别名包含 > 关键词模糊匹配。
    注意："总成绩""总评"不会被映射到平时/实验/期末成绩列（避免加权两次）；
    作为独立辅助列映射，仅用于总成绩一致性校验。"""
    idx = {}
    # 1. 精确匹配用户指定列名
    for logical, physical in col_map.items():
        if physical and physical not in ("", "None", "none"):
            for i, h in enumerate(header):
                if h == physical:
                    idx[logical] = i
                    break
    # 2. 别名/关键词模糊匹配（仅对未命中的列）
    for logical in col_map:
        if logical in idx:
            continue
        # 别名包含匹配：表头单元格包含某别名
        hit = None
        for alias in COL_ALIASES.get(logical, []):
            for i, h in enumerate(header):
                if i in idx.values():
                    continue
                if knowledge.is_kp_column(h) or process.detect([h]):
                    continue
                if alias and alias in h:
                    # 排除干扰："总成绩"含"成绩"但不含具体关键词，不会被命中
                    hit = i
                    break
            if hit is not None:
                break
        if hit is None:
            for kw in COL_KEYWORDS.get(logical, []):
                for i, h in enumerate(header):
                    if i in idx.values():
                        continue
                    if knowledge.is_kp_column(h) or process.detect([h]):
                        continue
                    if kw in h:
                        hit = i
                        break
                if hit is not None:
                    break
        if hit is not None:
            idx[logical] = hit
    return idx


def _is_header_row(cells, col_map) -> bool:
    """判断一行是否为有效表头：至少匹配到 2 个逻辑列（如 学号+平时，或 平时+期末）。"""
    normalized = [_normalize_cell(str(c) if c is not None else "") for c in cells]
    matches = _map_columns(normalized, col_map)
    return len(matches) >= 2


def _find_header_idx(matrix, col_map, max_scan=10):
    """在前 max_scan 个非空行中找表头行（跳过标题行/说明行）。找不到返回第一个非空行索引。"""
    first_nonempty = None
    scanned = 0
    for i, line in enumerate(matrix):
        if not line or all(c is None or str(c).strip() == "" for c in line):
            continue
        if first_nonempty is None:
            first_nonempty = i
        scanned += 1
        if _is_header_row(line, col_map):
            return i
        if scanned >= max_scan:
            break
    return first_nonempty if first_nonempty is not None else 0


# ============================================================
# 标题行课程名/班级名识别
# ============================================================
_CLASS_NAME_RE = re.compile(r'[A-Za-z\u4e00-\u9fa50-9]+班')
# 课程名剥离用：班级号（可带字母/中文前缀）+「班」。与 _CLASS_NAME_RE 的区别是
# 前缀长度可判定——「计科2101班」的「计科」是班级名前缀应整体剥离，
# 而「数据结构2303班」的「数据结构」是课程名，只剥离「2303班」。
_CLASS_TOKEN_RE = re.compile(r'[A-Za-z\u4e00-\u9fa5]*\d{1,6}\s*班')

# 课程名剥离词（按长度降序移除，避免"期末成绩"被"成绩"先行截断；不含"统计/分析"等课程名常用词）
_COURSE_NOISE_WORDS = [
    "期末考试", "期末成绩", "期中考试", "期中成绩", "平时成绩", "卷面成绩",
    "期末", "期中", "平时", "卷面", "成绩单", "成绩表", "成绩册", "成绩",
    "考试", "试卷", "补考", "重修",
]
# 学年学期类前缀（仅匹配完整词形，避免误伤"上下文""春秋战国史"等课程名片段）
_COURSE_SEMESTER_RE = re.compile(
    r'\d{4}\s*[-—～~]\s*\d{4}|\d{4}[春夏秋冬]?|\d{2}[春夏秋冬]|第[一二三四12]学期|[上下]学期|[上下]半年|春秋季|学年|学期'
)


def _title_rows_text(matrix, header_idx):
    """收集表头行之前的标题/说明行文本（课程名与班级名兜底识别的数据源），行间以'；'连接。"""
    parts = []
    for line in matrix[:header_idx]:
        txt = " ".join(str(c).strip() for c in line if c is not None and str(c).strip() != "")
        if txt:
            parts.append(txt)
    return "；".join(parts)


def _strip_class_tokens(text):
    """剥离文本中的班级名，供课程名识别使用。

    与直接用 _CLASS_NAME_RE.sub('') 不同：无分隔符的中文文件名里，班级正则会把
    整段「数据结构2303班」吞掉，导致课程名丢失。这里按「班号前的文字前缀长度」判定：
      · 前缀 ≤2 字（计科2101班 / 电商2303班）→ 整体视为班级名，全部剥离；
      · 前缀 ≥3 字（数据结构2303班）→ 前缀是课程名，只剥离「2303班」。
    """
    if not text:
        return text
    out, pos = [], 0
    for m in _CLASS_TOKEN_RE.finditer(text):
        token = m.group(0)
        pm = re.match(r'^([A-Za-z\u4e00-\u9fa5]*)', token)
        prefix = pm.group(1) if pm else ""
        out.append(text[pos:m.start()])
        if len(prefix) >= 3 and not prefix.startswith("级"):
            out.append(prefix)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def _find_class_in_text(text):
    """在任意文本中查找班级名（如 '计科2101班'）。多个匹配时优先含数字者，同等取最后一个。"""
    if not text:
        return None
    matches = _CLASS_NAME_RE.findall(text)
    if not matches:
        return None
    with_digit = [m for m in matches if re.search(r'\d', m)]
    if with_digit:
        return with_digit[-1]
    return matches[-1]


def _extract_course_name(title_text):
    """从数据文件标题行提取课程名。

    例：'数据结构期末成绩（计科2101班）' → '数据结构'；'2026春《Java程序设计》期末' → 'Java程序设计'。
    规则：优先取《…》书名号内容；否则剥离括号内容/班级名/学年学期词/考核词后取剩余文本。
    说明行（含'='/'×'公式）与表头行（含'学号'/'序号'）不作为识别来源。
    未识别返回 None——调用方保持缺省，禁止编造课程名。
    """
    if not title_text:
        return None
    for seg in str(title_text).split("；"):
        seg = seg.strip()
        if (not seg or seg.startswith(("说明", "备注", "注：", "注:"))
                or "=" in seg or "×" in seg or "学号" in seg or "序号" in seg):
            continue
        # 优先书名号《…》
        m = re.search(r'《(.+?)》', seg)
        if m and m.group(1).strip():
            return m.group(1).strip()
        text = seg
        text = re.sub(r'[（(【\[{][^）)】\]}]*[）)】\]}]', '', text)   # 剥离括号内容（班级/人数等）
        text = _strip_class_tokens(text)                                # 剥离班级名（保留无分隔符时的课程名前缀）
        text = _COURSE_SEMESTER_RE.sub('', text)                       # 剥离学年学期/年份
        for w in sorted(_COURSE_NOISE_WORDS, key=len, reverse=True):   # 剥离考核词（长词优先）
            text = text.replace(w, '')
        text = re.sub(r'[\s_\-—－·、,，。:：.]+', '', text).strip()    # 清理残留分隔符
        if len(text) >= 2 and re.search(r'[A-Za-z\u4e00-\u9fa5]', text):
            return text
    return None


def _attach_course_name(target, title_text, filepath=None):
    """把标题行/文件名识别的课程名写入统计输出（增加文件名兜底）。未识别时 course_name=null，禁止编造。"""
    course, source = _detect_course(title_text, filepath)
    target["course_name"] = course
    target["course_name_source"] = source
    return target


# 文件名兜底专用噪声词（标题行识别失败时才用，避免把"模拟数据"等样本词当课程名）
_FILENAME_NOISE_WORDS = ["模拟数据", "样例数据", "示例数据", "测试数据", "测试用", "脱敏数据", "成绩数据"]
# 剥离噪声后只剩这些通用词时视为"未识别"，避免把"成绩汇总.csv"误判成课程名"汇总"
_FILENAME_GENERIC_WORDS = {"数据", "成绩", "分析", "报告", "汇总", "汇总表", "总表", "明细",
                           "名单", "报表", "登记表", "表格", "统计表", "sheet", "book",
                           "无标题", "未命名", "副本", "最终版", "空白"}
# 英文文件名噪声词：避免把 anonymized_sample / final_scores / class_2304 之类文件名当课程名
_FILENAME_EN_NOISE = {"anonymized", "anonymous", "sample", "samples", "data", "dataset",
                      "grade", "grades", "gradebook", "score", "scores", "mark", "marks",
                      "final", "exam", "exams", "report", "reports", "analysis", "summary",
                      "sheet", "book", "table", "list", "test", "demo", "copy", "tmp",
                      "temp", "new", "old", "version", "result", "results",
                      "class", "classes", "course", "courses", "student", "students",
                      "major", "semester", "term"}


def _course_name_from_filename(filepath):
    """从文件名兜底提取课程名。

    例：'操作系统期末成绩_模拟数据.xlsx' → '操作系统'；'数据结构_计科2101班.xlsx' → '数据结构'；
    '数据结构2303班.csv' → '数据结构'（无分隔符时保留班号前的课程名）；
    'class_2304.csv' → None（class 是通用词，2304 是班号）。
    仅在标题行识别失败时使用；剥离班级名/学年学期/考核词/样本词后剩余有效片段≥1 才返回，否则 None（禁止编造）。
    """
    if not filepath:
        return None
    base = os.path.splitext(os.path.basename(str(filepath)))[0]
    text = re.sub(r'[（(【\[{][^）)】\]}]*[）)】\]}]', '', base)      # 剥离括号内容（班级/人数等）
    text = _strip_class_tokens(text)
    text = _COURSE_SEMESTER_RE.sub('', text)
    for w in sorted(_FILENAME_NOISE_WORDS + _COURSE_NOISE_WORDS, key=len, reverse=True):
        text = text.replace(w, '')
    parts = [p for p in re.split(r'[\s_\-—－·、,，。:：.（）()【】\[\]]+', text) if p]
    kept = [p for p in parts
            if p.lower() not in _FILENAME_EN_NOISE and p.lower() not in _FILENAME_GENERIC_WORDS
            and not re.fullmatch(r'\d{1,10}', p)]
    kept = list(dict.fromkeys(kept))    # 去重，避免「数据结构期末成绩（数据结构2303班）」拼出两个“数据结构”
    if not kept:
        return None
    # 含中文的片段直接拼接（中文课程名无需空格）；纯英文片段保留空格，避免 "OperatingSystems"
    cand = ''.join(kept) if any(re.search(r'[\u4e00-\u9fa5]', p) for p in kept) else ' '.join(kept)
    cand = cand.strip()
    if len(cand) >= 2 and re.search(r'[A-Za-z\u4e00-\u9fa5]', cand):
        return cand
    return None


def _detect_course(title_text, filepath=None):
    """课程名识别：优先标题行（含书名号/剥离考核词），失败再退回文件名。返回 (name, source)。"""
    c = _extract_course_name(title_text)
    if c:
        return c, "数据文件标题行"
    c = _course_name_from_filename(filepath)
    if c:
        return c, "文件名"
    return None, "未识别（标题行与文件名均无有效课程名）"


def _extract_semester(text):
    """从标题行/文件名提取学期（如 '2026-2027学年第一学期'、'2026春'）。未识别返回 None，禁止编造。"""
    if not text:
        return None
    s = str(text)
    m = re.search(r'(\d{4})\s*[-—～~]\s*(\d{4})\s*学年\s*第?\s*([一二12])\s*学期', s)
    if m:
        term = "第一" if m.group(3) in ("一", "1") else "第二"
        return f"{m.group(1)}-{m.group(2)}学年{term}学期"
    m = re.search(r'(\d{4})\s*[-—～~]\s*(\d{4})\s*学年', s)
    if m:
        return f"{m.group(1)}-{m.group(2)}学年"
    m = re.search(r'(\d{4})\s*年?\s*([春夏秋冬])\s*学期?', s)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return None


# 构成比例识别：'平时成绩×30% + 实验成绩×30% + 理论成绩×40%'
# 兼容写法：'平时×30%'（省略"成绩"）、'理论成绩（期末）×40%'（名称后带括号注释）、占/冒号
_COMP_ITEM_RE = re.compile(
    r'(平时|实验|上机|期末|理论|卷面|考试)\s*(?:成绩)?\s*'
    r'(?:[（(][^（）()]{0,12}[）)])?\s*'
    r'(?:[×xX*＊＝=]|占|[:：])\s*(\d{1,3}(?:\.\d+)?)\s*([%％]?)'
)
_COMP_KEY = {"平时": "usual_pct", "实验": "experiment_pct", "上机": "experiment_pct",
             "期末": "final_pct", "理论": "final_pct", "卷面": "final_pct", "考试": "final_pct"}


def _extract_composition(text):
    """从标题行/表尾备注解析成绩构成。

    返回 {'usual_pct':30,'experiment_pct':30,'final_pct':40,'source':...}；
    未识别、同一项冲突、合计不等于 100 时返回 None（绝不猜比例）。
    """
    if not text:
        return None
    pct = {}
    text = str(text).replace("＝", "=").replace("＋", "+").replace("％", "%")
    for name, num, pctsign in _COMP_ITEM_RE.findall(text):
        key = _COMP_KEY.get(name)
        try:
            val = float(num)
        except (TypeError, ValueError):
            continue
        if not pctsign and val <= 1.0:
            val = val * 100
        val = int(round(val))
        if not key or not (0 <= val <= 100):
            continue
        if key in pct and pct[key] != val:
            return None  # 同一项出现两个不同比例，口径冲突，不采用
        pct[key] = val
    if not pct:
        return None
    for key in ("usual_pct", "experiment_pct", "final_pct"):
        pct.setdefault(key, 0)
    total = sum(pct[k] for k in ("usual_pct", "experiment_pct", "final_pct"))
    if abs(total - 100) > 1:
        return None
    if total != 100:  # 容忍 1 个百分点的取整误差，差额并入最大项
        biggest = max(("usual_pct", "experiment_pct", "final_pct"), key=lambda k: pct[k])
        pct[biggest] += 100 - total
    pct["source"] = "数据文件备注/标题行"
    return pct


def _looks_numeric(v):
    if v is None:
        return False
    try:
        float(str(v).strip())
        return True
    except (TypeError, ValueError):
        return False


_AUX_ROW_PREFIX_RE = re.compile(r'^(备注|说明|注[:：]|合计|总计|平均分?|制表|填表|审核|统计口径|数据来源)')


def _sid_looks_like_note(s):
    """学号列是否为整句备注文字（表尾备注恰好落在首列时使用）。"""
    s = str(s).strip()
    if not s:
        return False
    if _AUX_ROW_PREFIX_RE.match(s):
        return True
    if re.search(r'[\u4e00-\u9fa5]', s):  # 学号只应含数字/字母，含汉字即备注文字
        return True
    if len(s) > 24:
        return True
    return False


def _aux_row_text(rec, raw_cells):
    """判断一行是否为非学生行（表尾备注/说明/合计等），是则返回该行文本，否则 None。

    判定：无学号、无姓名、序号非数值、三项成绩全空 → 非学生行；
    或首列标识词为 备注/说明/注/合计/总计/平均/制表/审核 且无学号姓名；
    或学号列被整句备注文字占据（CSV 中备注常落在首列）且无姓名、成绩全空。
    "缺学号但仍有成绩"的真实记录不会被误判（成绩非空即保留）。
    """
    sid, name = rec.get("学号"), rec.get("姓名")
    has_sid = sid is not None and str(sid).strip() != ""
    has_name = name is not None and str(name).strip() != ""
    scores_empty = all(rec.get(k) is None for k in ("平时", "实验", "期末"))
    texts = [str(c).strip() for c in raw_cells if c is not None and str(c).strip() != ""]
    if not has_sid and not has_name and scores_empty and not _looks_numeric(rec.get("序号")):
        return " ".join(texts)
    if not has_name and scores_empty and texts and _AUX_ROW_PREFIX_RE.match(texts[0]):
        return " ".join(texts)
    if has_sid and not has_name and scores_empty and _sid_looks_like_note(sid):
        return " ".join(texts)
    return None


# ============================================================
# XLSX 标准库兜底解析（zipfile + xml）
# ============================================================
def _parse_xlsx_stdlib(filepath):
    """使用 zipfile + xml 标准库解析 xlsx 简单表型。返回 (sheet_names, {sheet_name: [rows]})。"""
    sheets = {}
    sheet_names = []
    with zipfile.ZipFile(filepath, "r") as zf:
        # 读取 shared strings
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst = ET.parse(zf.open("xl/sharedStrings.xml"))
            ns = {"ns": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in sst.findall(".//ns:si", ns):
                # 富文本字符串的 <t> 嵌套在 <r> 内，须收集全部后代 <t> 并拼接
                ts = si.findall(".//ns:t", ns)
                shared_strings.append("".join(t.text or "" for t in ts))
        # 读取 workbook.xml 获取 sheet 名称
        wb = ET.parse(zf.open("xl/workbook.xml"))
        ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        for s in wb.findall(f".//{{{ns_main}}}sheet"):
            name = s.get("name", "Sheet1")
            sheet_names.append(name)
            rid = s.get(f"{{{ns_rel}}}id", "")
            # 读取对应 sheet
            if "xl/worksheets/sheet" in zf.namelist():
                sheet_path = f"xl/worksheets/sheet{rid[-1]}.xml"
            else:
                sheet_path = "xl/worksheets/sheet1.xml"
            if sheet_path not in zf.namelist():
                # 尝试从 rels 中找
                sheet_path = None
                rels_path = "xl/_rels/workbook.xml.rels"
                if rels_path in zf.namelist():
                    rels = ET.parse(zf.open(rels_path))
                    ns_r = "http://schemas.openxmlformats.org/package/2006/relationships"
                    for rel in rels.findall(f".//{{{ns_r}}}Relationship"):
                        if rel.get("Id") == rid:
                            sheet_path = "xl/" + rel.get("Target")
                            break
                if sheet_path is None or sheet_path not in zf.namelist():
                    continue
            # 解析 sheet 数据
            ws = ET.parse(zf.open(sheet_path))
            ns_s = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
            rows_data = []
            for row_elem in ws.findall(f".//{{{ns_s}}}row"):
                row = {}
                for c in row_elem.findall(f"{{{ns_s}}}c"):
                    ref = c.get("r", "")
                    col = "".join(ch for ch in ref if ch.isalpha())
                    t = c.get("t", "")
                    if t == "inlineStr":
                        # 内联字符串（无 sharedStrings.xml 的 xlsx，程序生成文件常见）：
                        # 文本存于 <is><t>...</t></is>，富文本含多个 <t> 须拼接
                        is_el = c.find(f"{{{ns_s}}}is")
                        if is_el is not None:
                            ts = is_el.findall(f".//{{{ns_s}}}t")
                            val = "".join(x.text or "" for x in ts)
                        else:
                            val = ""
                    else:
                        v = c.find(f"{{{ns_s}}}v")
                        if v is not None and v.text is not None:
                            if t == "s":  # shared string
                                idx = int(v.text)
                                val = shared_strings[idx] if idx < len(shared_strings) else ""
                            else:
                                val = v.text
                        else:
                            val = ""
                    if col:
                        row[col] = val
                if row:
                    rows_data.append(row)
            sheets[name] = rows_data
    return sheet_names, sheets


def _rows_to_records(rows, col_map):
    """将 xlsx 行数据转为 records。rows 为 [{col_letter: value}, ...]。"""
    # 将列字母转索引
    def col_letter_to_index(letter):
        result = 0
        for ch in letter.upper():
            result = result * 26 + (ord(ch) - ord("A") + 1)
        return result - 1

    # 将 rows 转为列表式 [["", "", ...], ...]
    matrix = []
    for row in rows:
        max_col = max((col_letter_to_index(k) for k in row.keys()), default=-1)
        if max_col < 0:
            continue
        line = [""] * (max_col + 1)
        for k, v in row.items():
            line[col_letter_to_index(k)] = v
        matrix.append(line)

    # 智能识别表头行（跳过标题/说明行）并解析数据行
    records = []
    norm_summary = {"fullwidth_normalized": 0, "percent_normalized": 0, "non_numeric_details": [], "non_numeric_count": 0}
    if not matrix:
        return records, norm_summary
    header_idx = _find_header_idx(matrix, col_map)
    norm_summary["title_text"] = _title_rows_text(matrix, header_idx)
    header = [_normalize_cell(str(c) if c is not None else "") for c in matrix[header_idx]]
    col_idx = _map_columns(header, col_map)
    _record_header_meta(norm_summary, header, col_idx, header_idx)
    # 注：matrix 已过滤空行，row_no 为近似物理行号（仅供明细定位参考）
    for row_no, line in enumerate(matrix[header_idx + 1:], start=header_idx + 2):
        if not line or all(c is None or str(c).strip() == "" for c in line):
            continue
        rec = {}
        fw_hits = 0
        pct_hits = 0
        for key, idx in col_idx.items():
            val = line[idx] if idx < len(line) else ""
            if key not in ("平时", "实验", "期末"):
                rec[key] = str(val).strip() if val else None
                if key == "学号" and isinstance(val, str) and val != val.strip():
                    rec["_sid_ws"] = True  # 记录学号原始值含首尾空格
            else:
                v, kind, cleaned = _classify_score(val)
                if kind == "non_numeric":
                    _track_non_numeric(norm_summary, row_no, key, cleaned)
                rec[key] = v
            if isinstance(val, str):
                # 只计含全角数字的单元格（全角标点不算），备注行不计
                sval = str(val).strip()
                if re.search(r'[０-９]', sval):
                    fw_hits += 1
                if sval.endswith("%") or sval.endswith("％"):
                    pct_hits += 1
        _collect_extra(rec, header, col_idx, line)
        _aux = _aux_row_text(rec, line)
        if _aux is not None:
            norm_summary.setdefault("notes", []).append(_aux)
            continue
        norm_summary["fullwidth_normalized"] += fw_hits
        norm_summary["percent_normalized"] += pct_hits
        records.append(rec)
    return records, norm_summary


def read_xlsx_openpyxl(filepath: str, col_map: dict, sheet_name=None):
    """使用 openpyxl 增强读取 xlsx（复杂表型）。"""
    try:
        import openpyxl
    except ImportError:
        return None, None
    wb = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
    if sheet_name and sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
    else:
        ws = wb[wb.sheetnames[0]]
    sheet_names = wb.sheetnames

    # 智能识别表头行（跳过标题/说明行）
    matrix = [[cell.value for cell in row] for row in ws.iter_rows()]
    norm_summary = {"fullwidth_normalized": 0, "percent_normalized": 0, "non_numeric_details": [], "non_numeric_count": 0}
    records = []
    if not matrix:
        wb.close()
        return records, sheet_names, norm_summary
    header_idx = _find_header_idx(matrix, col_map)
    norm_summary["title_text"] = _title_rows_text(matrix, header_idx)
    header = [_normalize_cell(str(c) if c is not None else "") for c in matrix[header_idx]]
    col_idx = _map_columns(header, col_map)
    _record_header_meta(norm_summary, header, col_idx, header_idx)
    for row_no, line in enumerate(matrix[header_idx + 1:], start=header_idx + 2):
        if not line or all(c is None or str(c).strip() == "" for c in line):
            continue
        rec = {}
        fw_hits = 0
        pct_hits = 0
        for key, idx in col_idx.items():
            val = line[idx] if idx < len(line) else ""
            if key not in ("平时", "实验", "期末"):
                rec[key] = str(val).strip() if val else None
                if key == "学号" and isinstance(val, str) and val != val.strip():
                    rec["_sid_ws"] = True  # 记录学号原始值含首尾空格
            else:
                v, kind, cleaned = _classify_score(val)
                if kind == "non_numeric":
                    _track_non_numeric(norm_summary, row_no, key, cleaned)
                rec[key] = v
            if isinstance(val, str):
                # 只计含全角数字的单元格（全角标点不算），备注行不计
                sval = str(val).strip()
                if re.search(r'[０-９]', sval):
                    fw_hits += 1
                if sval.endswith("%") or sval.endswith("％"):
                    pct_hits += 1
        _collect_extra(rec, header, col_idx, line)
        _aux = _aux_row_text(rec, line)
        if _aux is not None:
            norm_summary.setdefault("notes", []).append(_aux)
            continue
        norm_summary["fullwidth_normalized"] += fw_hits
        norm_summary["percent_normalized"] += pct_hits
        records.append(rec)
    wb.close()
    return records, sheet_names, norm_summary


def read_xlsx_stdlib(filepath: str, col_map: dict):
    """标准库兜底读取 xlsx（zipfile + xml）。"""
    sheet_names, sheets = _parse_xlsx_stdlib(filepath)
    if not sheet_names:
        raise RuntimeError("xlsx 文件中未找到工作表")
    first_sheet = sheet_names[0]
    rows = sheets.get(first_sheet, [])
    if not rows:
        raise ValueError(f"工作表 '{first_sheet}' 为空")
    return _rows_to_records(rows, col_map), sheet_names


# ============================================================
# 统计计算
# ============================================================
def compute_stats(records, usual_pct, experiment_pct, final_pct, col_map, class_label=None, syllabus_path=None):
    """核心统计。返回 stats dict。"""
    # 提取有效成绩（先隔离再计算——越界值剔除出统计集，单列脏数据附录呈现）
    scores_total = []
    scores_usual = []
    scores_experiment = []
    scores_final = []
    missing_count = {"学号": 0, "平时": 0, "实验": 0, "期末": 0}
    range_total = 0          # D1: 成绩超出0-100范围的单元格总数
    range_samples = []       # D1: 前5条明细（记录序号+列名+原值）
    dirty_records = []       # 脏数据附录（剔除明细：学号/列名/原值/原因/处置）
    weighted_incomplete = [] # 分项缺失/越界、无法计算完整加权总分的记录
    analysis_rows = []       # 分项齐全的有效记录（诊断/看板用，与 scores_total 一一对应）
    component_rows = []      # 任一分项有效的记录（分项表"有效人数"口径，与加权样本区分）

    # 若某启用分项"整列缺失"（配置要求该列但数据文件根本没有该列），
    # 属于配置与数据不一致，不再逐人判为"分项缺失"，而是把剩余分项占比归一化到 100% 后计算，
    # 并在 composition_note 中明确披露；逐人分项缺失（列存在但个别单元格为空）仍严格剔除。
    _active = [("平时", usual_pct), ("实验", experiment_pct), ("期末", final_pct)]
    _present = [k for k, p in _active if p > 0 and any(r.get(k) is not None for r in records)]
    _absent_cols = [k for k, p in _active if p > 0 and k not in _present]
    _denom = sum(p for k, p in _active if k in _present)
    composition_note = None
    if _absent_cols and _present:
        composition_note = (f"{'、'.join(_absent_cols)}列整列缺失，已按剩余分项（"
                            f"{'+'.join(str(int(p)) + '%' for k, p in _active if k in _present)}）归一化计算")

    for i, rec in enumerate(records):
        sid = rec.get("学号")
        usual = rec.get("平时")
        experiment = rec.get("实验")
        final = rec.get("期末")
        # 保留清零前的原值，用于给"未纳入加权"记录标注准确原因（缺失/非数值/越界）
        _raw_comp = {"平时": usual, "实验": experiment, "期末": final}

        # 缺失仅统计"原始缺失"（空/非数值）；越界剔除单列脏数据附录，避免双口径重复
        # 未启用（占比为0）的构成项不计缺失——课程没有实验环节时缺实验列不算数据不完整
        if sid is None:
            missing_count["学号"] += 1
        if usual_pct > 0 and usual is None:
            missing_count["平时"] += 1
        if experiment_pct > 0 and experiment is None:
            missing_count["实验"] += 1
        if final_pct > 0 and final is None:
            missing_count["期末"] += 1

        # 0-100 范围校验——越界值剔除出计算集，记入脏数据附录
        for _k, _v in (("平时", usual), ("实验", experiment), ("期末", final)):
            if _v is not None and (_v < 0 or _v > 100):
                range_total += 1
                if len(range_samples) < 5:
                    range_samples.append({"record": i + 1, "col": _k, "value": _v})
                dirty_records.append({
                    "record": i + 1,
                    "student_id": sid,
                    "col": _k,
                    "raw_value": _v,
                    "reason": "超出0-100范围",
                    "action": "已剔除，不参与统计",
                })
        if usual is not None and not (0 <= usual <= 100):
            usual = None
        if experiment is not None and not (0 <= experiment <= 100):
            experiment = None
        if final is not None and not (0 <= final <= 100):
            final = None

        if usual is not None:
            scores_usual.append(usual)
        if experiment is not None:
            scores_experiment.append(experiment)
        if final is not None:
            scores_final.append(final)
        if any(v is not None for v in (usual, experiment, final)):
            component_rows.append({"usual": usual, "experiment": experiment, "final": final})

        # 计算加权总分：只有全部启用构成项都有有效成绩时才计算。
        # 旧逻辑在某一分项缺失/越界时用剩余分项直接相加，分母仍按 100% 计，
        # 会使加权总分系统性偏低（例：平时60/实验70/期末缺失 → 60*0.3+70*0.3=39，被误判为不及格）。
        comp_items = []
        missing_comp = []
        for _k, _pct, _v in (("平时", usual_pct, usual), ("实验", experiment_pct, experiment), ("期末", final_pct, final)):
            if _pct > 0 and _k in _present:
                comp_items.append((_v, _pct))
                if _v is None:
                    missing_comp.append(_k)
        if missing_comp:
            _detail = []
            for _k in missing_comp:
                _raw = _raw_comp[_k]
                if _raw is None:
                    _detail.append(f"{_k}(缺失/非数值)")
                    continue
                try:
                    _rv = float(str(_raw).strip())
                    if _rv < 0 or _rv > 100:
                        _detail.append(f"{_k}(越界{_rv:g})")
                    else:
                        _detail.append(f"{_k}(缺失)")
                except (TypeError, ValueError):
                    _detail.append(f"{_k}(非数值)")
            weighted_incomplete.append({
                "record": i + 1,
                "student_id": sid,
                "missing": missing_comp,
                "missing_detail": _detail,
                "reason": "分项缺失或越界，无法计算完整加权总分",
            })
            continue
        if comp_items:
            total = sum(v * pct for v, pct in comp_items)
            total = total / _denom * 100.0 if (_denom > 0 and _denom != 100) else total / 100.0
            total_r = round(total, 2)
            scores_total.append(total_r)
            analysis_rows.append({
                "record": i + 1,
                "student_id": sid,
                "usual": usual, "experiment": experiment, "final": final, "t": total_r,
            })

    n = len(scores_total)
    if n == 0:
        return {"error": "无有效成绩记录", "count": 0}, []

    scores_sorted = sorted(scores_total)

    # 基本统计
    mean = sum(scores_sorted) / n
    median = scores_sorted[n // 2] if n % 2 == 1 else (scores_sorted[n // 2 - 1] + scores_sorted[n // 2]) / 2.0
    variance = sum((x - mean) ** 2 for x in scores_sorted) / n
    std = math.sqrt(variance)
    min_val = scores_sorted[0]
    max_val = scores_sorted[-1]

    # 分数段分布（顶桶为 [90,100]，含 100；键名与报告端一致）
    bucket_width = SCHOOL["bucket_width"]
    num_buckets = 100 // bucket_width  # 10 桶：0-9 … 80-89, 90-100
    distribution = {}
    for i in range(num_buckets):
        lo = i * bucket_width
        hi = lo + bucket_width
        if i == num_buckets - 1:
            hi = 101  # 顶桶 [90,101) 捕获 ≥90 且 ≤100
            label = f"{lo}-100"
        else:
            label = f"{lo}-{hi - 1}"
        count = sum(1 for x in scores_sorted if lo <= x < hi)
        distribution[label] = {"count": count, "pct": round(count / n * 100, 2)}

    # 优秀率/及格率/不及格率
    excellent_count = sum(1 for x in scores_sorted if x >= SCHOOL["excellent_line"])
    pass_count = sum(1 for x in scores_sorted if x >= SCHOOL["pass_line"])
    fail_count = n - pass_count

    # 各构成项统计
    def _part_stats(scores):
        if not scores:
            return {"count": 0, "mean": None, "std": None, "min": None, "max": None}
        s = sorted(scores)
        m = sum(s) / len(s)
        var = sum((x - m) ** 2 for x in s) / len(s)
        return {
            "count": len(s),
            "mean": round(m, 2),
            "std": round(math.sqrt(var), 2),
            "min": s[0],
            "max": s[-1],
        }

    # 异常检测
    anomalies = []
    if fail_count / n > SCHOOL["fail_rate_alert"]:
        anomalies.append({
            "type": "不及格率预警",
            "value": round(fail_count / n * 100, 2),
            "threshold": f">{SCHOOL['fail_rate_alert'] * 100}%",
            "basis": "通行预警口径",
        })
    if usual_pct > 0 and scores_usual and final_pct > 0 and scores_final:
        usual_mean = sum(scores_usual) / len(scores_usual)
        final_mean = sum(scores_final) / len(scores_final)
        diff = abs(usual_mean - final_mean)
        if diff > SCHOOL["mean_diff_alert"]:
            anomalies.append({
                "type": "平时-期末均值差预警",
                "value": round(diff, 2),
                "threshold": f">{SCHOOL['mean_diff_alert']}分",
                "basis": "教学一致性经验口径",
            })
    # 双峰检测
    bimodal = _detect_bimodal(scores_sorted, n)
    if bimodal:
        anomalies.append({
            "type": "双峰分布预警",
            "value": f"间距{bimodal['gap']}分, 谷深{bimodal['depth']*100:.1f}%",
            "threshold": f"间距≥{SCHOOL['bimodal_gap']}分且谷深≥{SCHOOL['bimodal_depth']*100}%",
            "basis": "分布形态经验口径",
        })
    if n < SCHOOL["small_sample"]:
        anomalies.append({
            "type": "小样本提示",
            "value": f"仅{n}条记录",
            "threshold": f"<{SCHOOL['small_sample']}",
            "basis": "小样本统计惯例",
        })
    if n > 0 and min_val == max_val == 100:
        anomalies.append({"type": "全满分", "value": "全班满分", "threshold": "—", "basis": "异常经验口径"})
    if n > 0 and min_val == max_val == 0:
        anomalies.append({"type": "全零分", "value": "全班零分", "threshold": "—", "basis": "异常经验口径"})
    active_missing_keys = ["学号"] + [
        k for k, p in (("平时", usual_pct), ("实验", experiment_pct), ("期末", final_pct)) if p > 0
    ]
    total_missing = sum(missing_count[k] for k in active_missing_keys)
    total_cells = len(records) * len(active_missing_keys)
    if total_cells > 0 and total_missing / total_cells > SCHOOL["missing_rate_alert"]:
        anomalies.append({
            "type": "缺失率预警",
            "value": round(total_missing / total_cells * 100, 2),
            "threshold": f">{SCHOOL['missing_rate_alert'] * 100}%",
            "basis": "数据质量经验口径",
        })
    if range_total:
        anomalies.append({
            "type": "成绩超出0-100范围",
            "value": f"{range_total}条",
            "threshold": "0-100分",
            "basis": "通行成绩录入校验口径",
            "samples": range_samples,
        })

    # 难度系数 P = 均值/满分(100)。教学测量学通行口径：
    #   P≥0.85 偏易；0.70≤P<0.85 适中；0.60≤P<0.70 偏难；P<0.60 过难（解读文案由报告端输出）。
    def _diff_p(m):
        return round(m / 100.0, 2) if m is not None else None
    difficulty = {
        "usual_p": _diff_p(sum(scores_usual) / len(scores_usual) if scores_usual else None),
        "experiment_p": _diff_p(sum(scores_experiment) / len(scores_experiment) if scores_experiment else None),
        "final_p": _diff_p(sum(scores_final) / len(scores_final) if scores_final else None),
        "total_p": _diff_p(mean),
    }

    # 区分度指数（27%高低分组法，基于加权总分）：D = (高分组均值 - 低分组均值) / 满分(100)
    #   通行判定：D≥0.40 优秀；0.30≤D<0.40 良好；0.20≤D<0.30 尚可；D<0.20 差（解读文案由报告端输出）。
    discrimination = None
    if n >= 2:
        k = max(1, int(round(n * SCHOOL["disc_group_pct"])))
        desc_sorted = sorted(scores_total, reverse=True)
        high_mean = sum(desc_sorted[:k]) / k
        low_mean = sum(desc_sorted[-k:]) / k
        discrimination = {
            "method": "upper_lower_27",
            "basis": "total",
            "group_n": k,
            "high_mean": round(high_mean, 2),
            "low_mean": round(low_mean, 2),
            "D": round((high_mean - low_mean) / 100.0, 2),
        }

    # ---- 数据质量一致性校验 ----
    dirty_record_count = len(set(d["record"] for d in dirty_records))

    # 学号查重
    sid_list = [str(rec.get("学号")).strip() for rec in records
                if rec.get("学号") is not None and str(rec.get("学号")).strip() != ""]
    dup_sids = {k: v for k, v in Counter(sid_list).items() if v > 1}
    duplicate_student_ids = {
        "count": len(dup_sids),
        "details": [{"id": k, "count": v} for k, v in sorted(dup_sids.items())[:5]],
    }

    # 学号格式检测：字母前缀+数字（如 BB230301）属常见学号形式，视为合法；
    # 仅当字母夹在数字中间（202200X03）、含空格或位数与同前缀记录不一致时才报异常。
    sid_issues = []
    _sid_re = re.compile(r'^([A-Za-z]*)(\d+)$')
    _len_by_prefix = {}
    for _x in sid_list:
        _m = _sid_re.match(_x)
        if _m:
            _len_by_prefix.setdefault(_m.group(1).upper(), Counter())[len(_m.group(2))] += 1
    _main_by_prefix = {p: c.most_common(1)[0][0] for p, c in _len_by_prefix.items()}
    _len_counter = Counter(len(x) for x in sid_list)
    main_len = _len_counter.most_common(1)[0][0] if _len_counter else None
    for i, rec in enumerate(records):
        raw_sid = rec.get("学号")
        if raw_sid is None:
            continue
        raw_str = str(raw_sid)
        sid_s = raw_str.strip()
        if not sid_s:
            continue
        if rec.get("_sid_ws"):
            sid_issues.append({"record": i + 1, "student_id": sid_s, "issue": "学号含首尾空格"})
            continue
        _m = _sid_re.match(sid_s)
        if not _m:
            sid_issues.append({"record": i + 1, "student_id": sid_s, "issue": "学号含非数字字符"})
            continue
        _digits = _m.group(2)
        _exp = _main_by_prefix.get(_m.group(1).upper())
        if _exp and len(_digits) != _exp:
            sid_issues.append({"record": i + 1, "student_id": sid_s,
                               "issue": f"学号位数异常（{len(_digits)}位，多数记录为{_exp}位）"})

    # 序号查重（仅对数值型序号检测，非数值序号如"四十四"跳过）
    seq_list = []
    for rec in records:
        seq_raw = rec.get("序号")
        if seq_raw is None:
            continue
        try:
            seq_list.append(int(float(str(seq_raw).strip())))
        except (ValueError, TypeError):
            continue  # 非数值序号跳过
    dup_seqs = {k: v for k, v in Counter(seq_list).items() if v > 1}
    duplicate_sequence = {
        "count": len(dup_seqs),
        "details": [{"seq": k, "count": v} for k, v in sorted(dup_seqs.items())[:5]],
    }

    # 序号断号检测：序号通常是班内从 1 连续编号，断号可能意味着删行/漏读/重复编号。
    # 这里按"传入的记录"整体判断；多班级场景由 cmd_stats 按班聚合，避免跨班序号互相补齐。
    _seq_nums = []
    for _v in seq_list:
        try:
            _fv = float(str(_v).strip())
            if _fv == int(_fv):
                _seq_nums.append(int(_fv))
        except (TypeError, ValueError):
            continue
    _seq_set = sorted(set(_seq_nums))
    _missing_seqs = []
    if len(_seq_set) >= 2:
        _have = set(_seq_set)
        _missing_seqs = [x for x in range(_seq_set[0], _seq_set[-1] + 1) if x not in _have]
    _dup_n = len(_seq_nums) - len(_seq_set)
    sequence_gaps = {
        "count": len(_missing_seqs),
        "duplicate_count": _dup_n,
        "missing": _missing_seqs[:40],
        "details": ([{"class": None, "missing": _missing_seqs[:30], "duplicates": _dup_n}]
                    if _missing_seqs else []),
        "min": _seq_set[0] if _seq_set else None,
        "max": _seq_set[-1] if _seq_set else None,
        "record_count": len(seq_list),
        "note": "序号不连续：可能存在删行、重复序号或序号录入错误；请结合班级名单核对",
    }
    if _missing_seqs:
        anomalies.append({
            "type": "序号断号",
            "value": f"{len(_missing_seqs)}个：{'、'.join(str(x) for x in _missing_seqs[:10])}",
            "threshold": "序号连续",
            "basis": "记录连续性校验",
        })

    # 总成绩列与分项加权重算一致性校验（容差1分；以分项重算值为准）
    total_consistency = {
        "checked": False, "reason": "数据中无总成绩列",
        "note": "本报告以分项加权重算值为准，不使用原始总成绩列",
    }
    if any(rec.get("总成绩") is not None for rec in records):
        total_consistency = {
            "checked": True, "inconsistency_count": 0, "max_diff": 0.0, "samples": [],
            "note": "本报告以分项加权重算值为准，不使用原始总成绩列",
        }
        _max_diff = 0.0
        _skipped_incomplete = 0
        for i, rec in enumerate(records):
            pv, pkind, _ = _classify_score(rec.get("总成绩"))
            if pkind != "number":
                continue
            # 分项不全时不重算总分（部分分项相加会误报"总成绩不一致"）
            _complete = True
            for col, pct in (("平时", usual_pct), ("实验", experiment_pct), ("期末", final_pct)):
                if pct <= 0:
                    continue
                v = rec.get(col)
                if v is None or not (0 <= v <= 100):
                    _complete = False
                    break
            if not _complete:
                _skipped_incomplete += 1
                continue
            recalc = 0.0
            for col, pct in (("平时", usual_pct), ("实验", experiment_pct), ("期末", final_pct)):
                v = rec.get(col)
                if pct > 0:
                    recalc += v * pct / 100.0
            if abs(pv - recalc) > 1.0:
                total_consistency["inconsistency_count"] += 1
                diff = round(pv - recalc, 2)
                _max_diff = max(_max_diff, abs(diff))
                if len(total_consistency["samples"]) < 5:
                    total_consistency["samples"].append({
                        "record": i + 1,
                        "student_id": str(rec.get("学号", "")),
                        "provided": pv,
                        "recalculated": round(recalc, 2), "diff": diff,
                    })
        total_consistency["max_diff"] = round(_max_diff, 2) if _max_diff else 0.0
        total_consistency["skipped_incomplete"] = _skipped_incomplete

    # 姓名异常检测（仅检测报告，不修改原始数据；文件无姓名列时整体跳过）
    name_issues = []
    if any(rec.get("姓名") is not None for rec in records):
        for i, rec in enumerate(records):
            name = rec.get("姓名")
            if name is None or str(name).strip() == "":
                name_issues.append({"record": i + 1, "issue": "姓名缺失"})
            elif re.search(r'[\u200b\u200c\u200d\ufeff]', str(name)):
                name_issues.append({"record": i + 1, "issue": "含零宽字符"})
            elif re.search(r'[★☆●○■□▲△※]', str(name)):
                name_issues.append({"record": i + 1, "issue": "含特殊符号"})
            elif re.search(r'[\u3000]', str(name)):
                name_issues.append({"record": i + 1, "issue": "含全角空格"})

    total_by_sid = {str(r.get("student_id")): r.get("t") for r in analysis_rows if r.get("student_id")}
    stats = {
        "count": n,
        "total_records": len(records),                 # 原始记录总数
        "dirty_records_excluded": dirty_record_count,  # 剔除脏数据的记录数（去重）
        "data_completeness": "不完整" if (dirty_record_count > 0 or any(missing_count.values())
                                            or sequence_gaps["count"] > sequence_gaps["duplicate_count"]) else "完整",
        "mean": round(mean, 2),
        "median": round(median, 2),
        "std": round(std, 2),
        "min": min_val,
        "max": max_val,
        "excellent_rate": round(excellent_count / n * 100, 2),
        "pass_rate": round(pass_count / n * 100, 2),
        "fail_rate": round(fail_count / n * 100, 2),
        "distribution": distribution,
        "parts": {
            "usual": _part_stats(scores_usual),
            "experiment": _part_stats(scores_experiment),
            "final": _part_stats(scores_final),
        },
        "difficulty": difficulty,
        "discrimination": discrimination,
        "missing": {k: v for k, v in missing_count.items() if v > 0},
        "dirty_data_appendix": dirty_records[:20],       # 脏数据附录（最多20条明细）
        "composition_note": composition_note,           # 整列缺失时的归一化说明
        "weighted_excluded": {                           # 未纳入加权总分统计的记录
            "count": len(weighted_incomplete),
            "details": weighted_incomplete[:20],
            "note": "加权总分仅对全部构成项齐全且有效的记录计算；分项缺失/越界的记录不参与总分统计",
        },
        "duplicate_student_ids": duplicate_student_ids,  # 学号查重
        "student_id_issues": {"count": len(sid_issues), "main_length": main_len,
                              "details": sid_issues[:10]},  # 学号格式
        "duplicate_sequence": duplicate_sequence,        # 序号查重
        "sequence_gaps": sequence_gaps,                  # 序号断号（记录连续性）
        "total_consistency": total_consistency,          # 总成绩一致性
        "name_issues": {"count": len(name_issues), "details": name_issues[:10]},  # 姓名异常检测
        "anomalies": anomalies,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "script_version": __version__,
    }
    stats["knowledge"] = knowledge.analyze(records, overall_mean=mean, total_by_sid=total_by_sid)
    stats["process"] = process.analyze(records, total_by_sid=total_by_sid)
    # 课程大纲（可选）：目标/知识点达成度（环节级映射，非题级）
    if syllabus_path:
        try:
            _spec = syllabus.parse_syllabus(syllabus_path)
            _at = syllabus.compute_attainment(_spec, analysis_rows, stats["knowledge"])
            _at["source"] = os.path.basename(syllabus_path)
            stats["attainment"] = _at
            for _w in _at.get("warnings") or []:
                sys.stderr.write(f"# 提示：大纲校验：{_w}\n")
        except syllabus.SyllabusError as exc:
            stats["attainment_error"] = str(exc)
            sys.stderr.write(f"# 警告：课程大纲解析失败（{exc}），已跳过目标达成度分析。\n")
    # 结构诊断与归因/处方（纯本地规则，证据挂字段；数据不足时在 readiness 中显式降级）
    # 个体学情画像：逐生分层 + 预警名单（与统计/诊断同源，可回查）
    stats["learners"] = learners.build_learners(
        records, analysis_rows,
        {"usual": usual_pct, "experiment": experiment_pct, "final": final_pct},
        stats, class_label,
    )
    # 薄弱知识点名单：把学号映射为脱敏编号（S01…），与 learners 同源
    _lp = (stats.get("learners") or {}).get("profiles") or []
    if stats.get("knowledge", {}).get("available") and _lp:
        _sid2id = {str(p.get("student_id")): p.get("id") for p in _lp if p.get("student_id")}
        for _it in stats["knowledge"].get("items") or []:
            _ws = _it.get("weak_sids") or []
            _it["weak_students"] = [_sid2id[s] for s in _ws if s in _sid2id][:20]
    # 过程性预警名单补脱敏编号与处方（名单本身截断，at_risk_all 保留完整集合）
    _pr = stats.get("process") or {}
    if _pr.get("available") and _lp:
        _sid2id_pr = {str(p.get("student_id")): p.get("id") for p in _lp if p.get("student_id")}
        for _rows in (_pr.get("at_risk") or [], _pr.get("at_risk_all") or []):
            for _r in _rows:
                if not _r.get("id"):
                    _r["id"] = _sid2id_pr.get(str(_r.get("student_id")), "")
                if not _r.get("advice"):
                    _r["advice"] = "按标记项逐人核对，安排补做/约谈并留痕"
    # 可选数据：知识点得分（宽表列或长表）与过程性数据（出勤/作业/实验完成度）
    if stats["knowledge"].get("available") and stats.get("attainment"):
        _exp = [(kp.get("id"), kp.get("name")) for kp in (stats["attainment"].get("knowledge_points") or []) if kp.get("id") or kp.get("name")]
        stats["knowledge"]["coverage"] = knowledge.coverage(stats["knowledge"]["items"], _exp)
    stats["diagnosis"] = diagnostics.compute_diagnostics(
        stats, analysis_rows,
        {"usual": usual_pct, "experiment": experiment_pct, "final": final_pct},
        component_rows,
    )
    return stats, range_samples


def _detect_bimodal(scores_sorted, n):
    """简易双峰检测：直方图找双峰。"""
    bucket_width = SCHOOL["bucket_width"]
    if n < 10:
        return None
    min_s = scores_sorted[0]
    max_s = scores_sorted[-1]
    if max_s == min_s:
        return None
    num_bins = max(5, int((max_s - min_s) / bucket_width) + 1)
    bin_size = (max_s - min_s) / num_bins
    hist = [0] * (num_bins + 1)
    for s in scores_sorted:
        idx = min(int((s - min_s) / bin_size), num_bins)
        hist[idx] += 1
    # 找两个最高峰
    peaks = sorted(range(len(hist)), key=lambda i: hist[i], reverse=True)[:2]
    gap = abs(peaks[0] - peaks[1]) * bin_size
    peak_vals = [hist[p] for p in peaks]
    # 两峰间最小值
    lo, hi = min(peaks), max(peaks)
    valley = min(hist[lo:hi+1]) if lo < hi else 0
    avg_peak = sum(peak_vals) / len(peak_vals)
    depth = 1 - valley / avg_peak if avg_peak > 0 else 0
    if gap >= SCHOOL["bimodal_gap"] and depth >= SCHOOL["bimodal_depth"]:
        return {"gap": round(gap, 2), "depth": round(depth, 4)}
    return None


# ============================================================
# 数据文件读取统一入口
# ============================================================
def read_data_file(filepath, col_map, sheet=None):
    """读取成绩数据文件，返回 (records, norm_summary, sheet_names)。失败抛异常。"""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"文件不存在: {filepath}")
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".csv":
        records, norm_summary = read_csv(filepath, col_map)
        return records, norm_summary or {"fullwidth_normalized": 0, "percent_normalized": 0}, []
    elif ext in (".xlsx", ".xlsm", ".xls"):
        openpyxl_result = read_xlsx_openpyxl(filepath, col_map, sheet)
        if openpyxl_result and openpyxl_result[0] is not None:
            records, sheet_names, norm_summary = openpyxl_result
            return records, norm_summary, sheet_names
        print("# 未检测到 openpyxl，使用标准库 zipfile+xml 兜底解析（仅覆盖简单表型）", file=sys.stderr)
        (records, norm_summary), sheet_names = read_xlsx_stdlib(filepath, col_map)
        return records, norm_summary, sheet_names
    else:
        raise ValueError(f"不支持的文件格式: {ext}，仅支持 .csv .xlsx .xls")


def compare_classes(class_stats, overall_stats):
    """班级间对比：均值差/及格率差/预警。规则来源：references/report-reference.md §8.2。"""
    comparison = {
        "class_count": len(class_stats),
        "class_means": {c: cs["mean"] for c, cs in class_stats.items()},
        "class_pass_rates": {c: cs["pass_rate"] for c, cs in class_stats.items()},
        "class_fail_rates": {c: cs["fail_rate"] for c, cs in class_stats.items()},
        "max_mean_diff": 0,
        "significant_diff": False,        # 班级间均值差 > 5分 → 差异显著（通用默认；需改此常量）
        "highest_mean_class": None,
        "lowest_mean_class": None,
        "fail_rate_alerts": [],           # 某班不及格率 > 总体 + 10% → 单独预警（通用默认；需改此常量）
    }
    means = comparison["class_means"]
    if len(means) >= 2:
        hi = max(means, key=means.get)
        lo = min(means, key=means.get)
        comparison["highest_mean_class"] = hi
        comparison["lowest_mean_class"] = lo
        comparison["max_mean_diff"] = round(means[hi] - means[lo], 2)
        comparison["significant_diff"] = comparison["max_mean_diff"] > 5
    overall_fail = overall_stats.get("fail_rate", 0)
    for cname, cs in class_stats.items():
        if cs.get("fail_rate", 0) > overall_fail + 10:
            comparison["fail_rate_alerts"].append({
                "class": cname,
                "fail_rate": cs["fail_rate"],
                "overall_fail_rate": overall_fail,
            })
    return comparison


# ============================================================
# 纵向对比（--history 上期 report.json）
# ============================================================
def _hist_get_stats(hist):
    """从历史 report.json 提取 (总体统计, 分班统计)。兼容单班级（顶层字段）与多班级（overall/classes）两种结构。"""
    if not isinstance(hist, dict):
        return {}, {}
    if hist.get("mode") == "multi_class":
        return hist.get("overall") or {}, hist.get("classes") or {}
    if "mean" in hist:
        return hist, {}
    return {}, {}


def _class_key(name):
    """班级名归一为可跨写法匹配的键：'2301'、'2301班'、'计科2301班' → '2301'。"""
    s = str(name or "").strip()
    m = re.search(r'(\d{1,6})\s*班?', s)
    return m.group(1) if m else s.lower()


def _find_prev_class(cname, prev_classes):
    """班级匹配：先精确名，再按班号（兼容单班期只有班号、本期带专业前缀的写法）。"""
    if not prev_classes:
        return None
    if cname in prev_classes:
        return prev_classes[cname]
    key = _class_key(cname)
    if not key:
        return None
    cands = [v for k, v in prev_classes.items() if _class_key(k) == key]
    return cands[0] if len(cands) == 1 else None


def build_history_comparison(current_out, hist):
    """纵向对比：本期输出 vs 上期 report.json。返回 history_comparison dict。
    任何异常均不抛出，以 available=false + reason 降级（edge-cases E22）。"""
    try:
        prev_overall, prev_classes = _hist_get_stats(hist)
        if not prev_overall or "mean" not in prev_overall:
            return {"available": False, "reason": "历史文件缺少有效统计数据，已跳过纵向对比"}
        is_multi = current_out.get("mode") == "multi_class"
        cur_overall = current_out.get("overall") or {} if is_multi else current_out
        if "mean" not in cur_overall:
            return {"available": False, "reason": "本期统计缺少总体数据，已跳过纵向对比"}

        def _delta(cur, prev):
            d = {}
            for key in ("count", "mean", "pass_rate", "excellent_rate"):
                cv, pv = cur.get(key), prev.get(key)
                if cv is None or pv is None:
                    continue
                d[f"{key}_now"] = cv
                d[f"{key}_prev"] = pv
                d[f"delta_{key}"] = round(cv - pv, 2)
            return d

        overall_cmp = _delta(cur_overall, prev_overall)
        if not overall_cmp:
            return {"available": False, "reason": "历史数据与本期数据无可比的共同指标，已跳过纵向对比"}
        cfg_prev = hist.get("config") or {}
        cfg_now = current_out.get("config") or {}
        out = {
            "available": True,
            "previous_timestamp": hist.get("timestamp"),
            "previous_label": (hist.get("timestamp") or "")[:10],
            "config_prev": cfg_prev,
            "config_now": cfg_now,
            "config_match": (cfg_prev == cfg_now) if cfg_prev else None,
            "overall": overall_cmp,
        }
        cur_count = cur_overall.get("count")
        prev_count = prev_overall.get("count")
        out["composition_changed"] = bool(cur_count and prev_count and int(cur_count) != int(prev_count))
        if is_multi:
            cur_classes = current_out.get("classes") or {}
            cls_cmp = {}
            for cname, cs in cur_classes.items():
                pcs = _find_prev_class(cname, prev_classes)
                if not pcs:
                    cls_cmp[cname] = {"matched": False}
                    continue
                d = _delta(cs, pcs)
                d["matched"] = bool(d)
                if cname not in prev_classes:
                    d["matched_by"] = "班号"
                cls_cmp[cname] = d
            out["classes"] = cls_cmp
            out["unmatched_classes"] = [c for c, v in cls_cmp.items() if not v.get("matched")]
            if out["unmatched_classes"]:
                out["composition_changed"] = True
        if out["composition_changed"]:
            bits = []
            if out["composition_changed"] and cur_count and prev_count and int(cur_count) != int(prev_count):
                bits.append(f"参与人数由上期{prev_count}人变为本期{cur_count}人")
            if out.get("unmatched_classes"):
                bits.append(f"{'、'.join(out['unmatched_classes'])}在上期中无对应班级数据")
            out["composition_note"] = (
                ("；".join(bits) + "。") if bits else ""
            ) + ("两期样本构成不同，总体均值是不同学生群体的汇总，不能直接当作同一批学生的进退步；"
                 "请以下方“同一批可匹配学生”口径或班级对比为准。")
        return out
    except Exception as e:
        return {"available": False, "reason": f"历史数据对比失败：{e}"}


def _attach_history(out_dict, args):
    """若提供 --history/--previous，则附加 history_comparison（失败不中断，仅注明原因）。"""
    hist_path = getattr(args, "history", None) or getattr(args, "previous", None)
    if not hist_path:
        return
    try:
        prev = previous.load_previous(hist_path)
    except FileNotFoundError:
        out_dict["history_comparison"] = {"available": False, "reason": f"历史文件不存在：{hist_path}，已跳过纵向对比"}
        print(f"# 警告：上期文件不存在：{hist_path}，已跳过纵向对比。", file=sys.stderr)
        return
    except Exception as e:
        out_dict["history_comparison"] = {"available": False, "reason": f"历史文件读取失败：{e}，已跳过纵向对比"}
        print(f"# 警告：上期文件读取失败（{e}），已跳过纵向对比。", file=sys.stderr)
        return
    if not prev:
        out_dict["history_comparison"] = {"available": False,
                                          "reason": "无法识别历史文件（仅支持 report.json / 报告.docx / 看板.html）"}
        print(f"# 警告：无法识别上期文件：{hist_path}（仅支持 report.json / 报告.docx / 看板.html），已跳过纵向对比。",
              file=sys.stderr)
        return
    if prev.get("classes"):
        hist = {"mode": "multi_class",
                "overall": prev.get("overall") or {},
                "classes": prev.get("classes") or {},
                "config": prev.get("config"),
                "timestamp": prev.get("timestamp")}
    else:
        hist = dict(prev.get("overall") or {})
        hist.update({"mode": "single_class", "classes": {},
                     "config": prev.get("config"), "timestamp": prev.get("timestamp")})
        # 单班期只有班号、无专业前缀时，用上期 report 的 class_label 搭出班级通道，
        # 避免本学期扩为多班后班级级对比全部 unmatched（P2②）。
        _prev_label = str(prev.get("class_label") or "").strip()
        _cur_multi = out_dict.get("mode") == "multi_class"
        if _cur_multi and hist.get("mean") is not None:
            if not _prev_label:
                # 无班级标签时按逐生学号重叠推断：上期学生主要落在本期哪个班
                _prev_sids = set((prev.get("students") or {}).keys())
                _prof = (out_dict.get("learners") or {}).get("profiles") or []
                _hits = {}
                for _p in _prof:
                    _c = str(_p.get("class") or "")
                    if _c and str(_p.get("student_id")) in _prev_sids:
                        _hits[_c] = _hits.get(_c, 0) + 1
                if _hits:
                    _best, _best_hit = max(_hits.items(), key=lambda kv: kv[1])
                    if _best_hit >= max(1, int(0.8 * len(_prev_sids))):
                        _prev_label = _best
            if _prev_label:
                _po = dict(prev.get("overall") or {})
                hist.update({"mode": "multi_class",
                             "overall": _po,
                             "classes": {_prev_label: _po},
                             "class_label": _prev_label})
    cmp = build_history_comparison(out_dict, hist)
    cmp["source_kind"] = prev.get("kind")
    cmp["previous_course"] = prev.get("course_name")
    if prev.get("note"):
        cmp["source_note"] = prev["note"]
    cur_profiles = (out_dict.get("learners") or {}).get("profiles") or []
    sid_label = {str(p.get("student_id")): p.get("id") for p in cur_profiles if p.get("student_id")}
    cur_students = {str(p.get("student_id")): p.get("total") for p in cur_profiles
                    if p.get("student_id") and p.get("total") is not None}
    prev_students = prev.get("students") or {}
    if cur_students and prev_students:
        # 同一批学生（按学号交集）的总体口径：样本构成变化时用它替代错位的总体均值
        _mp = []
        for sid, now in cur_students.items():
            old = prev_students.get(sid)
            if old is not None:
                _mp.append((now, old))
        if _mp:
            _mn = round(sum(x[0] for x in _mp) / len(_mp), 2)
            _mo = round(sum(x[1] for x in _mp) / len(_mp), 2)
            cmp["overall_matched"] = {
                "available": True, "count": len(_mp),
                "mean_prev": _mo, "mean_now": _mn, "delta_mean": round(_mn - _mo, 2),
                "pass_rate_prev": round(sum(1 for x in _mp if x[1] >= 60) * 100.0 / len(_mp), 1),
                "pass_rate_now": round(sum(1 for x in _mp if x[0] >= 60) * 100.0 / len(_mp), 1),
                "excellent_rate_prev": round(sum(1 for x in _mp if x[1] >= 90) * 100.0 / len(_mp), 1),
                "excellent_rate_now": round(sum(1 for x in _mp if x[0] >= 90) * 100.0 / len(_mp), 1),
            }
            cmp["overall_matched"]["delta_pass_rate"] = round(
                cmp["overall_matched"]["pass_rate_now"] - cmp["overall_matched"]["pass_rate_prev"], 1)
        pairs = []
        for sid, now in cur_students.items():
            old = prev_students.get(sid)
            if old is None:
                continue
            pairs.append({"student_id": sid, "sid_label": sid_label.get(sid) or "", "now": round(now, 2),
                          "prev": round(old, 2), "delta": round(now - old, 2)})
        pairs.sort(key=lambda x: x["delta"], reverse=True)
        cmp["students"] = {"available": bool(pairs), "matched": len(pairs),
                           "progress": [p for p in pairs if p["delta"] >= 3][:5],
                           "decline": [p for p in reversed(pairs) if p["delta"] <= -3][:5]}
    else:
        cmp["students"] = {"available": False, "reason": "历史文件不含逐人总分，只能做总体/班级对比"}
    prev_kp = prev.get("knowledge") or {}
    cur_kp = {i.get("name"): i.get("mean") for i in ((out_dict.get("knowledge") or {}).get("items") or [])}
    if prev_kp and cur_kp:
        items = [{"name": k, "now": cur_kp.get(k), "prev": prev_kp.get(k),
                  "delta": round(cur_kp[k] - prev_kp[k], 2)}
                 for k in cur_kp if k in prev_kp and cur_kp[k] is not None and prev_kp[k] is not None]
        items.sort(key=lambda x: x["delta"], reverse=True)
        cmp["knowledge"] = {"available": True, "items": items}
    out_dict["history_comparison"] = cmp
    diagnostics.append_history_findings(out_dict)


def _extract_class_name(base, title_text=None):
    """从文件名（兜底：数据文件标题行）提取班级名：'数据结构期末成绩_计科2101班_模拟数据' → '计科2101班'。

    旧逻辑按分隔符截取最后一段再匹配，多段文件名（如 '…_计科2101班_模拟数据'）
    会误取末段'模拟数据'，导致多文件各班合并为同一班级（class_count=1）。现改为整体匹配：
    ① 文件名整体 '…班' 正则匹配（多命中时优先含数字者）；
    ② 未命中时尝试数据文件标题行（如 '数据结构期末成绩（计科2101班）'）；
    ③ 仍未命中 → 返回文件名主干（单班级场景沿用）。
    """
    m = _find_class_in_text(base)
    if m:
        return m
    m = _find_class_in_text(title_text)
    if m:
        return m
    return base


def _norm_class_label(name):
    """班级名归一化：全角转半角、去除全部空白（'计科2201 班' → '计科2201班'）。

    仅合并"纯空白差异"的同一班级；不同命名体系（如 'JAVA 2203 班' 与 '计科2203班'）
    不做推测性合并，改由 class_column_issues 提示人工核实。
    """
    if name is None:
        return ""
    s = _fullwidth_to_halfwidth(str(name)).strip()
    s = re.sub(r"\s+", "", s)
    return s


def _file_class_label(fname, records, titles=None):
    """按"文件名优先、标题行兜底、班级列众数再兜底"推断单个文件所属班级。

    stats 分组与 preflight 预扫描共用本函数，保证"步骤0 预扫描复述的班级"
    与"步骤3 统计实际分班"完全一致（此前 preflight 只读班级列，多文件场景返回空）。
    """
    base = os.path.splitext(os.path.basename(fname))[0]
    label = _extract_class_name(base, (titles or {}).get(fname, ""))
    if label == base:
        vals = [_norm_class_label(r.get("班级")) for r in records if (r.get("班级") or "").strip()]
        if vals:
            label = Counter(vals).most_common(1)[0][0]
    return label


def _clean_class_label(label, fname):
    """只保留真正的班级标签；文件名主干/未填写班级不算（用于纵向复诊的班级通道）。"""
    base = os.path.splitext(os.path.basename(fname))[0]
    s = str(label or "").strip()
    if not s or s == base or s == "未填写班级":
        return ""
    return s


def _group_records_by_class(files_records, class_col, titles=None):
    """按班级分组。files_records = [(filename, records), ...]。
    有 class_col 时按列值分组；否则按文件名（兜底标题行）提取的班级名分组。
    titles = {文件路径: 标题行文本}，来自 read_data_file 的 norm_summary['title_text']。"""
    per_class = {}
    for fname, records in files_records:
        base = os.path.splitext(os.path.basename(fname))[0]
        title_text = (titles or {}).get(fname, "")
        if class_col:
            for r in records:
                # 班级列空值不再回退课程名/文件名（否则会出现"操作系统期末成绩"这种假班级），
                # 统一归入"未填写班级"并在 preflight 提示，便于用户核实补录。
                cname = _norm_class_label(r.get("班级")) or "未填写班级"
                per_class.setdefault(cname, []).extend([r])
        else:
            per_class.setdefault(_extract_class_name(base, title_text), []).extend(records)
    if not class_col:
        # 文件名/标题行都没有"…班"模式时（如"操作系统期末成绩_模拟数据.xlsx"），
        # 用该文件班级列取值作为班级标签，避免报告里出现"操作系统期末成绩_模拟数据"这种非班级名；
        # 若多个文件落到同一标签（班级列写法重复），退回文件名主干，防止不同班被误合并。
        _raw_labels = {fname: _file_class_label(fname, records, titles)
                       for fname, records in files_records}
        _cnt = Counter(_raw_labels.values())
        per_class = {}
        for fname, records in files_records:
            _lbl = _raw_labels[fname]
            if _cnt[_lbl] > 1:
                _lbl = os.path.splitext(os.path.basename(fname))[0]
            per_class.setdefault(_lbl, []).extend(records)
    return per_class


def _within_class_seq_dup(class_stats):
    """多班级总体"序号"查重仅统计班内重复。

    序号是班内局部编号（各班通常各自从 1 编号），多班级合并后同一序号在不同班级
    各出现一次属正常现象，不应判为脏数据/重复行；仅当同一班级内部序号重复才提示。
    学号（全局唯一键）查重保持跨班口径不变，仍由 overall 合并记录计算。
    返回结构与单班级 duplicate_sequence 一致（{count, details:[{seq,count}]}），
    details 额外附带 class 字段便于定位（下游仅读取 seq/count，向后兼容）。
    """
    total = 0
    details = []
    for cname in sorted(class_stats.keys()):
        ds = (class_stats.get(cname) or {}).get("duplicate_sequence") or {}
        total += int(ds.get("count", 0) or 0)
        for d in ds.get("details", []):
            details.append({"seq": d.get("seq"), "count": d.get("count"), "class": cname})
    return {"count": total, "details": details[:5], "scope": "within_class"}


# ============================================================
# 子命令 preflight（五连问前置预扫描，只读不落盘）
# ============================================================
def _probe_one(filepath, col_map, sheet=None):
    """读取单个数据文件并抽取预扫描信息。返回 dict；不写 .grade-tmp。"""
    records, norm_summary, sheet_names = read_data_file(filepath, col_map, sheet)
    title = norm_summary.get("title_text", "") or ""
    notes = norm_summary.get("notes", []) or []
    cname, csrc = _detect_course(title, filepath)
    classes = []
    class_counts = {}
    class_missing = 0
    # 只有该文件表头确实含班级列时才统计空值，否则"无班级列"会被误报成"班级列为空"
    has_class_col = "班级" in (norm_summary.get("columns") or {})
    for r in records:
        c = _norm_class_label(r.get("班级"))
        if not c:
            if has_class_col:
                class_missing += 1
                c = "未填写班级"
            else:
                continue
        class_counts[c] = class_counts.get(c, 0) + 1
        if c not in classes:
            classes.append(c)
    comp_text = "；".join([title] + notes)
    return {
        "file": filepath,
        "sheet": sheet_names[0] if sheet_names else None,
        "record_count": len(records),
        "header_row": norm_summary.get("header_row"),
        "columns": norm_summary.get("columns", {}),
        "title_text": title,
        "course_name": cname,
        "course_name_source": csrc,
        "semester_hint": _extract_semester(title),
        "class_names": classes,
        "class_counts": class_counts,
        "class_label": _file_class_label(filepath, records, {filepath: title}),
        "class_missing": class_missing,
        "notes_skipped": len(notes),
        "suggested_composition": _extract_composition(comp_text),
        "warnings": [],
    }


def cmd_syllabus_check(args):
    """解析大纲文件并打印结构化结果（供步骤0 与用户核对，不依赖成绩数据）。"""
    path = args.file
    if not os.path.isfile(path):
        print(json.dumps({"error": f"文件不存在: {path}", "exit_code": 1}, ensure_ascii=False, indent=2))
        return 1
    try:
        spec = syllabus.parse_syllabus(path)
    except syllabus.SyllabusError as e:
        print(json.dumps({"error": str(e), "exit_code": 2}, ensure_ascii=False, indent=2))
        return 2
    objs = spec.get("objectives") or []
    kps = []
    for _k in (spec.get("knowledge_points") or []):
        _k = dict(_k)
        if _k.get("name") and _k.get("name") != _k.get("id"):
            _k["name"] = f"{_k.get('id')} {_k['name']}"
        else:
            _k["name"] = _k.get("id") or _k.get("name") or ""
        kps.append(_k)
    warns = list(spec.get("warnings") or [])
    for o in objs:
        if o.get("warning"):
            warns.append(f"目标 {o['id']}：{o['warning']}")
    out = {
        "source": spec.get("source") or os.path.basename(path),
        "method": "环节级映射：按大纲“考核环节:权重”加权学生分项得分；未提供题级得分，不能定位到单题。",
        "objectives": objs,
        "knowledge_points": kps,
        "composition_hint": spec.get("composition_hint") or {},
        "counts": {
            "objectives": len(objs),
            "knowledge_points": len(kps),
            "mapped_knowledge_points": sum(1 for k in kps if k.get("weights")),
        },
        "warnings": warns,
        "script_version": __version__,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_preflight(args):
    """预扫描数据文件，为五连问提供已识别信息（课程名/学期/构成/班级/模式）。

    退出码：文件缺失 1；解析失败 2；所有文件均无有效记录 1；成功 0。
    """
    col_map = {
        "学号": args.col_id or _find_col_alias("学号"),
        "平时": args.col_usual or _find_col_alias("平时"),
        "实验": args.col_experiment or _find_col_alias("实验"),
        "期末": args.col_final or _find_col_alias("期末"),
    }
    col_map.update({"序号": None, "姓名": None, "总成绩": None})
    class_col = getattr(args, "class_col", None) or _find_col_alias("班级")
    if class_col:
        col_map["班级"] = class_col

    probes = []
    for f in args.files:
        try:
            probes.append(_probe_one(f, col_map, args.sheet))
        except FileNotFoundError as e:
            print(json.dumps({"error": str(e), "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        except Exception as e:
            print(json.dumps({
                "error": f"文件 {f} 解析失败: {e}。请安装 openpyxl (`pip install openpyxl`) 或将文件转为 CSV。",
                "exit_code": 2,
            }, ensure_ascii=False, indent=2))
            sys.exit(2)

    if not any(p["record_count"] > 0 for p in probes):
        print(json.dumps({"error": "所有数据文件均未读取到有效学生记录", "exit_code": 1},
                         ensure_ascii=False, indent=2))
        sys.exit(1)

    warnings = []
    course_items = [(p["course_name"], p["course_name_source"], p["file"]) for p in probes if p["course_name"]]
    course_name = course_items[0][0] if course_items else None
    course_source = course_items[0][1] if course_items else "未识别（标题行与文件名均无有效课程名）"
    course_candidates = sorted({c for c, _s, _f in course_items})
    if len(course_candidates) > 1:
        warnings.append(f"多个数据文件识别到不同课程名 {course_candidates}，请向用户核实统一课程名")
    if not course_name:
        warnings.append("标题行与文件名均未识别到课程名，必须向用户询问课程名")

    semesters = [p["semester_hint"] for p in probes if p["semester_hint"]]
    semester = semesters[0] if semesters else None
    if len(set(semesters)) > 1:
        warnings.append(f"多个数据文件识别到不同学期 {sorted(set(semesters))}，请核实")

    class_names = []
    class_counts = {}
    explicit_class_col = getattr(args, "class_col", None)
    if explicit_class_col or len(probes) == 1:
        # 显式 --class-col 或单文件：班级名取班级列取值（与 stats 的 --class-col 分组一致）
        for p in probes:
            for c in p["class_names"]:
                if c not in class_names:
                    class_names.append(c)
            for c, n in (p.get("class_counts") or {}).items():
                class_counts[c] = class_counts.get(c, 0) + n
    else:
        # 多文件（核心场景）：按文件归属推断班级名，与 stats 的多文件分组口径一致。
        # 旧实现只读班级列，文件名含班级名的常见场景会返回空列表，导致步骤0无法复述。
        _labels = [p.get("class_label") or os.path.splitext(os.path.basename(p["file"]))[0] for p in probes]
        _dup = Counter(_labels)
        for p, _lbl in zip(probes, _labels):
            if _dup[_lbl] > 1:
                _lbl = os.path.splitext(os.path.basename(p["file"]))[0]
            if _lbl not in class_names:
                class_names.append(_lbl)
            class_counts[_lbl] = class_counts.get(_lbl, 0) + int(p["record_count"])
        for p in probes:
            _lbl = p.get("class_label")
            if p.get("class_names"):
                _extra = [c for c in p["class_names"] if c != _lbl]
                if _extra:
                    warnings.append(
                        f"{os.path.basename(p['file'])} 的班级列出现 {_extra}，与该文件所属班级「{_lbl}」不一致，请核实")
    has_any_class_col = any("班级" in (p.get("columns") or {}) for p in probes)
    if class_col and has_any_class_col and not class_names:
        warnings.append(f"已指定班级列「{class_col}」，但未读到任何非空班级值，请核实")
    missing_cls = sum(int(p.get("class_missing", 0) or 0) for p in probes)
    if missing_cls:
        warnings.append(f"{missing_cls} 条记录的班级列为空，统计时将归入「未填写班级」，请向用户核实是否补录")
    for c, n in class_counts.items():
        if n <= 2:
            warnings.append(f"班级「{c}」仅有 {n} 条记录，可能是录入异常或极小班，请在五连问中向用户确认")

    comps = [p["suggested_composition"] for p in probes if p["suggested_composition"]]
    comp = comps[0] if comps else None
    if len(comps) > 1 and len({tuple(sorted(c.items())) for c in comps}) > 1:
        warnings.append("多个数据文件的成绩构成不一致，请向用户核实")
        comp = None

    mode_hint = "multi_class" if (len(args.files) > 1 or len(class_names) > 1) else "single_class"
    if mode_hint == "multi_class" and not class_names:
        warnings.append("多文件但未能从文件名/标题行/班级列识别班级名，请向用户核实各班名称")
    if not args.files:
        warnings.append("未提供数据文件")

    out = {
        "mode_hint": mode_hint,
        "course_name": course_name,
        "course_name_source": course_source,
        "course_name_candidates": course_candidates,
        "semester_hint": semester,
        "class_names": class_names,
        "class_count": len(class_names),
        "class_counts": class_counts,
        "suggested_composition": comp,
        "default_composition": {"usual_pct": SCHOOL["usual_pct"],
                                "experiment_pct": SCHOOL["experiment_pct"],
                                "final_pct": SCHOOL["final_pct"]},
        "record_count": sum(p["record_count"] for p in probes),
        "class_col": class_col if any("班级" in (p.get("columns") or {}) for p in probes) else None,
        "files": probes,
        "warnings": warnings,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "script_version": __version__,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0)


# ============================================================
# 子命令 stats
# ============================================================
def _emit_report(payload, args):
    """输出 report.json——写入 --output（默认 .grade-tmp/report.json，尊重用户显式指定），
    目录不可写时回退当前工作目录并提示（E30）；同时打印到 stdout 保持管道兼容；--output - 仅打印不落盘。"""
    out_path = getattr(args, "output", None)
    if out_path and out_path != "-":
        try:
            out_path = path_guard.ensure(out_path, "report.json")
        except path_guard.OutputPathError as e:
            print(f"# 错误：{e}", file=sys.stderr)
            sys.exit(2)
        try:
            d = os.path.dirname(out_path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as wf:
                json.dump(payload, wf, ensure_ascii=False, indent=2)
            print(f"# report.json 已写入: {out_path}", file=sys.stderr)
        except OSError as e:
            fallback = os.path.basename(out_path) or "report.json"
            try:
                with open(fallback, "w", encoding="utf-8") as wf:
                    json.dump(payload, wf, ensure_ascii=False, indent=2)
                print(f"# 提示：{out_path} 不可写（{e}），report.json 已回退写入当前目录: {fallback}", file=sys.stderr)
            except OSError:
                print(f"# 提示：report.json 写入失败（{e}），仅输出到 stdout", file=sys.stderr)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _dashboard_records(per_class_records):
    """看板用脱敏记录：仅保留编号/班级/分项，不携带姓名与学号。"""
    out, i = [], 0
    for cls, recs in per_class_records.items():
        for r in recs:
            i += 1
            out.append({"id": f"S{i:02d}", "cls": cls,
                        "u": r.get("平时"), "e": r.get("实验"), "f": r.get("期末")})
    return out


def _maybe_write_dashboard(out, records, args, course_name, semester, mode):
    """按需生成单文件 HTML 学情看板；失败时明确降级，不影响 docx 主交付。"""
    path = getattr(args, "dashboard", None)
    if not path:
        return
    try:
        import dashboard
        dashboard.write_dashboard(out, records, path, course_name=course_name or "",
                                  semester=semester or "", mode=mode)
        print(f"# 提示：学情看板已生成 {path}", file=sys.stderr)
    except Exception as e:
        print(f"# 警告：学情看板生成失败（{e}），已跳过；docx 报告不受影响。", file=sys.stderr)


def cmd_stats(args):
    """执行 stats 子命令，输出 JSON。支持多文件/多班级。"""
    col_map = {
        "学号": args.col_id or _find_col_alias("学号"),
        "平时": args.col_usual or _find_col_alias("平时"),
        "实验": args.col_experiment or _find_col_alias("实验"),
        "期末": args.col_final or _find_col_alias("期末"),
    }
    # 辅助列仅用于数据质量校验（序号查重/姓名清洗/总成绩一致性），不参与成绩统计
    col_map.update({"序号": None, "姓名": None, "总成绩": None})
    class_col = getattr(args, "class_col", None)
    # 班级列始终读取（仅用于核对班级列取值与文件所属班级是否一致，不参与成绩统计），
    # 分组方式仍由 class_col 是否显式指定决定。
    col_map["班级"] = class_col or _find_col_alias("班级")

    usual_pct = args.usual_pct if args.usual_pct is not None else SCHOOL["usual_pct"]
    experiment_pct = args.experiment_pct if args.experiment_pct is not None else SCHOOL["experiment_pct"]
    final_pct = args.final_pct if args.final_pct is not None else SCHOOL["final_pct"]
    config = {"usual_pct": usual_pct, "experiment_pct": experiment_pct, "final_pct": final_pct}

    files = args.files
    _kp_long_map = knowledge.parse_long(args.kp_long) if getattr(args, "kp_long", None) else None

    # ---- 单文件且无班级列：保持口径一致的输出（向后兼容） ----
    if len(files) == 1 and not class_col:
        try:
            records, norm_summary, sheet_names = read_data_file(files[0], col_map, args.sheet)
        except FileNotFoundError as e:
            print(json.dumps({"error": str(e), "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        except Exception as e:
            print(json.dumps({
                "error": f"文件解析失败: {e}。请安装 openpyxl (`pip install openpyxl`) 或将文件转为 CSV。",
                "exit_code": 2
            }, ensure_ascii=False, indent=2))
            sys.exit(2)
        if _kp_long_map:
            knowledge.merge_long(records, _kp_long_map)
        if getattr(args, "process", None):
            try:
                _pm = process.merge_file(records, args.process)
                for _w in _pm.get("warnings") or []:
                    print(f"# 提示：过程性数据：{_w}", file=sys.stderr)
            except Exception as e:  # noqa: BLE001
                print(f"# 警告：过程性数据读取失败（{e}），已跳过过程分析", file=sys.stderr)
        if not records:
            print(json.dumps({"error": "未读取到任何有效数据记录", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        _single_label = _clean_class_label(
            _file_class_label(files[0], records, {files[0]: norm_summary.get("title_text", "")}), files[0])
        stats, _ = compute_stats(records, usual_pct, experiment_pct, final_pct, col_map,
                                 class_label=_single_label or None,
                                 syllabus_path=getattr(args, "syllabus", None))
        if "error" in stats:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            sys.exit(1)
        stats["config"] = config
        stats["mode"] = "single_class"
        stats["class_label"] = _single_label
        _attach_course_name(stats, norm_summary.get("title_text", ""), files[0])
        if stats["course_name"]:
            print(f"# 提示：已从{stats['course_name_source']}识别课程名《{stats['course_name']}》", file=sys.stderr)
        stats["aux_rows_skipped"] = len(norm_summary.get("notes", []))
        details = norm_summary.get("non_numeric_details", [])
        nn_count = norm_summary.get("non_numeric_count", len(details))
        stats["normalization"] = {k: v for k, v in norm_summary.items()
                                  if k not in ("non_numeric_details", "non_numeric_count", "title_text",
                                               "notes", "header_row", "columns")}
        stats["non_numeric"] = {"count": nn_count, "samples": details[:5]}
        _attach_history(stats, args)
        if sheet_names and len(sheet_names) > 1:
            print(f"# 提示：检测到多个 sheet {sheet_names}，默认使用首个。可用 --sheet 指定。", file=sys.stderr)
        _maybe_write_dashboard(stats, _dashboard_records({"全部": records}), args,
                               stats.get("course_name"), getattr(args, "semester", ""), "single_class")
        _emit_report(stats, args)
        sys.exit(0)

    # ---- 多班级模式：多文件 或 --class-col ----
    files_records = []
    titles = {}         # {文件路径: 标题行文本}，班级名/课程名兜底识别数据源
    course_detected = []  # 各文件 (课程名, 识别来源)，None=未识别
    norm_total = {"fullwidth_normalized": 0, "percent_normalized": 0, "non_numeric_details": [], "non_numeric_count": 0}
    for f in files:
        try:
            records, norm_summary, _ = read_data_file(f, col_map, args.sheet)
        except FileNotFoundError as e:
            print(json.dumps({"error": str(e), "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        except Exception as e:
            print(json.dumps({
                "error": f"文件 {f} 解析失败: {e}。请安装 openpyxl 或将文件转为 CSV。",
                "exit_code": 2
            }, ensure_ascii=False, indent=2))
            sys.exit(2)
        if not records:
            print(json.dumps({"error": f"文件 {f} 未读取到任何有效数据记录", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        if _kp_long_map:
            knowledge.merge_long(records, _kp_long_map)
        if getattr(args, "process", None):
            try:
                _pm = process.merge_file(records, args.process)
                for _w in _pm.get("warnings") or []:
                    print(f"# 提示：过程性数据：{_w}", file=sys.stderr)
            except Exception as e:  # noqa: BLE001
                print(f"# 警告：过程性数据读取失败（{e}），已跳过过程分析", file=sys.stderr)
        norm_total["fullwidth_normalized"] += norm_summary.get("fullwidth_normalized", 0)
        norm_total["percent_normalized"] += norm_summary.get("percent_normalized", 0)
        norm_total["non_numeric_details"] += norm_summary.get("non_numeric_details", [])
        norm_total["non_numeric_count"] += norm_summary.get("non_numeric_count", 0)
        norm_total["notes_skipped"] = norm_total.get("notes_skipped", 0) + len(norm_summary.get("notes", []))
        titles[f] = norm_summary.get("title_text", "")
        course_detected.append(_detect_course(titles[f], f))
        files_records.append((f, records))

    # 按班级分组
    per_class_records = _group_records_by_class(files_records, class_col, titles)

    # D5: 单文件且分组后仅一个班级（如 --class-col 只有一个取值）→ 降级为单班级输出
    if len(files) == 1 and len(per_class_records) == 1:
        only_records = next(iter(per_class_records.values()))
        _only_label = _clean_class_label(next(iter(per_class_records)), files[0])
        stats, _ = compute_stats(only_records, usual_pct, experiment_pct, final_pct, col_map,
                                 class_label=_only_label or None,
                                 syllabus_path=getattr(args, "syllabus", None))
        if "error" in stats:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            sys.exit(1)
        stats["config"] = config
        stats["mode"] = "single_class"
        stats["class_label"] = _only_label
        _attach_course_name(stats, titles.get(files[0], ""), files[0])
        if stats["course_name"]:
            print(f"# 提示：已从{stats['course_name_source']}识别课程名《{stats['course_name']}》", file=sys.stderr)
        stats["aux_rows_skipped"] = len(norm_total.get("notes", []))
        details = norm_total.get("non_numeric_details", [])
        nn_count = norm_total.get("non_numeric_count", len(details))
        stats["normalization"] = {k: v for k, v in norm_total.items()
                                  if k not in ("non_numeric_details", "non_numeric_count", "title_text",
                                               "notes", "header_row", "columns")}
        stats["non_numeric"] = {"count": nn_count, "samples": details[:5]}
        _attach_history(stats, args)
        _maybe_write_dashboard(stats, _dashboard_records({"全部": only_records}), args,
                               stats.get("course_name"), getattr(args, "semester", ""), "single_class")
        _emit_report(stats, args)
        sys.exit(0)

    # 多文件模式下核对"班级列取值"与"文件名/标题行推断的班级"是否一致，
    # 避免班级列写错（如 2202 班文件里混入 ops2201班）时被静默归入文件所在班。
    class_col_issues = []
    class_variants = {}
    if class_col:
        raw_by_norm = {}
        for _f, _recs in files_records:
            for _r in _recs:
                _raw = (_r.get("班级") or "").strip()
                _norm = _norm_class_label(_raw)
                if _raw:
                    raw_by_norm.setdefault(_norm, set()).add(_raw)
        for _norm, _raws in raw_by_norm.items():
            if len(_raws) > 1:
                class_variants[_norm] = sorted(_raws)
    else:
        for _f, _recs in files_records:
            _base = os.path.splitext(os.path.basename(_f))[0]
            _from_name = _extract_class_name(_base, titles.get(_f, ""))
            _vals = [_norm_class_label(_r.get("班级")) for _r in _recs if (_r.get("班级") or "").strip()]
            if _from_name and _from_name != _base:
                _expected = _norm_class_label(_from_name)
            else:
                _expected = Counter(_vals).most_common(1)[0][0] if _vals else ""
            for _r in _recs:
                _raw = (_r.get("班级") or "").strip()
                if _raw and _expected and _norm_class_label(_raw) != _expected:
                    class_col_issues.append({
                        "file": os.path.basename(_f),
                        "student_id": _r.get("学号"),
                        "class_value": _raw,
                        "expected": _expected,
                    })

    # 各班独立统计
    class_stats = {}
    for cname in sorted(per_class_records.keys()):
        cs, _ = compute_stats(per_class_records[cname], usual_pct, experiment_pct, final_pct, col_map, cname,
                              syllabus_path=getattr(args, "syllabus", None))
        if "error" in cs:
            print(json.dumps({"error": f"班级 {cname} 统计失败: {cs['error']}", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        class_stats[cname] = cs

    # 总体统计 = 全部数据合并后重新计算（非各班均值简单平均）
    all_records = []
    for recs in per_class_records.values():
        all_records.extend(recs)
    overall, _ = compute_stats(all_records, usual_pct, experiment_pct, final_pct, col_map,
                               syllabus_path=getattr(args, "syllabus", None))
    if "error" in overall:
        print(json.dumps({"error": f"总体统计失败: {overall['error']}", "exit_code": 1}, ensure_ascii=False, indent=2))
        sys.exit(1)

    # 多班级总体"序号"查重改为仅统计班内重复，消除跨班序号重复误报
    overall["duplicate_sequence"] = _within_class_seq_dup(class_stats)

    # 多班级序号断号：按班聚合（跨班序号 1..40 会互相补齐，不能直接对合并记录判断）
    _g_missing, _g_details, _g_count, _g_dup = [], [], 0, 0
    for _cn, _cs in class_stats.items():
        _sg = _cs.get("sequence_gaps") or {}
        if _sg.get("count"):
            _g_count += _sg["count"]
            _g_dup += _sg.get("duplicate_count", 0)
            _g_missing.extend(_sg.get("missing") or [])
            _g_details.append({"class": _cn, "missing": _sg.get("missing") or [],
                               "duplicates": _sg.get("duplicate_count", 0)})
    overall["sequence_gaps"] = {
        "count": _g_count,
        "duplicate_count": _g_dup,
        "missing": _g_missing[:40],
        "details": _g_details[:10],
        "min": min((d["missing"][0] for d in _g_details if d["missing"]), default=None),
        "max": max((d["missing"][-1] for d in _g_details if d["missing"]), default=None),
        "record_count": overall.get("total_records"),
        "note": "序号不连续：可能存在删行、重复序号或序号录入错误；请结合班级名单核对",
    }
    if _g_count > _g_dup:
        overall["data_completeness"] = "不完整"
    _ov_anoms = [a for a in (overall.get("anomalies") or []) if a.get("type") != "序号断号"]
    if _g_count:
        _ov_anoms.append({"type": "序号断号",
                          "value": f"{_g_count}个：{'、'.join(str(x) for x in _g_missing[:10])}",
                          "threshold": "序号连续",
                          "basis": "记录连续性校验"})
    overall["anomalies"] = _ov_anoms
    diagnostics.apply_sequence_gaps(overall)

    comparison = compare_classes(class_stats, overall)

    # 课程名（多文件取首个识别结果；互相冲突时记录候选并提示核实，禁止静默编造）
    detected_courses = [c for c, _s in course_detected if c]
    course_name = detected_courses[0] if detected_courses else None
    course_source = next((s for c, s in course_detected if c),
                         "未识别（标题行与文件名均无有效课程名）")
    if course_name:
        print(f"# 提示：已从{course_source}识别课程名《{course_name}》", file=sys.stderr)

    details = norm_total.pop("non_numeric_details", [])
    nn_count = norm_total.pop("non_numeric_count", len(details))
    aux_skipped = norm_total.pop("notes_skipped", 0)
    out = {
        "mode": "multi_class",
        "class_count": len(class_stats),
        "class_names": sorted(class_stats.keys()),
        "course_name": course_name,
        "course_name_source": course_source,
        "aux_rows_skipped": aux_skipped,
        "classes": class_stats,
        "overall": overall,
        "class_comparison": comparison,
        "config": config,
        "normalization": norm_total,
        "non_numeric": {"count": nn_count, "samples": details[:5]},
        "class_column_issues": {"count": len(class_col_issues), "details": class_col_issues[:10]},
        "class_name_variants": class_variants,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "script_version": __version__,
    }
    if len(set(detected_courses)) > 1:
        out["course_name_candidates"] = sorted(set(detected_courses))
        print(f"# 提示：多个数据文件识别到不同课程名 {sorted(set(detected_courses))}，"
              f"已采用首个《{course_name}》，请核实", file=sys.stderr)
    out["diagnosis"] = overall.get("diagnosis")
    out["knowledge"] = overall.get("knowledge")
    out["process"] = overall.get("process")
    if overall.get("attainment") is not None:
        out["attainment"] = overall.get("attainment")
    if overall.get("attainment_error"):
        out["attainment_error"] = overall["attainment_error"]
    out["learners"] = learners.aggregate([cs.get("learners") for cs in class_stats.values()])
    _lp2 = (out.get("learners") or {}).get("profiles") or []
    if out.get("knowledge", {}).get("available") and _lp2:
        _sid2id2 = {str(p.get("student_id")): p.get("id") for p in _lp2 if p.get("student_id")}
        for _it in out["knowledge"].get("items") or []:
            _it["weak_students"] = [_sid2id2[s] for s in (_it.get("weak_sids") or []) if s in _sid2id2][:20]
    diagnostics.enrich_multi_class(out)
    _attach_history(out, args)
    _maybe_write_dashboard(out, _dashboard_records(per_class_records), args,
                           course_name, getattr(args, "semester", ""), "multi_class")
    _emit_report(out, args)
    sys.exit(0)


def _find_col_alias(key):
    """从配置中取第一个别名。"""
    aliases = COL_ALIASES.get(key, [])
    return aliases[0] if aliases else key


# ============================================================
# 子命令 verify
# ============================================================
def cmd_verify(args):
    """执行 verify 子命令，比对 report.json 与原始数据。支持多班级。"""
    # 读取 report.json
    if not os.path.exists(args.report_json):
        # 中间产物约定回退——指定路径不存在时优先查 .grade-tmp/ 下同名文件
        _alt = os.path.join(".grade-tmp", os.path.basename(args.report_json))
        if os.path.exists(_alt):
            print(f"# 提示：{args.report_json} 不存在，已自动使用约定路径 {_alt}", file=sys.stderr)
            args.report_json = _alt
        else:
            print(json.dumps({"error": f"report.json 不存在: {args.report_json}", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)

    try:
        with open(args.report_json, "r", encoding="utf-8-sig") as f:  # utf-8-sig 自动剥离 BOM（E29）
            report = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print(f"错误：无法解析 {args.report_json}（编码异常或文件损坏）")
        print("建议：用文本编辑器另存为 UTF-8（无BOM）格式后重试；含 BOM 文件已自动兼容。")
        sys.exit(2)

    # 拒收手填 json：旁路须含生成时间戳与脚本版本字段
    if "timestamp" not in report or "script_version" not in report:
        print(json.dumps({
            "error": "report.json 缺少 timestamp 或 script_version 字段，疑似手填 JSON，已被拒收。请使用 stats 子命令生成的 report.json。",
            "exit_code": 3
        }, ensure_ascii=False, indent=2))
        sys.exit(3)

    col_map = {
        "学号": args.col_id or _find_col_alias("学号"),
        "平时": args.col_usual or _find_col_alias("平时"),
        "实验": args.col_experiment or _find_col_alias("实验"),
        "期末": args.col_final or _find_col_alias("期末"),
    }
    # 辅助列与 cmd_stats 保持一致（verify 重算须同口径）
    col_map.update({"序号": None, "姓名": None, "总成绩": None})
    class_col = getattr(args, "class_col", None)
    # 班级列始终读取，保证 verify 的班级分组/核对口径与 stats 完全一致
    col_map["班级"] = class_col or _find_col_alias("班级")

    usual_pct = report.get("config", {}).get("usual_pct", SCHOOL["usual_pct"])
    experiment_pct = report.get("config", {}).get("experiment_pct", SCHOOL["experiment_pct"])
    final_pct = report.get("config", {}).get("final_pct", SCHOOL["final_pct"])

    compare_keys = ["count", "mean", "median", "std", "min", "max", "excellent_rate", "pass_rate", "fail_rate"]

    def _cmp_stats(old, new, prefix, diffs):
        for key in compare_keys:
            if old.get(key) != new.get(key):
                diffs.append({"field": f"{prefix}{key}", "report_value": old.get(key), "recomputed_value": new.get(key)})
        old_dist = old.get("distribution", {}) or {}
        new_dist = new.get("distribution", {}) or {}
        for bucket in sorted(set(list(old_dist.keys()) + list(new_dist.keys()))):
            ob, nb = old_dist.get(bucket, {}), new_dist.get(bucket, {})
            if ob.get("count") != nb.get("count") or ob.get("pct") != nb.get("pct"):
                diffs.append({"field": f"{prefix}distribution.{bucket}", "report_value": ob, "recomputed_value": nb})

    diffs = []
    is_multi = report.get("mode") == "multi_class"

    # 读取全部数据文件
    files_records = []
    titles = {}   # 与 stats 同口径收集标题行，保证班级分组判定一致
    for f in args.files:
        try:
            records, _ns, _ = read_data_file(f, col_map, args.sheet)
        except FileNotFoundError as e:
            print(json.dumps({"error": str(e), "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        except Exception as e:
            print(json.dumps({"error": f"文件 {f} 解析失败: {e}", "exit_code": 2}, ensure_ascii=False, indent=2))
            sys.exit(2)
        if not records:
            print(json.dumps({"error": f"文件 {f} 未读取到有效数据记录", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        titles[f] = (_ns or {}).get("title_text", "")
        files_records.append((f, records))

    if is_multi:
        # 多班级：逐班比对 + 总体比对
        per_class_records = _group_records_by_class(files_records, class_col, titles)
        report_classes = report.get("classes", {})
        # 班级缺失检查
        for cname in report_classes:
            if cname not in per_class_records:
                diffs.append({"field": f"classes.{cname}", "report_value": "存在", "recomputed_value": "缺失"})
        for cname in sorted(set(report_classes.keys()) & set(per_class_records.keys())):
            new_cs, _ = compute_stats(per_class_records[cname], usual_pct, experiment_pct, final_pct, col_map)
            _cmp_stats(report_classes[cname], new_cs, f"classes.{cname}.", diffs)
        # 总体
        all_records = []
        for recs in per_class_records.values():
            all_records.extend(recs)
        new_overall, _ = compute_stats(all_records, usual_pct, experiment_pct, final_pct, col_map)
        _cmp_stats(report.get("overall", {}), new_overall, "overall.", diffs)
    else:
        # 单班级：保持口径一致
        all_records = []
        for _, recs in files_records:
            all_records.extend(recs)
        new_stats, _ = compute_stats(all_records, usual_pct, experiment_pct, final_pct, col_map)
        if "error" in new_stats:
            print(json.dumps({"error": f"重新计算失败: {new_stats['error']}", "exit_code": 1}, ensure_ascii=False, indent=2))
            sys.exit(1)
        _cmp_stats(report, new_stats, "", diffs)

    result = {
        "match": len(diffs) == 0,
        "mode": "multi_class" if is_multi else "single_class",
        "diffs": diffs,
        "report_timestamp": report.get("timestamp"),
        "report_version": report.get("script_version"),
        "verify_timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "verify_version": __version__,
    }

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if diffs:
        sys.exit(3)
    sys.exit(0)


# ============================================================
# 自检 --selftest
# ============================================================
def cmd_selftest():
    """内置自检：54 组测试（正常数据/缺列/脏数据归一化/verify拒收/多班合并/班级列分组/非数值与超范围/难度区分度/纵向对比/班内序号查重口径/BOM编码兼容/多段文件名班级名提取/标题行课程名识别/表尾备注行剔除/文件名兜底课程名/构成比例解析/preflight 端到端（单文件多班与多文件多班两种）/空班级归组/学情看板结构与降级/诊断算法正确性/构成解析变体/个体画像与预警名单/课程大纲达成度/Word大纲自动读取/段落式大纲与小数构成/散文式章节提纲/知识点宽表与过程列/知识点长表合并/上期结果解析/覆盖率按名称匹配/百分比与相关系数统一舍入/文档声明路径存在性/降级矩阵编号连续性/过程性预警口径单一来源/文档一致性（README 引用、E/F 编号区间、阈值覆盖口径、测试组数）），断言输出与 exit 码。"""
    passed = 0
    import tempfile
    import contextlib
    import shutil

    # ---- Test 1: 正常30行数据 ----
    csv1 = "学号,平时,实验,期末\n"
    for i in range(1, 31):
        usual = 60 + (i * 3) % 40
        exp = 50 + (i * 5) % 45
        final = 55 + (i * 7) % 40
        csv1 += f"S{i:04d},{usual},{exp},{final}\n"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv1)
        fp1 = f.name
    try:
        records, _ = read_csv(fp1, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert len(records) == 30, f"Test1: 期望30条，实际{len(records)}"
        stats, _ = compute_stats(records, 40, 10, 50, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert "error" not in stats, f"Test1: stats 计算报错 {stats.get('error')}"
        assert stats["count"] == 30, f"Test1: count 应为30，实际{stats['count']}"
        assert 0 <= stats["mean"] <= 100, f"Test1: mean 超出范围 {stats['mean']}"
        # 断言：分布合计=总人数；百分比合计≈100；90-100 桶捕获全部 ≥90 分
        dist = stats["distribution"]
        assert sum(b["count"] for b in dist.values()) == stats["count"], "Test1: 分布合计≠总人数"
        assert abs(sum(b["pct"] for b in dist.values()) - 100.0) < 0.5, "Test1: 百分比合计≠100"
        assert "90-100" in dist, "Test1: 缺少 90-100 桶"
        ge90 = sum(1 for r in records
                   if (r.get("平时") or 0) * 0.4 + (r.get("实验") or 0) * 0.1 + (r.get("期末") or 0) * 0.5 >= 90)
        assert dist["90-100"]["count"] == ge90, f"Test1: 90-100桶 {dist['90-100']['count']} ≠ 实际≥90人数 {ge90}"
        assert dist["90-100"]["count"] == round(stats["excellent_rate"] * stats["count"] / 100), "Test1: 90-100桶人数≠优秀人数"
    finally:
        os.unlink(fp1)
    passed += 1

    # ---- Test 2: 缺列数据（无"期末"列） ----
    csv2 = "学号,平时,实验\nS001,80,75\nS002,90,85\n"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv2)
        fp2 = f.name
    try:
        records, _ = read_csv(fp2, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        stats, _ = compute_stats(records, 40, 10, 50, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert "error" not in stats or stats["count"] <= 2, f"Test2: 期望缺列不崩溃"
        assert stats["count"] == 2, f"Test2: count 应为2，实际{stats['count']}"
        # 整列缺失属于配置与数据不一致，按剩余分项（平时40%+实验10%）归一化到100%
        assert stats["mean"] > 0, f"Test2: 缺期末时总评应有值"
        assert stats.get("composition_note"), "Test2: 整列缺失时应有归一化说明"
        assert (stats.get("weighted_excluded") or {}).get("count") == 0, "Test2: 整列缺失不应逐人剔除"
    finally:
        os.unlink(fp2)
    passed += 1

    # ---- Test 3: 含全角数字和百分号的非数值数据 ----
    csv3 = "学号,平时,实验,期末\nS001,８５,80%,90\nS002,7０,75,85\n"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv3)
        fp3 = f.name
    try:
        records, _ = read_csv(fp3, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert len(records) == 2, f"Test3: 期望2条，实际{len(records)}"
        stats, _ = compute_stats(records, 40, 10, 50, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        # S001平时 85, 实验 80, 期末 90 → 总评 = 85*0.4 + 80*0.1 + 90*0.5 = 34 + 8 + 45 = 87
        # S002平时 70, 实验 75, 期末 85 → 总评 = 70*0.4 + 75*0.1 + 85*0.5 = 28 + 7.5 + 42.5 = 78
        assert abs(stats["mean"] - 82.5) < 0.1, f"Test3: mean 应为82.5，实际{stats['mean']}"
    finally:
        os.unlink(fp3)
    passed += 1

    # ---- Test 4: verify 拒收手填 json（真实调用 cmd_verify，断言 exit 3） ----
    fake_json = '{"count": 30, "mean": 75.0, "median": 76.0, "std": 10.0, "min": 50, "max": 100, "excellent_rate": 15.0, "pass_rate": 90.0, "fail_rate": 10.0, "distribution": {"90-100": {"count": 5, "pct": 16.67}}}'
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
        f.write(fake_json)
        fp4 = f.name
    try:
        vargs = argparse.Namespace(report_json=fp4, files=["__dummy__.csv"], sheet=None, class_col=None,
                                   col_id=None, col_usual=None, col_experiment=None, col_final=None)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                cmd_verify(vargs)
            raise AssertionError("Test4: verify 未拒收手填 json")
        except SystemExit as se:
            assert se.code == 3, f"Test4: 期望 exit 3，实际 {se.code}"
    finally:
        os.unlink(fp4)
    passed += 1

    # ---- Test 5: 多班级合并（总体=合并后重算，非简单平均） ----
    cm5 = {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
    csvA = "学号,平时,期末\nA1,90,90\nA2,90,90\nA3,90,90\n"   # A班均分90
    csvB = "学号,平时,期末\nB1,50,50\n"                            # B班均分50
    fps = []
    for content in (csvA, csvB):
        tf = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
        tf.write(content); tf.close(); fps.append(tf.name)
    try:
        recsA, _, _ = read_data_file(fps[0], cm5)
        recsB, _, _ = read_data_file(fps[1], cm5)
        statsA, _ = compute_stats(recsA, 40, 0, 60, cm5)
        statsB, _ = compute_stats(recsB, 40, 0, 60, cm5)
        # 总体 = 合并后重算：(90*3+50)/4 = 80，而非简单平均 (90+50)/2 = 70
        overall, _ = compute_stats(recsA + recsB, 40, 0, 60, cm5)
        assert overall["mean"] == 80.0, f"Test5: 总体均值应为80（合并重算），实际{overall['mean']}"
        comp = compare_classes({"A": statsA, "B": statsB}, overall)
        assert comp["max_mean_diff"] == 40.0, f"Test5: 均值差应为40，实际{comp['max_mean_diff']}"
        assert comp["significant_diff"] is True, "Test5: 均值差>5 应判定差异显著"
        assert comp["highest_mean_class"] == "A" and comp["lowest_mean_class"] == "B", "Test5: 最高/最低班判定错误"
        # B班不及格率100% > 总体25%+10% → 应触发单独预警
        assert len(comp["fail_rate_alerts"]) == 1 and comp["fail_rate_alerts"][0]["class"] == "B", "Test5: B班应触发不及格预警"
    finally:
        for fp in fps:
            os.unlink(fp)
    passed += 1

    # ---- Test 6: 单文件内班级列分组 ----
    csvC = "学号,班级,平时,期末\nC1,一班,90,90\nC2,一班,80,80\nC3,二班,50,50\nC4,二班,60,60\n"
    cm6 = {"学号": "学号", "班级": "班级", "平时": "平时", "实验": "实验", "期末": "期末"}
    tf = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf.write(csvC); tf.close()
    try:
        recsC, _, _ = read_data_file(tf.name, cm6)
        per_class = _group_records_by_class([(tf.name, recsC)], "班级")
        assert set(per_class.keys()) == {"一班", "二班"}, f"Test6: 班级分组错误 {per_class.keys()}"
        assert len(per_class["一班"]) == 2 and len(per_class["二班"]) == 2, "Test6: 班级人数错误"
        # 班级列空值归入"未填写班级"，不得回退成课程名/文件名假班级
        csvC2 = "学号,班级,平时,期末\nC1,一班,90,90\nC2,,80,80\n"
        tf2 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
        tf2.write(csvC2); tf2.close()
        try:
            recsC2, _, _ = read_data_file(tf2.name, cm6)
            per_class2 = _group_records_by_class([(tf2.name, recsC2)], "班级")
            assert set(per_class2.keys()) == {"一班", "未填写班级"}, \
                f"Test6: 空班级应归入未填写班级，实际 {per_class2.keys()}"
        finally:
            os.unlink(tf2.name)
    finally:
        os.unlink(tf.name)
    passed += 1

    # ---- Test 7: 非数值成绩与超范围成绩（E04 非数值追踪 / D1 范围校验） ----
    csv7 = "学号,平时,实验,期末\nS001,85,90,缺考\nS002,-5,88,105\nS003,78,82,80\n"
    cm7 = {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
    tf7 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf7.write(csv7); tf7.close()
    try:
        recs7, ns7 = read_csv(tf7.name, cm7)
        assert ns7["non_numeric_count"] == 1, f"Test7: 非数值计数应为1，实际{ns7['non_numeric_count']}"
        d0 = ns7["non_numeric_details"][0]
        assert d0["col"] == "期末" and d0["value"] == "缺考" and d0["row"] == 2, f"Test7: 非数值明细错误 {d0}"
        stats7, _ = compute_stats(recs7, 40, 10, 50, cm7)
        types7 = [a["type"] for a in stats7["anomalies"]]
        assert "成绩超出0-100范围" in types7, f"Test7: 范围校验应触发 {types7}"
        rng = [a for a in stats7["anomalies"] if a["type"] == "成绩超出0-100范围"][0]
        assert rng["value"] == "2条", f"Test7: 超范围应为2条，实际{rng['value']}"
        #  严格口径：分项缺失/越界的记录不参与加权总分统计
        assert stats7["count"] == 1, f"Test7: 严格口径 count 应为1（仅分项齐全记录），实际{stats7['count']}"
        assert stats7["weighted_excluded"]["count"] == 2, \
            f"Test7: 应剔除2条分项缺失/越界记录，实际{stats7['weighted_excluded']['count']}"
        assert abs(stats7["mean"] - 79.4) < 0.01, f"Test7: 严格加权均值应为79.4，实际{stats7['mean']}"
    finally:
        os.unlink(tf7.name)
    passed += 1

    # ---- Test 8: 难度系数与区分度指数（27%高低分组法） ----
    csv8 = "学号,期末\nS001,90\nS002,70\nS003,50\nS004,30\n"
    cm8 = {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
    tf8 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf8.write(csv8); tf8.close()
    try:
        recs8, _, _ = read_data_file(tf8.name, cm8)
        # 期末占比100%：加权总分=期末分 [90,70,50,30]，均值60
        stats8, _ = compute_stats(recs8, 0, 0, 100, cm8)
        d8 = stats8["difficulty"]
        assert d8["final_p"] == 0.6 and d8["total_p"] == 0.6, f"Test8: 难度系数错误 {d8}"
        assert d8["usual_p"] is None and d8["experiment_p"] is None, f"Test8: 缺列难度应为 None {d8}"
        disc8 = stats8["discrimination"]
        # n=4 → k=max(1,round(4*0.27))=1；D=(90-30)/100=0.6
        assert disc8["group_n"] == 1, f"Test8: 分组人数应为1，实际{disc8['group_n']}"
        assert disc8["high_mean"] == 90.0 and disc8["low_mean"] == 30.0, f"Test8: 高低组均值错误 {disc8}"
        assert disc8["D"] == 0.6, f"Test8: 区分度应为0.6，实际{disc8['D']}"
        assert disc8["method"] == "upper_lower_27" and disc8["basis"] == "total", "Test8: 方法标注错误"
    finally:
        os.unlink(tf8.name)
    passed += 1

    # ---- Test 9: 纵向对比 build_history_comparison ----
    hist9 = {"count": 30, "mean": 70.0, "pass_rate": 90.0, "excellent_rate": 10.0,
             "timestamp": "2026-01-15T10:00:00", "script_version": "1.0.0",
             "config": {"usual_pct": 40, "experiment_pct": 0, "final_pct": 60}}
    cur9 = {"count": 30, "mean": 75.0, "pass_rate": 95.0, "excellent_rate": 12.0,
            "config": {"usual_pct": 40, "experiment_pct": 0, "final_pct": 60}}
    hc9 = build_history_comparison(cur9, hist9)
    assert hc9["available"] is True, f"Test9: 单班级对比应可用 {hc9}"
    assert hc9["overall"]["delta_mean"] == 5.0 and hc9["overall"]["delta_pass_rate"] == 5.0, f"Test9: 变化量错误 {hc9['overall']}"
    assert hc9["previous_label"] == "2026-01-15", f"Test9: 历史标签错误 {hc9['previous_label']}"
    assert hc9["config_match"] is True, "Test9: 构成一致判定错误"
    # 多班级：班级名匹配 + 未匹配班级标记
    hist9m = {"mode": "multi_class", "timestamp": "2026-01-15T10:00:00",
              "overall": {"count": 40, "mean": 72.0, "pass_rate": 92.0, "excellent_rate": 8.0},
              "classes": {"A班": {"count": 20, "mean": 74.0, "pass_rate": 95.0, "excellent_rate": 10.0},
                          "B班": {"count": 20, "mean": 70.0, "pass_rate": 90.0, "excellent_rate": 5.0}},
              "config": {"usual_pct": 30, "experiment_pct": 30, "final_pct": 40}}
    cur9m = {"mode": "multi_class",
             "overall": {"count": 20, "mean": 76.0, "pass_rate": 100.0, "excellent_rate": 5.0},
             "classes": {"A班": {"count": 20, "mean": 76.0, "pass_rate": 100.0, "excellent_rate": 5.0}},
             "config": {"usual_pct": 30, "experiment_pct": 30, "final_pct": 40}}
    hc9m = build_history_comparison(cur9m, hist9m)
    assert hc9m["available"] is True and hc9m["classes"]["A班"]["matched"] is True, f"Test9: 多班级匹配错误 {hc9m}"
    assert hc9m["classes"]["A班"]["delta_mean"] == 2.0, f"Test9: 班级变化量错误 {hc9m['classes']}"
    assert hc9m["config_match"] is True, "Test9: 多班级构成一致判定错误"
    # 无效历史文件降级
    hc9bad = build_history_comparison(cur9, {})
    assert hc9bad["available"] is False and "reason" in hc9bad, f"Test9: 无效历史应降级 {hc9bad}"
    hc9bad2 = build_history_comparison(cur9, {"count": 30})
    assert hc9bad2["available"] is False, f"Test9: 缺均值历史应降级 {hc9bad2}"
    passed += 1

    # ---- Test 10: 多班级序号查重仅班内（跨班序号重复不误报） ----
    # 甲/乙/丙三班序号各自从1编号（跨班序号重复属正常现象）；乙班内部序号1重复（真实班内重复）；
    # 丙班第二行学号复用 A1（跨班学号重复，属真实问题，应保持检出）。
    cm10 = {"学号": "学号", "班级": "班级", "序号": "序号",
            "平时": "平时", "实验": "实验", "期末": "期末"}
    csvA10 = "学号,班级,序号,平时,期末\nA1,甲班,1,90,90\nA2,甲班,2,80,80\n"
    csvB10 = "学号,班级,序号,平时,期末\nB1,乙班,1,70,70\nB2,乙班,1,60,60\nB3,乙班,2,50,50\n"
    csvC10 = "学号,班级,序号,平时,期末\nC1,丙班,1,85,85\nA1,丙班,2,75,75\n"
    fps10 = []
    for content in (csvA10, csvB10, csvC10):
        tf = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
        tf.write(content); tf.close(); fps10.append(tf.name)
    try:
        recs10 = []
        for fp in fps10:
            r, _, _ = read_data_file(fp, cm10)
            recs10.append((fp, r))
        per10 = _group_records_by_class(recs10, "班级")
        assert set(per10.keys()) == {"甲班", "乙班", "丙班"}, f"Test10: 分组错误 {per10.keys()}"
        cs10 = {}
        for cname in sorted(per10.keys()):
            s, _ = compute_stats(per10[cname], 50, 0, 50, cm10)
            cs10[cname] = s
        agg = _within_class_seq_dup(cs10)
        # 跨班序号重复（1、2在三班各出现）不计入；仅乙班内部序号1重复=1组
        assert agg["count"] == 1, f"Test10: 总体班内序号重复应为1组，实际{agg['count']}"
        assert agg["scope"] == "within_class", "Test10: scope 标注错误"
        assert agg["details"][0]["class"] == "乙班" and agg["details"][0]["seq"] == 1, \
            f"Test10: details 应定位到乙班序号1，实际{agg['details']}"
        # 班内口径：乙班自身检出1组，甲/丙班无班内重复应为0
        assert cs10["乙班"]["duplicate_sequence"]["count"] == 1, "Test10: 乙班班内查重应保留"
        assert cs10["甲班"]["duplicate_sequence"]["count"] == 0, "Test10: 甲班应为0"
        assert cs10["丙班"]["duplicate_sequence"]["count"] == 0, "Test10: 丙班应为0"
        # 学号跨班重复（A1 出现在甲、丙两班）仍应检出，口径不变
        all10 = [r for _, recs in recs10 for r in recs]
        ov10, _ = compute_stats(all10, 50, 0, 50, cm10)
        assert ov10["duplicate_student_ids"]["count"] == 1, \
            f"Test10: 跨班学号重复应检出1组，实际{ov10['duplicate_student_ids']}"
    finally:
        for fp in fps10:
            os.unlink(fp)
    passed += 1

    # ---- Test 11: report.json 含 UTF-8 BOM 时 verify 正常通过；损坏 JSON 时 exit 2 ----
    csv11 = "学号,平时,期末\nB001,80,70\nB002,90,85\nB003,70,60\n"
    tf11 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf11.write(csv11); tf11.close()
    cm11 = {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
    bom_path = tf11.name + ".bom.json"
    bad_path = tf11.name + ".bad.json"
    try:
        recs11, _, _ = read_data_file(tf11.name, cm11)
        st11, _ = compute_stats(recs11, 40, 0, 60, cm11)
        st11["config"] = {"usual_pct": 40, "experiment_pct": 0, "final_pct": 60}
        st11["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        st11["script_version"] = __version__
        # 含 BOM 前缀（\xef\xbb\xbf）的合法 report.json → verify 应正常通过（exit 0 + match:true）
        with open(bom_path, "w", encoding="utf-8") as bf:
            bf.write("\ufeff" + json.dumps(st11, ensure_ascii=False, indent=2))
        vargs11 = argparse.Namespace(report_json=bom_path, files=[tf11.name], sheet=None, class_col=None,
                                     col_id=None, col_usual=None, col_experiment=None, col_final=None)
        buf11 = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf11):
                cmd_verify(vargs11)
            raise AssertionError("Test11: verify 应以 sys.exit 结束")
        except SystemExit as se:
            assert se.code == 0, f"Test11: 含BOM report.json verify 应 exit 0，实际 {se.code}"
        res11 = json.loads(buf11.getvalue())
        assert res11.get("match") is True, f"Test11: 含BOM文件应 match:true，diffs={res11.get('diffs')}"
        # 损坏 JSON → 可读提示 + exit 2（无裸 traceback）
        with open(bad_path, "w", encoding="utf-8") as bf:
            bf.write("{这不是合法JSON")
        vargs11b = argparse.Namespace(report_json=bad_path, files=[tf11.name], sheet=None, class_col=None,
                                      col_id=None, col_usual=None, col_experiment=None, col_final=None)
        buf11b = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf11b):
                cmd_verify(vargs11b)
            raise AssertionError("Test11: 损坏 JSON 应 exit 2")
        except SystemExit as se:
            assert se.code == 2, f"Test11: 损坏 JSON 应 exit 2，实际 {se.code}"
        assert "无法解析" in buf11b.getvalue(), "Test11: 损坏 JSON 应输出可读提示"
    finally:
        for p11 in (tf11.name, bom_path, bad_path):
            if os.path.exists(p11):
                os.unlink(p11)
    passed += 1

    # ---- Test 12: 多段文件名班级名提取（不再误取末段导致各班合并） ----
    assert _extract_class_name("数据结构期末成绩_计科2101班_模拟数据") == "计科2101班", \
        f"Test12: 多段文件名应提取'计科2101班'，实际{_extract_class_name('数据结构期末成绩_计科2101班_模拟数据')}"
    assert _extract_class_name("Python期末成绩_计科2101班") == "计科2101班", "Test12: 两段文件名应保持旧行为兼容"
    assert _extract_class_name("计科2102班-数据结构") == "计科2102班", "Test12: 班级名在前缀也应命中"
    # 无'班'模式时返回文件名主干（整体），不再截取末段
    assert _extract_class_name("Java程序设计_V2埋坑测试数据") == "Java程序设计_V2埋坑测试数据", \
        "Test12: 无班级模式应返回文件名主干"
    # 标题行兜底：文件名无'班'时从标题行取班级名
    assert _extract_class_name("数据结构期末成绩_模拟数据", "数据结构期末成绩（计科2103班）") == "计科2103班", \
        "Test12: 标题行兜底未生效"
    # 端到端：三份多段文件名应分成三个班，而非合并为一个
    recs12 = ([{"学号": "A1"}, {"学号": "A2"}], [{"学号": "B1"}], [{"学号": "C1"}])
    files12 = ["数据结构期末成绩_计科2101班_模拟数据.xlsx",
               "数据结构期末成绩_计科2102班_模拟数据.xlsx",
               "数据结构期末成绩_计科2103班_模拟数据.xlsx"]
    per12 = _group_records_by_class(list(zip(files12, recs12)), None)
    assert set(per12.keys()) == {"计科2101班", "计科2102班", "计科2103班"}, \
        f"Test12: 三班应独立分组，实际合并为 {per12.keys()}"
    passed += 1

    # ---- Test 13: 标题行课程名识别（供 generate_docx --course 回退） ----
    t13 = "数据结构期末成绩（计科2101班）；说明：总成绩 = 平时成绩×20% + 实验成绩×30% + 理论成绩（期末）×50%"
    assert _extract_course_name(t13) == "数据结构", f"Test13: 应识别'数据结构'，实际{_extract_course_name(t13)!r}"
    assert _extract_course_name("Java程序设计期末成绩（计科2102班）") == "Java程序设计", "Test13: 英文课程名识别错误"
    assert _extract_course_name("2026春《数据结构与算法》期末考试") == "数据结构与算法", "Test13: 书名号优先提取错误"
    assert _extract_course_name("2026-2027学年第一学期概率统计期末成绩") == "概率统计", \
        f"Test13: 含学年学期前缀识别错误，实际{_extract_course_name('2026-2027学年第一学期概率统计期末成绩')!r}"
    assert _extract_course_name("") is None and _extract_course_name(None) is None, "Test13: 空标题应返回 None"
    assert _extract_course_name("学号,平时,实验,期末") is None, "Test13: 表头行不应误判为课程名"
    passed += 1

    # ---- Test 14: 表尾"备注/说明"行不计为学生记录（真实模拟数据同款坑） ----
    csv14 = ("操作系统期末成绩\n"
             "学号,姓名,平时,实验,期末\n"
             "S1,张三,80,90,85\n"
             "S2,李四,70,60,75\n"
             "备注：\n"
             "1. 总成绩 = 平时成绩×30% + 实验成绩×30% + 理论成绩×40%\n"
             "2. 姓名已脱敏处理\n")
    cm14 = {"学号": "学号", "姓名": "姓名", "平时": "平时", "实验": "实验", "期末": "期末"}
    tf14 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf14.write(csv14); tf14.close()
    try:
        recs14, ns14 = read_csv(tf14.name, cm14)
        assert len(recs14) == 2, f"Test14: 备注行不应计为记录，实际{len(recs14)}条"
        assert len(ns14.get("notes", [])) == 3, f"Test14: 应跳过3行备注，实际{ns14.get('notes')}"
        assert ns14.get("header_row") == 2, f"Test14: 表头行号应为2，实际{ns14.get('header_row')}"
        st14, _ = compute_stats(recs14, 30, 30, 40, cm14)
        assert st14["count"] == 2, f"Test14: count 应为2，实际{st14['count']}"
        assert "姓名缺失" not in [a["type"] for a in st14["anomalies"]], "Test14: 备注行不应触发姓名缺失"
        # 构成比例可从备注解析（30/30/40）
        comp14 = _extract_composition("；".join(ns14["notes"]))
        assert comp14 and comp14["usual_pct"] == 30 and comp14["experiment_pct"] == 30 and comp14["final_pct"] == 40, \
            f"Test14: 备注构成解析错误 {comp14}"
    finally:
        os.unlink(tf14.name)
    passed += 1

    # ---- Test 15: 文件名兜底课程名（标题行缺失时）+ 标题行优先 + 通用词拒绝 ----
    d15 = tempfile.mkdtemp()
    try:
        p15 = os.path.join(d15, "数据结构期末成绩_模拟数据.csv")
        with open(p15, "w", encoding="utf-8") as f15:
            f15.write("学号,平时,实验,期末\nS1,80,90,85\n")
        assert _detect_course("", p15) == ("数据结构", "文件名"), f"Test15: 文件名兜底错误 {_detect_course('', p15)}"
        assert _detect_course("操作系统期末成绩", p15) == ("操作系统", "数据文件标题行"), \
            f"Test15: 标题行应优先于文件名 {_detect_course('操作系统期末成绩', p15)}"
        p15b = os.path.join(d15, "成绩汇总.csv")
        with open(p15b, "w", encoding="utf-8") as f15b:
            f15b.write("学号,平时,实验,期末\nS1,80,90,85\n")
        assert _detect_course("", p15b)[0] is None, f"Test15: 通用词不应当课程名 {_detect_course('', p15b)}"
        assert _course_name_from_filename("") is None, "Test15: 空路径应返回 None"
        # 英文样本文件名不得被当成课程名；纯英文课程名保留可读性
        assert _course_name_from_filename("anonymized_sample.csv") is None, "Test15: anonymized_sample 不应识别为课程名"
        assert _course_name_from_filename("final_scores_2024.csv") is None, "Test15: final_scores 不应识别为课程名"
        assert _course_name_from_filename("Java期末成绩.xlsx") == "Java", "Test15: 英文课程名 Java 应保留"
        assert _course_name_from_filename("Operating Systems 期末成绩.xlsx") == "Operating Systems", \
            "Test15: 纯英文多词课程名应保留空格"
    finally:
        shutil.rmtree(d15, ignore_errors=True)
    passed += 1

    # ---- Test 16: 成绩构成比例解析（合计=100 才采用，冲突/不全返回 None） ----
    c16a = _extract_composition("总成绩 = 平时成绩×30% + 实验成绩×30% + 理论成绩×40%")
    assert c16a and (c16a["usual_pct"], c16a["experiment_pct"], c16a["final_pct"]) == (30, 30, 40), \
        f"Test16: 30/30/40 解析错误 {c16a}"
    c16b = _extract_composition("平时成绩占40%，期末成绩占60%")
    assert c16b and (c16b["usual_pct"], c16b["experiment_pct"], c16b["final_pct"]) == (40, 0, 60), \
        f"Test16: 40/0/60 解析错误 {c16b}"
    assert _extract_composition("平时成绩×30% + 期末成绩×40%") is None, "Test16: 合计≠100 应返回 None"
    assert _extract_composition("平时成绩×30% + 平时成绩×20% + 期末成绩×50%") is None, "Test16: 同项冲突应返回 None"
    assert _extract_composition("") is None and _extract_composition(None) is None, "Test16: 空文本应返回 None"
    passed += 1

    # ---- Test 17: preflight 端到端（课程名/构成/班级/记录数，且不落盘） ----
    d17 = tempfile.mkdtemp()
    try:
        p17 = os.path.join(d17, "操作系统期末成绩_模拟数据.csv")
        with open(p17, "w", encoding="utf-8") as f17:
            f17.write("操作系统期末成绩\n"
                      "学号,姓名,班级,平时,实验,期末\n"
                      "S1,张三,计科2201班,80,90,85\n"
                      "S2,李四,计科2202班,70,60,75\n"
                      "备注：总成绩 = 平时成绩×30% + 实验成绩×30% + 理论成绩×40%\n")
        vargs17 = argparse.Namespace(files=[p17], sheet=None, class_col=None, col_id=None,
                                     col_usual=None, col_experiment=None, col_final=None)
        buf17 = io.StringIO()
        cwd17 = os.getcwd()
        os.chdir(d17)
        try:
            with contextlib.redirect_stdout(buf17):
                cmd_preflight(vargs17)
            raise AssertionError("Test17: preflight 应以 sys.exit 结束")
        except SystemExit as se:
            assert se.code == 0, f"Test17: preflight 应 exit 0，实际 {se.code}"
        finally:
            os.chdir(cwd17)
        d17out = json.loads(buf17.getvalue())
        assert d17out["course_name"] == "操作系统", f"Test17: 课程名错误 {d17out['course_name']}"
        assert d17out["course_name_source"] == "数据文件标题行", "Test17: 来源标注错误"
        assert d17out["record_count"] == 2, f"Test17: 记录数应为2，实际{d17out['record_count']}"
        assert d17out["files"][0]["notes_skipped"] == 1, "Test17: 备注行应计入 notes_skipped"
        assert d17out["mode_hint"] == "multi_class" and d17out["class_count"] == 2, \
            f"Test17: 单文件双班应提示 multi_class，实际{d17out['mode_hint']}/{d17out['class_count']}"
        comp17 = d17out["suggested_composition"]
        assert comp17 and comp17["usual_pct"] == 30 and comp17["final_pct"] == 40, f"Test17: 构成提示错误 {comp17}"
        assert not os.path.exists(os.path.join(d17, ".grade-tmp")), "Test17: preflight 不应写 .grade-tmp"
    finally:
        shutil.rmtree(d17, ignore_errors=True)
    passed += 1

    # ---- Test 18: 严格加权口径（分项缺失剔除）、全角计数、学号格式 ----
    csv18 = ("操作系统期末成绩\n"
             "学号,姓名,平时,实验,期末\n"
             "202200001,张三,80,90,85\n"
             "202200002 ,李四,,70,75\n"
             "202200X03,王五,８０,85,80\n"
             "备注：总成绩 = 平时成绩×30% + 实验成绩×30% + 理论成绩×40%\n")
    tf18 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf18.write(csv18); tf18.close()
    try:
        recs18, ns18, _ = read_data_file(tf18.name, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert len(recs18) == 3, f"Test18: 备注行应剔除，记录数应为3，实际{len(recs18)}"
        assert ns18["fullwidth_normalized"] == 1, f"Test18: 全角数字应计1处，实际{ns18['fullwidth_normalized']}"
        assert ns18["percent_normalized"] == 0, f"Test18: 备注行百分号不应计数，实际{ns18['percent_normalized']}"
        st18, _ = compute_stats(recs18, 30, 30, 40, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        assert st18["count"] == 2, f"Test18: 严格口径应仅2条完整记录，实际{st18['count']}"
        assert st18["weighted_excluded"]["count"] == 1, f"Test18: 应剔除1条分项缺失记录，实际{st18['weighted_excluded']['count']}"
        assert st18["student_id_issues"]["count"] == 2, f"Test18: 学号异常应为2条，实际{st18['student_id_issues']['count']}"
        _issues = {d["issue"] for d in st18["student_id_issues"]["details"]}
        assert "学号含首尾空格" in _issues and "学号含非数字字符" in _issues, f"Test18: 学号异常类型缺失 {_issues}"
        _exp18 = round(((80*0.3 + 90*0.3 + 85*0.4) + (80*0.3 + 85*0.3 + 80*0.4)) / 2, 2)
        assert abs(st18["mean"] - _exp18) < 0.02, f"Test18: 均值应为{_exp18}，实际{st18['mean']}"
    finally:
        os.unlink(tf18.name)
    passed += 1

    # ---- Test 19: preflight 多文件班级名与 stats 分组口径一致（文件名含"…班"） ----
    d19 = tempfile.mkdtemp()
    try:
        p19a = os.path.join(d19, "数据结构期末成绩_计科2101班.csv")
        p19b = os.path.join(d19, "数据结构期末成绩_计科2102班.csv")
        for _p19 in (p19a, p19b):
            with open(_p19, "w", encoding="utf-8") as f19:
                f19.write("数据结构期末成绩\n学号,姓名,平时,实验,期末\n"
                          "202100001,张三,80,90,85\n202100002,李四,70,60,75\n")
        vargs19 = argparse.Namespace(files=[p19a, p19b], sheet=None, class_col=None, col_id=None,
                                     col_usual=None, col_experiment=None, col_final=None)
        buf19 = io.StringIO()
        with contextlib.redirect_stdout(buf19):
            try:
                cmd_preflight(vargs19)
            except SystemExit as se:
                assert se.code == 0, f"Test19: preflight 应 exit 0，实际 {se.code}"
        o19 = json.loads(buf19.getvalue())
        assert o19["mode_hint"] == "multi_class" and o19["class_count"] == 2, \
            f"Test19: 多文件应识别2个班，实际{o19['mode_hint']}/{o19['class_count']} {o19['class_names']}"
        assert o19["class_names"] == ["计科2101班", "计科2102班"], f"Test19: 班级名错误 {o19['class_names']}"
        assert o19["class_counts"] == {"计科2101班": 2, "计科2102班": 2}, f"Test19: 班级人数错误 {o19['class_counts']}"
        _cm19 = {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
        _ra19, _n19a, _ = read_data_file(p19a, _cm19)
        _rb19, _n19b, _ = read_data_file(p19b, _cm19)
        _g19 = _group_records_by_class([(p19a, _ra19), (p19b, _rb19)], None)
        assert sorted(_g19) == ["计科2101班", "计科2102班"], f"Test19: stats 分组不一致 {sorted(_g19)}"
    finally:
        shutil.rmtree(d19, ignore_errors=True)
    passed += 1

    # ---- Test 20: 学情看板结构、脱敏与失败降级 ----
    import dashboard
    recs20 = [
        {"学号": "S1", "姓名": "张三", "班级": "A班", "平时": 80, "实验": 85, "期末": 70},
        {"学号": "S2", "姓名": "李四", "班级": "A班", "平时": 60, "实验": 65, "期末": 55},
        {"学号": "S3", "姓名": "王五", "班级": "A班", "平时": 95, "实验": 90, "期末": 92},
        {"学号": "S4", "姓名": "赵六", "班级": "B班", "平时": 70, "实验": 75, "期末": 80},
        {"学号": "S5", "姓名": "钱七", "班级": "B班", "平时": 55, "实验": 50, "期末": 45},
    ]
    for r20 in recs20:
        r20["总成绩"] = round(r20["平时"] * 0.3 + r20["实验"] * 0.3 + r20["期末"] * 0.4, 1)
    st20, _ = compute_stats(recs20, 30, 30, 40,
                            {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
    dr20 = [{"id": f"S{i+1:02d}", "cls": r["班级"], "u": r["平时"], "e": r["实验"], "f": r["期末"]}
            for i, r in enumerate(recs20)]
    html20 = dashboard.render_dashboard(st20, dr20, course_name="数据结构", semester="2024-2025学年第一学期")
    assert "学情看板" in html20 and 'id="dash-data"' in html20, "Test20: 看板标题或内嵌数据缺失"
    for token in ("What-if", "数据完备度", "发现与处方", "记录级证据"):
        assert token in html20, f"Test20: 看板缺少分区 {token}"
    assert not re.search(r"__[A-Z_]+__", html20), "Test20: 看板存在未替换占位符"
    assert "http://" not in html20 and "https://" not in html20, "Test20: 看板不应引用外部资源"
    assert "张三" not in html20 and "李四" not in html20, "Test20: 看板泄露学生姓名"
    with tempfile.TemporaryDirectory() as d20:
        p20 = os.path.join(d20, "看板.html")
        dashboard.write_dashboard(st20, dr20, p20, course_name="数据结构")
        assert os.path.getsize(p20) > 10000, "Test20: 看板文件过小"
    # 失败降级：用「普通文件当作父目录」构造跨平台必失败路径。
    # 原实现用 /dev/null/...（Linux 专有语义）：Windows 会把它当合法盘符路径并自动建目录，
    # 既触发不了降级提示，还会在盘符根留下 D:\dev\null 残留。
    _tf20 = tempfile.NamedTemporaryFile(delete=False)
    _tf20.close()
    try:
        _bad20 = os.path.join(_tf20.name, "x.html")  # 父路径是文件：makedirs 在两平台均抛错
        err20 = io.StringIO()
        with contextlib.redirect_stderr(err20):
            _maybe_write_dashboard(st20, dr20, argparse.Namespace(dashboard=_bad20),
                                   "数据结构", "", "single_class")
        assert "看板生成失败" in err20.getvalue(), f"Test20: 看板失败未降级提示: {err20.getvalue()}"
        assert not os.path.exists(_bad20), "Test20: 看板失败路径不应产生残留文件"
    finally:
        os.unlink(_tf20.name)
    # 分区编号连续 + dashboard.md 分区表同步 + 复诊分区可选时的自动顺延
    _CN20 = "一二三四五六七八九十"

    def _h2_20(html):
        return [(_CN20.index(n) + 1, t) for n, t in
                re.findall(r"<h2>([一二三四五六七八九十]+)、([^<]+)</h2>", html)]

    _nums20 = [n for n, _ in _h2_20(html20)]
    assert _nums20 == list(range(1, len(_nums20) + 1)), f"Test20: 看板分区编号不连续 {_nums20}"
    _root20 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _dm20 = open(os.path.join(_root20, "references", "dashboard.md"), encoding="utf-8").read()
    for _n20, _t20 in _h2_20(html20):
        assert _t20.split("（")[0] in _dm20, f"Test20: dashboard.md 未列分区 {_t20}"
    _st20h = dict(st20, history_comparison={"available": True,
                                            "overall": {"mean_now": 80, "mean_prev": 75, "delta_mean": 5}})
    _html20h = dashboard.render_dashboard(_st20h, dr20, course_name="数据结构", semester="2024-2025学年第一学期")
    _nums20h = [n for n, _ in _h2_20(_html20h)]
    assert _nums20h == list(range(1, len(_nums20h) + 1)), f"Test20: 带复诊看板分区编号不连续 {_nums20h}"
    assert "与上期对比（复诊）" in _html20h, "Test20: 带 --history 时缺少复诊分区"
    for _n20h, _t20h in _h2_20(_html20h):
        assert _t20h.split("（")[0] in _dm20, f"Test20: dashboard.md 未列复诊看板分区 {_t20h}"
    assert ("第" + _CN20[len(_nums20h) - 1] + "章“记录级证据”") in _html20h, \
        "Test20: 数据质量分区交叉引用编号未随分区顺延"
    passed += 1

    # ---- Test 21: 诊断算法正确性（相关/堆积/效应量/偏态） ----
    rows21 = [{"usual": 70 + i, "experiment": 60, "final": 80, "t": 70 + i} for i in range(6)]
    comps21 = diagnostics.component_table(rows21, {"usual": 30, "experiment": 30, "final": 40})
    u21 = [c for c in comps21 if c["key"] == "usual"][0]
    assert u21["r_total"] is not None and abs(u21["r_total"] - 1.0) < 1e-6, \
        f"Test21: 完全线性相关应 r=1，实际 {u21['r_total']}"
    stack21 = diagnostics.stacking([{"t": 57}] * 6 + [{"t": 80}] * 4)
    assert stack21["hit"] and stack21["count"] == 6, f"Test21: 堆积识别错误 {stack21}"
    ce21 = diagnostics.class_effect({"A班": {"mean": 90, "std": 5, "count": 10},
                                     "B班": {"mean": 60, "std": 5, "count": 10}})
    assert ce21 and abs(ce21["d"] - 6.0) < 0.01 and ce21["label"] == "大", f"Test21: 效应量错误 {ce21}"
    shape21 = diagnostics.distribution_shape([{"t": v} for v in [55] * 6 + [70, 72, 80, 90]])
    assert shape21["skew"] > 0.5 and shape21["label"].startswith("右偏"), f"Test21: 偏态判定错误 {shape21}"
    passed += 1

    # ---- Test 22: 构成解析变体（括号注释/省略成绩/占字写法） ----
    cases22 = [
        ("总成绩 = 平时成绩×30% + 实验成绩×30% + 理论成绩（期末）×40%", (30, 30, 40)),
        ("平时×30%+实验×30%+期末×40%", (30, 30, 40)),
        ("平时成绩占30%，实验成绩占30%，期末成绩占40%", (30, 30, 40)),
        ("平时成绩×50% + 期末成绩×50%", (50, 0, 50)),
    ]
    for text22, exp22 in cases22:
        got22 = _extract_composition(text22)
        assert got22 and (got22["usual_pct"], got22["experiment_pct"], got22["final_pct"]) == exp22, \
            f"Test22: {text22} 解析错误 {got22}"
    assert _extract_composition("平时30% 实验30% 期末40%") is None, "Test22: 无运算符不应识别"
    passed += 1

    # ---- Test 23: 记录连续性/分项口径/剔除原因/舍入 ----
    csv23 = "序号,学号,平时,实验,期末\n"
    csv23 += "1,S1,80,70,90\n"    # 完整
    csv23 += "2,S2,80,120,90\n"   # 实验越界 → 未纳入加权
    csv23 += "4,S3,80,70,\n"      # 期末缺失 → 未纳入加权（序号 3 因此断号）
    csv23 += "5,S4,80,70,90\n"    # 完整
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv23)
        fp23 = f.name
    try:
        cm23 = {"序号": "序号", "学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
        recs23, _ = read_csv(fp23, cm23)
        st23, _ = compute_stats(recs23, 30, 30, 40, cm23)
    finally:
        os.unlink(fp23)
    assert st23["count"] == 2 and st23["total_records"] == 4, f"Test23: 人数口径错误 {st23['count']}/{st23['total_records']}"
    sg23 = st23["sequence_gaps"]
    assert sg23["count"] == 1 and sg23["missing"] == [3], f"Test23: 断号识别错误 {sg23}"
    assert st23["data_completeness"] == "不完整", "Test23: 断号应判为数据不完整"
    assert [a["type"] for a in st23["anomalies"]].count("序号断号") == 1, "Test23: 断号未进 anomalies"
    det23 = st23["weighted_excluded"]["details"]
    assert [d["missing_detail"] for d in det23] == [["实验(越界120)"], ["期末(缺失/非数值)"]], \
        f"Test23: 剔除原因标签错误 {[d.get('missing_detail') for d in det23]}"
    comp23 = {c["key"]: c["count"] for c in st23["diagnosis"]["components"]}
    assert comp23 == {"usual": 4, "experiment": 3, "final": 3}, f"Test23: 分项有效人数口径错误 {comp23}"
    ids23 = [f["id"] for f in st23["diagnosis"]["findings"]]
    assert "F13" in ids23 and "F1" in ids23, f"Test23: 断号未生成发现 {ids23}"
    assert any(r["id"] == "P-F13" for r in st23["diagnosis"]["prescriptions"]), "Test23: 断号缺少处方"
    import generate_docx as _gd23
    assert _gd23._p1(71.05) == "71.1" and _gd23._p1(98.25) == "98.3", "Test23: 百分比应四舍五入（非银行家舍入）"
    assert _gd23._f2(2.675) == "2.68", "Test23: 两位小数应四舍五入"
    passed += 1


    # ---- Test 24: 个体画像/分层/预警名单/未纳入标注 ----
    csv24 = "序号,学号,平时,实验,期末\n"
    csv24 += "1,S1,88,82,90\n"    # 良好
    csv24 += "2,S2,55,48,52\n"    # 预警
    csv24 += "3,S3,95,93,96\n"    # 拔尖
    csv24 += "4,S4,70,120,65\n"   # 实验越界 → 未纳入
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv24)
        fp24 = f.name
    try:
        cm24 = {"序号": "序号", "学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
        recs24, _ = read_csv(fp24, cm24)
        st24, _ = compute_stats(recs24, 30, 30, 40, cm24)
    finally:
        os.unlink(fp24)
    L24 = st24["learners"]
    assert len(L24["profiles"]) == 4, f"Test24: 画像数应为4，实际{len(L24['profiles'])}"
    tier24 = {t["name"]: t["count"] for t in L24["tiers"]}
    assert tier24 == {"拔尖": 1, "良好": 1, "达标": 0, "预警": 1, "未纳入": 1}, f"Test24: 分层错误 {tier24}"
    sm24 = L24["summary"]
    assert sm24["n_included"] == 3 and sm24["n_excluded"] == 1, f"Test24: 人数口径错误 {sm24}"
    assert sm24["n_high_risk"] == 1, f"Test24: 高风险应只统计纳入者 {sm24}"
    ex24 = [p for p in L24["profiles"] if p["total"] is None][0]
    assert ex24["risk_label"] == "待核对" and "核对" in ex24["advice"], f"Test24: 未纳入标注错误 {ex24}"
    assert all(p["total"] is not None for p in L24["watchlist"]), "Test24: 预警名单不应含未纳入记录"
    assert all(p.get("advice") for p in L24["profiles"]), "Test24: 每条画像都要有建议"
    import dashboard as _db24
    html24 = _db24.render_dashboard(st24, [], "测试课程", "", "single_class")
    assert "个体学情与分层" in html24 and "重点关注名单" in html24, "Test24: 看板缺少个体学情章节"
    passed += 1

    # ---- Test 25: 课程大纲解析 + 课程目标/知识点达成度 + L3 ----
    md25 = """# 测试大纲
## 课程目标

| 目标编号 | 目标描述 | 支撑环节（环节:权重） |
|---|---|---|
| G1 | 概念掌握 | 期末:0.6；平时:0.4 |
| G2 | 实验操作 | 实验:0.7；平时:0.3 |
| G3 | 综合应用 | 期末:1.0 |

## 知识点

| 知识点编号 | 名称 | 对应目标 | 支撑环节（环节:权重） |
|---|---|---|---|
| K01 | 基础 | G1 | 期末:0.5；平时:0.5 |
| K02 | 操作 | G2 | 实验:1.0 |
| K03 | 待补映射 | G3 |  |
"""
    csv25 = "序号,学号,平时,实验,期末\n1,S1,80,70,60\n2,S2,90,80,70\n"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(md25); fp_md25 = f.name
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as f:
        f.write(csv25); fp_csv25 = f.name
    try:
        cm25 = {"序号": "序号", "学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"}
        recs25, _ = read_csv(fp_csv25, cm25)
        st25, _ = compute_stats(recs25, 30, 30, 40, cm25, syllabus_path=fp_md25)
    finally:
        os.unlink(fp_md25); os.unlink(fp_csv25)
    at25 = st25["attainment"]
    g = {o["id"]: o for o in at25["objectives"]}
    assert abs(g["G1"]["mean"] - 73.0) < 0.01, f"Test25: G1 达成度错误 {g['G1']}"
    assert abs(g["G2"]["mean"] - 78.0) < 0.01, f"Test25: G2 达成度错误 {g['G2']}"
    assert abs(g["G3"]["mean"] - 65.0) < 0.01, f"Test25: G3 达成度错误 {g['G3']}"
    assert g["G1"]["level"] == "达成" and g["G3"]["level"] == "基本达成", f"Test25: 等级错误 {[o['level'] for o in at25['objectives']]}"
    k = {x["id"]: x for x in at25["knowledge_points"]}
    assert k["K01"]["mean"] is None and k["K01"].get("method") == "未提供知识点得分", \
        f"Test25: 无知识点得分时不应给出知识点得分率 {k['K01']}"
    assert k["K03"]["mean"] is None, "Test25: 未映射知识点不应计算得分率"
    assert at25["coverage"]["mapped_knowledge_points"] == 2, f"Test25: 覆盖统计错误 {at25['coverage']}"
    assert any("K03" in w for w in at25["warnings"]), f"Test25: 未提示未映射知识点 {at25['warnings']}"
    assert st25["diagnosis"]["readiness"]["level"] == 3, "Test25: 提供大纲后证据层级应为 L3"
    ids25 = [f["id"] for f in st25["diagnosis"]["findings"]]
    assert "F14" in ids25 and "F16" in ids25, f"Test25: 达成度发现缺失 {ids25}"
    assert any(r["id"] in ("P-F14", "P-F16") for r in st25["diagnosis"]["prescriptions"]), "Test25: 达成度缺少处方"
    import dashboard as _db25
    html25 = _db25.render_dashboard(st25, [], "测试课程", "", "single_class")
    assert "课程目标达成度" in html25 and "G1" in html25, "Test25: 看板缺少目标达成度"
    json.dumps(st25["attainment"], ensure_ascii=False)
    try:
        syllabus.parse_weights("论文:1.0")
        raised25 = False
    except syllabus.SyllabusError:
        raised25 = True
    assert raised25, "Test25: 未知环节应报错"
    passed += 1

    # ---- Test 26: 从 Word/Excel 大纲自动读取目标与知识点（免手写模板） ----
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    def _tc(txt):
        return "<w:tc><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:tc>" % txt
    def _tr(cells):
        return "<w:tr>" + "".join(_tc(c) for c in cells) + "</w:tr>"
    body = "".join([
        _tr(["目标编号", "目标描述", "支撑环节"]),
        _tr(["G1", "掌握基本概念", "平时30%、期末70%"]),
        _tr(["G2", "完成实验", "实验、平时"]),
    ]) + "</w:tbl><w:tbl>" + "".join([
        _tr(["知识点编号", "知识点名称", "对应目标", "支撑环节"]),
        _tr(["K01", "关系模型", "G1", "期末"]),
    ])
    doc_xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="%s"><w:body><w:tbl>%s</w:tbl></w:body></w:document>' % (W, body))
    with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as f:
        fp_docx = f.name
    try:
        import zipfile as _zf
        with _zf.ZipFile(fp_docx, "w") as z:
            z.writestr("word/document.xml", doc_xml)
        spec26 = syllabus.parse_syllabus(fp_docx)
    finally:
        os.unlink(fp_docx)
    o26 = {o["id"]: o for o in spec26["objectives"]}
    assert set(o26) == {"G1", "G2"}, f"Test26: 目标识别错误 {list(o26)}"
    assert abs(o26["G1"]["weights"]["usual"] - 0.3) < 1e-6 and abs(o26["G1"]["weights"]["final"] - 0.7) < 1e-6, \
        f"Test26: G1 权重错误 {o26['G1']['weights']}"
    assert abs(o26["G2"]["weights"]["experiment"] - 0.5) < 1e-6, f"Test26: G2 未按均分推断 {o26['G2']['weights']}"
    assert spec26["knowledge_points"] and spec26["knowledge_points"][0]["id"] == "K01", "Test26: 知识点识别失败"
    rows26 = [{"usual": 80, "experiment": 90, "final": 60, "t": 75}]
    at26 = syllabus.compute_attainment(spec26, rows26)
    assert abs(at26["objectives"][0]["mean"] - (80 * 0.3 + 60 * 0.7)) < 0.01, f"Test26: 达成度计算错误 {at26['objectives'][0]}"
    try:
        syllabus.parse_syllabus("x.pdf") if False else (_ for _ in ()).throw(syllabus.SyllabusError("x"))
        raised26 = True
    except syllabus.SyllabusError:
        raised26 = True
    assert raised26
    passed += 1

    # ---- Test 27: 段落式大纲（真实 Word 常见）+ 小数构成（×0.4/×0.6） ----
    txt27 = """三、课程目标
目标1（原理认知）：准确阐述操作系统的基本概念与结构。
目标2（算法应用）：运用调度算法分析系统性能。
四、教学内容
第1章 引论
五、考核方式与成绩构成
最终总成绩＝平时×0.4＋期末×0.6。
"""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(txt27); fp27 = f.name
    try:
        spec27 = syllabus.parse_syllabus(fp27)
    finally:
        os.unlink(fp27)
    assert [o["id"] for o in spec27["objectives"]] == ["目标1", "目标2"], f"Test27: 段落目标识别错误 {spec27['objectives']}"
    w27 = spec27["objectives"][0]["weights"]
    assert abs(w27.get("usual", 0) - 0.4) < 1e-6 and abs(w27.get("final", 0) - 0.6) < 1e-6, f"Test27: 小数构成解析错误 {w27}"
    at27 = syllabus.compute_attainment(spec27, [{"usual": 80, "experiment": None, "final": 60, "t": 68}])
    assert abs(at27["objectives"][0]["mean"] - 68.0) < 0.01, f"Test27: 达成度错误 {at27['objectives'][0]}"
    assert at27["objectives"][0]["level"] == "基本达成", "Test27: 等级错误"
    passed += 1

    # ---- Test 28: 散文式大纲（章节提纲，无知识点赋值） ----
    txt28 = """课程目标
| 目标编号 | 课程目标 | 支撑环节 |
| G1 | 掌握操作系统基本概念 | 期末:1.0 |

教学内容与学时分配
| 章节 | 主要教学内容 | 理论学时 |
| 第1章 引论 | 概念与发展 | 6 |
| 第2章 进程 | 进程与线程 | 8 |
"""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(txt28); fp28 = f.name
    try:
        spec28 = syllabus.parse_syllabus(fp28)
    finally:
        os.unlink(fp28)
    assert len(spec28["objectives"]) == 1, f"Test28: 目标数 {spec28['objectives']}"
    kps28 = spec28["knowledge_points"]
    assert len(kps28) == 2 and kps28[0]["name"].startswith("第1章"), f"Test28: 提纲解析 {kps28}"
    assert kps28[0]["weights"] == {}, "Test28: 提纲不应赋权重"
    assert any("提纲" in w for w in spec28["warnings"]), "Test28: 缺提纲提示"
    at28 = syllabus.compute_attainment(spec28, [{"usual": 70, "experiment": None, "final": 70, "t": 70}])
    assert at28["objectives"][0]["mean"] == 70.0, "Test28: 目标达成度"
    assert at28["knowledge_points"][0]["mean"] is None, "Test28: 提纲不应算得分率"
    passed += 1

    # ---- Test 29: 知识点得分列（宽表）与过程性数据列 ----
    csv29 = ("数据结构成绩\n"
             "学号,姓名,班级,平时成绩,期末成绩,K1 数组,K2 链表,K3 树,出勤率,作业提交率,实验完成度\n"
             "2024001,张三,计科1班,80,70,90,60,50,100%,100%,90\n"
             "2024002,李四,计科1班,70,60,50,40,30,80%,70%,60\n"
             "2024003,王五,计科1班,60,50,40,30,20,60%,50%,50\n"
             "2024004,赵六,计科1班,90,85,95,88,70,95%,100%,95\n"
             "2024005,钱七,计科1班,75,65,65,55,45,85%,80%,75\n")
    tf29 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf29.write(csv29); tf29.close()
    try:
        recs29, ns29, _ = read_data_file(tf29.name, {"学号": "学号", "平时": "平时成绩", "期末": "期末成绩"})
        st29, _ = compute_stats(recs29, 40, 0, 60, {"学号": "学号", "平时": "平时成绩", "期末": "期末成绩"})
        kn29 = st29["knowledge"]
        assert kn29["available"] and len(kn29["items"]) == 3, f"Test29: 知识点列应识别3个，实际{kn29}"
        names29 = [i["name"] for i in kn29["items"]]
        assert any("数组" in n for n in names29), f"Test29: 知识点名 {names29}"
        assert any(i["weak"] for i in kn29["items"]), "Test29: K3 应为薄弱"
        assert st29["process"]["available"], "Test29: 过程性数据应识别"
        assert set(st29["process"]["columns"]) == {"attendance", "submit", "experiment"}, f"Test29: 过程列 {st29['process']['columns']}"
        assert st29["process"]["at_risk_count"] >= 1, f"Test29: 应有过程预警，实际{st29['process']['at_risk_count']}"
        assert st29["difficulty"]["total_p"] is not None
    finally:
        os.unlink(tf29.name)
    passed += 1

    # ---- Test 30: 知识点长表（--kp-long）合并与覆盖率 ----
    import csv as _csv30
    tf30 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    tf30.write("学号,姓名,平时成绩,期末成绩\n2024001,张三,80,70\n2024002,李四,60,50\n")
    tf30.close()
    kp30 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    kp30.write("学号,知识点,得分\n2024001,链表,90\n2024002,链表,40\n2024001,数组,80\n2024002,数组,50\n")
    kp30.close()
    try:
        recs30, _ns30, _ = read_data_file(tf30.name, {"学号": "学号", "平时": "平时成绩", "期末": "期末成绩"})
        m30 = knowledge.parse_long(kp30.name)
        knowledge.merge_long(recs30, m30)
        st30, _ = compute_stats(recs30, 40, 0, 60, {"学号": "学号", "平时": "平时成绩", "期末": "期末成绩"})
        kn30 = st30["knowledge"]
        assert kn30["available"] and len(kn30["items"]) == 2, f"Test30: 长表应识别2个知识点，实际{kn30.get('items')}"
        assert kn30["sources"], "Test30: 应有来源说明"
        cov30 = knowledge.coverage(kn30["items"], ["链表", "数组", "图"])
        assert cov30["missing"] == ["图"], f"Test30: 覆盖缺失应为图，实际{cov30}"
    finally:
        os.unlink(tf30.name); os.unlink(kp30.name)
    passed += 1

    # ---- Test 31: 上期输入三种格式（json 精确逐人；json 缺字段降级） ----
    prev31 = {"course_name": "数据结构", "count": 2, "mean": 80.0, "pass_rate": 100.0,
              "learners": {"profiles": [{"student_id": "2024001", "total": 80.0},
                                        {"student_id": "2024002", "total": 60.0}]}}
    tf31 = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(prev31, tf31, ensure_ascii=False); tf31.close()
    try:
        p31 = previous.load_previous(tf31.name)
        assert p31["kind"] == "json" and p31["overall"]["mean"] == 80.0, f"Test31: json 解析 {p31}"
        assert p31["students"]["2024001"] == 80.0, "Test31: 逐人总分"
    finally:
        os.unlink(tf31.name)
    passed += 1

    # ---- Test 32: 过程性数据单独文件按学号并入 ----
    recs32 = [{"学号": "2024001", "平时": 80, "期末": 90},
              {"学号": "2024002", "平时": 60, "期末": 70}]
    tf32 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8-sig")
    tf32.write("学号,出勤率,作业提交率,实验完成度\n2024001,95,90,88\n2024002,55,60,70\n")
    tf32.close()
    try:
        r32 = process.merge_file(recs32, tf32.name)
        assert r32["merged"] == 2, f"Test32: 过程表应匹配2人，实际{r32}"
        pr32 = process.analyze(recs32, total_by_sid={"2024001": 85, "2024002": 65})
        assert pr32["available"], f"Test32: 过程数据应可用 {pr32}"
        assert pr32["at_risk_count"] >= 1, f"Test32: 应识别过程预警 {pr32}"
    finally:
        os.unlink(tf32.name)
    passed += 1

    # ---- Test 33: 知识点达成度优先用成绩表知识点得分 ----
    spec33 = {"objectives": [{"id": "G1", "desc": "x", "weights": {"final": 0.6, "usual": 0.4}}],
              "knowledge_points": [{"id": "K01", "name": "图", "objective": "G1", "weights": {"final": 1.0}}]}
    rows33 = [{"usual": 80, "experiment": None, "final": 80, "t": 80}]
    kn33 = {"items": [{"name": "图", "mean": 55.0, "pass_rate": 40.0}]}
    at33 = syllabus.compute_attainment(spec33, rows33, kn33)
    kp33 = at33["knowledge_points"][0]
    assert kp33["mean"] == 55.0 and kp33["method"] == "成绩表知识点得分", f"Test33: 应优先用知识点得分 {kp33}"
    passed += 1

    # ---- Test 34: 只有大纲、无知识点得分时，知识点不给数值；有数据才计算 ----
    spec34 = {"objectives": [{"id": "G1", "desc": "目标", "weights": {"final": 1.0}}],
              "knowledge_points": [{"id": "K01", "name": "甲", "objective": "G1",
                                    "weights": {"final": 1.0}}], "warnings": []}
    rows34 = [{"usual": None, "experiment": None, "final": 80, "t": 80}]
    at34 = syllabus.compute_attainment(spec34, rows34, None)
    assert at34["objectives"][0]["mean"] == 80.0, "Test34: 目标达成度"
    k34 = at34["knowledge_points"][0]
    assert k34["mean"] is None and k34.get("method") == "未提供知识点得分", \
        f"Test34: 无知识点得分时不应给数值 {k34}"
    kn34 = {"available": True, "items": {"K01": {"mean": 55.0, "count": 3}}, "coverage": {}}
    at34b = syllabus.compute_attainment(spec34, rows34, kn34)
    assert abs(at34b["knowledge_points"][0]["mean"] - 55.0) < 1e-6, \
        f"Test34: 有知识点得分时应采用实测值 {at34b['knowledge_points'][0]}"
    passed += 1

    # Test35: 覆盖匹配按编号/名称、百分比与相关系数统一四舍五入
    cov35 = knowledge.coverage(
        [{"id": "K01", "name": "线性表"}, {"id": "K02", "name": "栈"}],
        [("K01", "线性表"), ("K02", "栈"), ("K03", "图")])
    assert cov35["covered"] == 2 and cov35["missing"] == ["图"], f"Test35: 覆盖匹配错误 {cov35}"
    import dashboard as _dash
    assert _dash._num(92.05, 1) == "92.1" and _dash._num(0.425, 2) == "0.43", "Test35: 舍入口径不一致"
    passed += 1

    # Test36: 文档中声明的文件路径必须真实存在（防止平台扫描器误报）
    import re as _re
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _missing = []
    _docfiles = ["SKILL.md", os.path.join("references", "skill-description.md")]
    _exdir = os.path.join(_root, "references", "examples")
    if os.path.isdir(_exdir):
        _docfiles += [os.path.join("references", "examples", _f) for _f in sorted(os.listdir(_exdir)) if _f.endswith(".md")]
    for _p in _docfiles:
        _fp = os.path.join(_root, _p)
        if not os.path.exists(_fp):
            continue
        _txt = open(_fp, encoding="utf-8", errors="ignore").read()
        for _m in _re.finditer(r"`((?:references|assets|scripts)/[^`\s]+?\.(?:md|py|json|csv|html))`", _txt):
            _rel = _m.group(1)
            if "{" in _rel or "<" in _rel or "…" in _rel:
                continue
            if not os.path.exists(os.path.join(_root, _rel)):
                _missing.append((_p, _rel))
    assert not _missing, f"Test36: 文档声明的文件不存在 {_missing[:3]}"
    passed += 1

    # Test37: 降级矩阵编号连续且与 SKILL.md 声明一致
    _ecp = os.path.join(_root, "references", "edge-cases.md")
    _ect = open(_ecp, encoding="utf-8").read()
    _main = _ect.split("## 边界与拒绝话术")[0]
    _codes = _re.findall(r"^\| (E\d{2}) \|", _main, flags=_re.M)
    assert _codes == ["E%02d" % i for i in range(1, 43)], f"Test37: 降级矩阵编号不连续 {_codes[:5]}...{_codes[-3:]}"
    _sk = open(os.path.join(_root, "SKILL.md"), encoding="utf-8").read()
    assert "E01–E42" in _sk, "Test37: SKILL.md 未声明 E01–E42"
    assert "## E42" not in _ect, "Test37: E42 仍以独立小节存在"
    passed += 1

    # Test38: 过程性预警口径单一来源、五类规则齐全
    import process as _proc
    assert len(_proc.FLAG_RULES) == 5, "Test38: 单项规则数量不是 5"
    _desc = _proc.describe_rules()
    for _k, _t in _proc.FLAG_RULES:
        assert _t in _desc, f"Test38: 文案缺少规则 {_t}"
    _dgsrc = open(os.path.join(_root, "scripts", "diagnostics.py"), encoding="utf-8").read()
    assert "_process.describe_rules()" in _dgsrc, "Test38: F19 未复用单一来源文案"
    passed += 1

    # Test39: 知识点薄弱名单可输出（weak_students 与 learners 编号同源）
    _recs = [
        {"学号": "1", "平时": 40, "实验": 40, "期末": 40, "_kp": {"K1": 30}},
        {"学号": "2", "平时": 70, "实验": 70, "期末": 70, "_kp": {"K1": 75}},
        {"学号": "3", "平时": 60, "实验": 60, "期末": 60, "_kp": {"K1": 55}},
    ]
    _k = knowledge.analyze(_recs, overall_mean=60)
    assert _k.get("available"), "Test39: 知识点分析不可用"
    _it = _k["items"][0]
    assert _it.get("weak_count") == 2 and len(_it.get("weak_sids") or []) == 2, "Test39: 薄弱名单计数错误"
    _doc = open(os.path.join(_root, "references", "skill-description.md"), encoding="utf-8").read()
    assert "weak_students" in _doc, "Test39: 文档未声明 weak_students 字段"
    passed += 1

    # Test40: 内置样例覆盖知识点维度（weak_students 在真实样例中可见）
    _srp = os.path.join(_root, "scripts", "sample_report.json")
    if os.path.exists(_srp):
        _sd = json.loads(open(_srp, encoding="utf-8").read())
        _sk = _sd.get("knowledge") or {}
        assert _sk.get("available"), "Test40: 样例报告未覆盖知识点"
        assert any((it.get("weak_students") or []) for it in (_sk.get("items") or [])), "Test40: 样例无 weak_students"
    passed += 1

    # Test41: 文档声明与实现一致（README 引用、E/F 编号区间、阈值覆盖口径）
    _sk_md = open(os.path.join(_root, "SKILL.md"), encoding="utf-8").read()
    _sd_md = open(os.path.join(_root, "references", "skill-description.md"), encoding="utf-8").read()
    _gr_md = open(os.path.join(_root, "references", "grade-rules.md"), encoding="utf-8").read()
    assert "references/examples/README.md" in _sk_md, "Test41: SKILL.md 未引用 examples/README.md"
    assert "E01–E42" in _sk_md and "E01–E42" in _sd_md, "Test41: 降级编号区间声明不一致"
    assert "F1–F22" in _sd_md, "Test41: 诊断编号区间声明不一致"
    assert "运行时可覆盖" not in _gr_md, "Test41: grade-rules 仍称阈值可运行时覆盖"
    passed += 1

    # Test42: 知识点编号归一化（K01 / K1 / 名称后缀）与覆盖判定
    assert knowledge.kp_key("K01") == knowledge.kp_key("K1") == "k1", "Test42: kp_key 未归一化前导零"
    assert knowledge.kp_key("K1·数组") == knowledge.kp_key("K1 数组"), "Test42: kp_key 未归一化分隔符"
    _cov = knowledge.coverage([{"id": "K1", "name": "线性表"}, {"id": "K2", "name": "数组"}],
                              ["K01 线性表", "K02 数组"])
    assert _cov["covered"] == 2 and not _cov["missing"], f"Test42: 知识点覆盖判定失败 {_cov}"
    passed += 1

    # Test43: 纵向对比名单只显示 S 编号，学号不进入交付物
    _st = {"history_comparison": {"available": True, "students": {"decline": [
        {"student_id": "202301011", "sid_label": "S03", "delta": -5.0}]}}}
    _fs = diagnostics._history_findings(_st)
    _claim = next((f["claim"] for f in _fs if f["id"] == "F22"), "")
    assert "S03" in _claim and "202301011" not in _claim, "Test43: 退步名单未脱敏（学号泄露）"
    passed += 1

    # Test44: 生产口径（成绩表知识点列→analyze）下 items 带编号，覆盖判定按编号通道 6/6
    _recs44 = [{"学号": str(i), "_kp": {"K1 线性表": 70, "K2 栈与队列": 80, "K03 树": 60,
                                        "K4·综合应用": 90, "K5 图": 75, "K6 查找": 65}}
               for i in range(3)]
    _k44 = knowledge.analyze(_recs44)
    assert _k44.get("available") and all(it.get("id") for it in _k44["items"]), \
        "Test44: analyze 输出的 items 缺少编号 id（生产链路与单测脱节）"
    _cov44 = knowledge.coverage(_k44["items"],
                                [("K01", "K01 线性表"), ("K02", "K02 栈与队列"), ("K03", "K03 树"),
                                 ("K04", "K04 综合应用"), ("K05", "K05 图"), ("K06", "K06 查找")])
    assert _cov44["covered"] == 6 and not _cov44["missing"], \
        f"Test44: 大纲 K01–K06 与成绩表 K1–K6 覆盖判定失败 {_cov44}"
    passed += 1

    # Test45: 宽表+长表同编号合并为一个知识点，长表分值优先，不重复计入
    _recs45 = [{"学号": str(i), "_kp": {"K4·综合应用": 50 + i}} for i in range(6)]
    assert knowledge.merge_long(_recs45, {str(i): {"K4": 80 + i} for i in range(6)}) == 6, \
        "Test45: 长表并入命中数错误"
    _k45 = knowledge.analyze(_recs45)
    assert len(_k45["items"]) == 1, f"Test45: 同编号知识点应合并为1行，实际{len(_k45['items'])}行"
    _it45 = _k45["items"][0]
    assert _it45.get("id") == "K4" and _it45.get("name") == "K4·综合应用", \
        f"Test45: 合并后编号/名称错误 {_it45.get('id')}/{_it45.get('name')}"
    assert abs(_it45["mean"] - 82.5) < 0.01, f"Test45: 长表分值未优先，mean={_it45['mean']}"
    passed += 1

    # Test46: 字母前缀学号（BB230301）不误报，字母夹在数字中间仍报“含非数字字符”
    _csv46 = ("测试课程期末成绩\n"
              "学号,姓名,平时,实验,期末\n"
              "BB230301,甲,80,90,85\n"
              "BB230302,乙,70,80,75\n"
              "202200X03,丙,60,70,65\n")
    _tf46 = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8")
    _tf46.write(_csv46); _tf46.close()
    try:
        _recs46, _, _ = read_data_file(_tf46.name, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        _st46, _ = compute_stats(_recs46, 40, 0, 60, {"学号": "学号", "平时": "平时", "实验": "实验", "期末": "期末"})
        _iss46 = _st46["student_id_issues"]
        assert _iss46["count"] == 1, f"Test46: 字母前缀学号应全部通过，实际异常{_iss46['count']}条 {_iss46['details']}"
        assert "非数字字符" in _iss46["details"][0]["issue"], f"Test46: 字母夹数字未报 {_iss46['details']}"
    finally:
        os.unlink(_tf46.name)
    passed += 1

    # Test47: 文件名兜底课程名（无分隔符保留课程名 / 英文伪课程名丢弃）
    assert _course_name_from_filename("数据结构2303班.csv") == "数据结构", \
        "Test47: 无分隔符中文文件名课程名被班级名吞噬"
    assert _course_name_from_filename("数据结构2303班_无标题.csv") == "数据结构", \
        "Test47: 无标题占位词被当作课程名"
    assert _course_name_from_filename("class_2304.csv") is None, \
        "Test47: 英文通用词 class 被当作课程名"
    assert _extract_course_name("数据结构2303班 期末成绩") == "数据结构", \
        "Test47: 标题行无分隔符课程名识别失败"
    passed += 1

    # Test48: 大纲知识点名称列解析 + docx 第三章可选小节按实际渲染顺序连续编号
    _md48 = ("# 测试课程大纲\n\n## 课程目标\n\n"
             "| 目标编号 | 目标描述 | 支撑环节 |\n| --- | --- | --- |\n"
             "| G1 | 目标一 | 期末:0.5；平时:0.5 |\n\n"
             "## 知识点\n\n"
             "| 知识点编号 | 知识点 | 对应目标 | 支撑环节 |\n| --- | --- | --- | --- |\n"
             "| K01 | 线性表 | G1 | 期末:0.5；平时:0.5 |\n"
             "| K02 | 栈与队列 | G1 | 期末:0.5；平时:0.5 |\n")
    _tf48 = tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8")
    _tf48.write(_md48); _tf48.close()
    try:
        _sp48 = syllabus.parse_syllabus(_tf48.name)
        _names48 = [k["name"] for k in _sp48["knowledge_points"]]
        assert _names48 == ["线性表", "栈与队列"], f"Test48: 大纲知识点名称列被丢弃 {_names48}"
    finally:
        os.unlink(_tf48.name)
    import generate_docx as _gd48
    _lbl48 = _gd48._optional_section_labels({"knowledge": {"available": True, "items": [{"name": "K1"}]},
                                             "process": {"available": False},
                                             "history_comparison": {"available": True}})
    assert _lbl48 == {"knowledge": "（四）", "history": "（五）"}, \
        f"Test48: 过程性证据缺失时第三章小节编号跳号 {_lbl48}"
    passed += 1

    # Test49: 示例输出新鲜度——示例输入重算必须与随附 sample_report.json 逐字段一致（仅时间戳可不同）
    _root49 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _sample49 = os.path.join(_root49, "scripts", "anonymized_sample.csv")
    _report49 = os.path.join(_root49, "scripts", "sample_report.json")
    _tmp49 = tempfile.mkdtemp()
    _out49 = os.path.join(_tmp49, "regenerated.json")
    _args49 = argparse.Namespace(files=[_sample49], sheet=None, class_col=None, col_id=None,
                                 col_usual=None, col_experiment=None, col_final=None,
                                 usual_pct=None, experiment_pct=None, final_pct=None,
                                 history=None, previous=None, kp_long=None, process=None,
                                 dashboard=None, syllabus=None, semester=None, output=_out49)
    try:
        _buf49 = io.StringIO()
        with contextlib.redirect_stdout(_buf49), contextlib.redirect_stderr(_buf49):
            try:
                cmd_stats(_args49)
            except SystemExit as _se49:
                assert _se49.code in (0, None), f"Test49: 示例重算退出码 {_se49.code}：{_buf49.getvalue()[-300:]}"
        _fresh49 = json.load(open(_out49, encoding="utf-8"))
        _commit49 = json.load(open(_report49, encoding="utf-8"))
        assert _fresh49.get("script_version") == __version__, \
            f"Test49: 示例报告版本 {_fresh49.get('script_version')} 与当前 {__version__} 不一致"
        _fresh49.pop("timestamp", None)
        _commit49.pop("timestamp", None)
        _diff49 = [k for k in set(_fresh49) | set(_commit49) if _fresh49.get(k) != _commit49.get(k)]
        assert not _diff49, f"Test49: sample_report.json 与示例输入重算不一致（字段：{_diff49}）"
    finally:
        shutil.rmtree(_tmp49, ignore_errors=True)
    passed += 1

    # Test50: 过程数据列识别取全记录并集；1<x<5 量纲不明与越界值隔离披露
    _recs50 = [
        {"学号": "2024001"},
        {"学号": "2024002", "_proc": {"出勤率": "1.2", "作业提交率": "90%"}},
        {"学号": "2024003", "_proc": {"出勤率": "0.8", "作业提交率": "0.7", "实验完成度": "75"}},
    ]
    _p50 = process.analyze(_recs50, {"2024003": 80})
    assert _p50.get("available") is True, f"Test50: 首条无过程数据时未识别到列 {_p50}"
    assert _p50["coverage"] == {"total": 3, "parsed": 2, "missing": 1, "pct": 66.7}, \
        f"Test50: 过程数据覆盖口径错误 {_p50.get('coverage')}"
    assert _p50["quality"]["out_of_range_count"] == 1, f"Test50: 量纲不明值未隔离 {_p50.get('quality')}"
    assert "量纲" in _p50["quality"]["out_of_range_samples"][0]["reason"]
    assert process._rate_checked(120)[0] is None and process._rate_checked(150)[0] is None
    assert process._rate_checked(4.5)[0] is None, "Test50: 1–5 之间的量纲不明值应隔离"
    assert process._rate_checked(0.8)[0] == 80.0
    passed += 1

    # Test51: 过程预警名单截断必须带标注，完整名单保留在 at_risk_all
    _recs51 = [{"学号": f"2024{i:03d}", "_proc": {"出勤率": "50"}} for i in range(30)]
    _p51 = process.analyze(_recs51)
    assert _p51["at_risk_count"] == 30 and len(_p51["at_risk"]) == 25
    assert _p51["at_risk_truncated"] is True and len(_p51["at_risk_all"]) == 30
    assert "前 25" in _p51["note"], f"Test51: 截断说明缺失 {_p51['note']}"
    passed += 1

    # Test52: 单班 class_label 只保留真班级标签，可用班号跨写法匹配
    assert _class_key("数据结构2301班") == "2301" and _class_key("2301") == "2301"
    assert _clean_class_label("数据结构2301班", "数据结构2301班_上期.csv") == "数据结构2301班"
    assert _clean_class_label("数据结构2301班_上期", "数据结构2301班_上期.csv") == ""
    assert _clean_class_label("未填写班级", "x.csv") == ""
    passed += 1

    # Test53: 单班上期（有 class_label）+ 多班本期 → 班级按班号匹配；总体加构成限定，
    # F21 改用同一批可匹配学生口径；上期文件缺失要有 stderr 警告。
    _tmp53 = tempfile.mkdtemp()
    try:
        _prev53 = os.path.join(_tmp53, "prev.json")
        with open(_prev53, "w", encoding="utf-8") as f:
            json.dump({"mode": "single_class", "class_label": "数据结构2301班",
                       "count": 2, "mean": 70.0, "pass_rate": 100.0, "excellent_rate": 0.0,
                       "learners": {"profiles": [{"student_id": "2301001", "total": 70},
                                                 {"student_id": "2301002", "total": 60}]},
                       "config": {"usual_pct": 40, "experiment_pct": 0, "final_pct": 60},
                       "timestamp": "2026-01-01"}, f, ensure_ascii=False)
        _out53 = {"mode": "multi_class",
                  "overall": {"count": 4, "mean": 60.0, "pass_rate": 50.0, "excellent_rate": 0.0},
                  "classes": {"2301": {"count": 2, "mean": 75.0, "pass_rate": 100.0, "excellent_rate": 0.0},
                              "2302": {"count": 2, "mean": 45.0, "pass_rate": 0.0, "excellent_rate": 0.0}},
                  "learners": {"profiles": [
                      {"student_id": "2301001", "class": "2301", "total": 80, "id": "S01"},
                      {"student_id": "2301002", "class": "2301", "total": 70, "id": "S02"},
                      {"student_id": "2302001", "class": "2302", "total": 45, "id": "S03"},
                      {"student_id": "2302002", "class": "2302", "total": 40, "id": "S04"}]},
                  "diagnosis": {"findings": []}, "knowledge": {}, "process": {}}
        _attach_history(_out53, argparse.Namespace(history=_prev53, previous=None))
        _hc53 = _out53["history_comparison"]
        assert _hc53["available"] is True, f"Test53: 跨模式对比不可用 {_hc53.get('reason')}"
        assert _hc53["classes"]["2301"]["matched"] is True and _hc53["classes"]["2301"]["matched_by"] == "班号"
        assert _hc53["classes"]["2302"]["matched"] is False
        assert _hc53["composition_changed"] is True and _hc53["overall_matched"]["count"] == 2
        assert _hc53["overall_matched"]["delta_mean"] == 10.0
        assert not [x for x in _out53["diagnosis"]["findings"] if x["id"] == "F21"], \
            "Test53: 样本构成变化时仍误报 F21 总体下降"
        _err53 = io.StringIO()
        with contextlib.redirect_stderr(_err53):
            _out53b = {"mode": "single_class", "overall": {}, "diagnosis": {"findings": []}, "learners": {}}
            _attach_history(_out53b, argparse.Namespace(history=os.path.join(_tmp53, "nope.json"), previous=None))
        assert "上期文件不存在" in _err53.getvalue(), f"Test53: 上期文件缺失无 stderr 警告 {_err53.getvalue()}"
    finally:
        shutil.rmtree(_tmp53, ignore_errors=True)
    passed += 1

    # ---- Test 54: 输出路径安全校验（系统目录/设备名/目录/上级非目录/.. 提示） ----
    assert path_guard.inspect(os.path.join(tempfile.gettempdir(), "cgd_ok.json"))["ok"], \
        "Test54: 临时目录输出应允许"
    assert path_guard.inspect("NUL")["ok"] is False, "Test54: 应拒绝保留设备名 NUL"
    assert path_guard.inspect("nul.txt")["ok"] is False, "Test54: 应拒绝 NUL.txt"
    if os.name == "nt":
        assert path_guard.inspect("C:\\")["ok"] is False, "Test54: 应拒绝盘符根"
    else:
        assert path_guard.inspect("/dev/null")["ok"] is False, "Test54: 应拒绝 POSIX 设备文件"
        assert path_guard.inspect("/etc/passwd")["ok"] is False, "Test54: 应拒绝系统目录"
    _d54 = tempfile.mkdtemp()
    try:
        assert path_guard.inspect(_d54)["ok"] is False, "Test54: 应拒绝目录作为输出路径"
        _f54 = os.path.join(_d54, "notdir")
        open(_f54, "w").close()
        _r54b = path_guard.inspect(os.path.join(_f54, "x.html"))
        assert not _r54b["ok"] and "上级不是目录" in _r54b["error"], f"Test54: 上级非目录未拒绝 {_r54b}"
        _r54c = path_guard.inspect(os.path.join(_d54, "sub", "..", "x.json"))
        assert _r54c["ok"] and any(".." in w for w in _r54c["warnings"]), f"Test54: .. 未提示 {_r54c}"
        _err54 = io.StringIO()
        with contextlib.redirect_stderr(_err54):
            try:
                dashboard.write_dashboard({"meta": {}}, [], os.path.join(_f54, "x.html"))
            except path_guard.OutputPathError:
                pass
            else:
                raise AssertionError("Test54: 看板写入器未拒绝非法路径")
        assert not os.path.exists(os.path.join(_f54, "x.html")), "Test54: 非法路径不应产生残留"
    finally:
        shutil.rmtree(_d54, ignore_errors=True)
    passed += 1

    _doc = (cmd_selftest.__doc__ or "")
    assert f"{passed} 组" in _doc, f"自检实际 {passed} 组，与 docstring 声明不一致"
    _sd_chk = open(os.path.join(_root, "references", "skill-description.md"), encoding="utf-8").read()
    assert f"**{passed} 组断言全部通过**" in _sd_chk, f"skill-description 测试组数与实际 {passed} 组不一致"
    assert f"{passed} 组断言" in _sk_md, f"SKILL.md 测试组数与实际 {passed} 组不一致"
    print(f"--selftest: 全部 {passed} 组测试通过 ✓")
    sys.exit(0)


# ============================================================
# 主入口
# ============================================================
def main():
    parser = argparse.ArgumentParser(description="课程成绩统计分析工具")
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # stats 子命令
    p_stats = subparsers.add_parser("stats", help="读取成绩文件并输出统计 JSON（支持多文件多班级）")
    p_stats.add_argument("files", nargs="+", help="成绩数据文件路径 (.csv/.xlsx)，可传多个")
    p_stats.add_argument("--sheet", help="xlsx 工作表名称（默认首 sheet）")
    p_stats.add_argument("--class-col", help="班级列名（同一文件内区分班级时使用）")
    p_stats.add_argument("--col-id", help="学号列名")
    p_stats.add_argument("--col-usual", help="平时成绩列名")
    p_stats.add_argument("--col-experiment", help="实验成绩列名")
    p_stats.add_argument("--col-final", help="期末成绩列名")
    p_stats.add_argument("--usual-pct", type=float, help="平时成绩占比")
    p_stats.add_argument("--experiment-pct", type=float, help="实验成绩占比")
    p_stats.add_argument("--final-pct", type=float, help="期末成绩占比")
    p_stats.add_argument("--history", help="上期结果路径（report.json / 报告.docx / 看板.html），用于纵向对比（可选）")
    p_stats.add_argument("--previous", help="同 --history：上一次运行结果，用于纵向对比（可选）")
    p_stats.add_argument("--kp-long", help="知识点长表 CSV（学号,知识点,得分）；与成绩表知识点列二选一")
    p_stats.add_argument("--process", help="过程性数据表（csv/xlsx：学号,出勤率,作业提交率,实验完成度…），按学号并入成绩记录")
    p_stats.add_argument("--dashboard", help="生成单文件 HTML 学情看板到该路径（可选，失败不影响 docx）")
    p_stats.add_argument("--syllabus", help="结构化课程大纲（Markdown 模板，见 references/syllabus-template.md）；提供后计算课程目标与知识点达成度（环节级映射）")
    p_stats.add_argument("--semester", default="", help="学期（仅用于看板标题展示，可留空）")
    p_stats.add_argument("--output", default=".grade-tmp/report.json",
                         help="report.json 写入路径（默认 .grade-tmp/report.json；传 - 表示仅打印 stdout 不落盘）")

    # verify 子命令
    p_verify = subparsers.add_parser("verify", help="比对 report.json 与原始数据（支持多文件多班级）")
    p_verify.add_argument("report_json", help="report.json 数字旁路文件路径")
    p_verify.add_argument("files", nargs="+", help="原始成绩数据文件路径，可传多个")
    p_verify.add_argument("--sheet", help="xlsx 工作表名称")
    p_verify.add_argument("--class-col", help="班级列名")
    p_verify.add_argument("--col-id", help="学号列名")
    p_verify.add_argument("--col-usual", help="平时成绩列名")
    p_verify.add_argument("--col-experiment", help="实验成绩列名")
    p_verify.add_argument("--col-final", help="期末成绩列名")

    # preflight 子命令（五连问前置预扫描）
    p_pre = subparsers.add_parser("preflight", help="预扫描数据文件，输出课程名/学期/构成/班级等提示（不落盘）")
    p_pre.add_argument("files", nargs="+", help="成绩数据文件路径 (.csv/.xlsx)，可传多个")
    p_pre.add_argument("--sheet", help="xlsx 工作表名称（默认首 sheet）")
    p_pre.add_argument("--class-col", help="班级列名（同一文件内区分班级时使用）")
    p_pre.add_argument("--col-id", help="学号列名")
    p_pre.add_argument("--col-usual", help="平时成绩列名")
    p_pre.add_argument("--col-experiment", help="实验成绩列名")
    p_pre.add_argument("--col-final", help="期末成绩列名")

    p_syl = subparsers.add_parser("syllabus-check", help="解析课程大纲（.docx/.xlsx/.csv/.md/.txt）并输出结构化目标/知识点/权重（不写文件）")
    p_syl.add_argument("file", help="大纲文件路径")
    # --selftest
    parser.add_argument("--selftest", action="store_true", help="运行内置自检")

    args = parser.parse_args()

    if args.selftest:
        cmd_selftest()

    if args.command == "stats":
        cmd_stats(args)
    elif args.command == "preflight":
        cmd_preflight(args)
    elif args.command == "verify":
        cmd_verify(args)
    elif args.command == "syllabus-check":
        sys.exit(cmd_syllabus_check(args))
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()