"""
syllabus.py —— 课程大纲（结构化）解析与课程目标/知识点达成度计算。

输入是与 skill 一起提供的 Markdown 模板（references/syllabus-template.md）：
    ## 课程目标
    | 目标编号 | 目标描述 | 支撑环节（环节:权重） |
    | G1 | ... | 期末:0.6；平时:0.4 |
    ## 知识点
    | 知识点编号 | 名称 | 对应目标 | 支撑环节（环节:权重） |
    | K01 | ... | G1 | 期末:0.3 |

只做“环节级”映射：没有题级得分时，达成度 = 该目标所映射考核环节的加权得分，
并在报告中注明“环节级映射，非题级达成度”。纯标准库实现，不依赖模型。
"""
from __future__ import annotations

import re

import knowledge as _kn

COMP_ALIASES = {
    "平时": "usual", "平时成绩": "usual", "作业": "usual",
    "实验": "experiment", "实验成绩": "experiment", "上机": "experiment",
    "期末": "final", "期末成绩": "final", "理论": "final", "理论成绩": "final",
    "卷面": "final", "考试": "final", "期末理论": "final",
}
COMP_NAMES = {"usual": "平时", "experiment": "实验", "final": "期末"}
PASS_LINE = 60.0


class SyllabusError(ValueError):
    pass


def _cells(line):
    parts = [c.strip() for c in line.strip().strip("|").split("|")]
    return [p for p in parts]


def _is_sep(cells):
    return all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c)


def _sections(text):
    out, cur, buf = {}, None, []
    for line in text.splitlines():
        m = re.match(r"^\s*#{1,3}\s*(.+?)\s*$", line)
        if m:
            if cur:
                out[cur] = buf
            cur, buf = m.group(1), []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = buf
    return out


def _find_section(sections, *keys):
    for title, buf in sections.items():
        if all(k in title for k in keys):
            return buf
    return None


def _table_rows(buf):
    rows = []
    for line in buf or []:
        if not line.strip().startswith("|"):
            continue
        cells = _cells(line)
        if not cells or _is_sep(cells):
            continue
        rows.append(cells)
    return rows


def _col(headers, *keys, default=None, exclude=()):
    """按列名定位：先精确匹配，再子串匹配（精确优先，避免“知识点”命中“知识点编号”）。

    exclude 中的词出现于列名时跳过该列（找名称列时排除“知识点编号”）。
    """
    hs = [str(h or "").strip() for h in headers]

    def _bad(h):
        return any(x in h for x in exclude)
    for k in keys:
        for i, h in enumerate(hs):
            if h == k and not _bad(h):
                return i
    for k in keys:
        if not k:
            continue
        for i, h in enumerate(hs):
            if k in h and not _bad(h):
                return i
    return default


def parse_weights(text):
    """'期末:0.6；平时:0.4' / '期末60%+平时40%' / '平时 40 期末 60' → {'final':0.6,'usual':0.4}"""
    text = (text or "").strip()
    if not text:
        raise SyllabusError("支撑环节为空")
    pairs = re.findall(r"([\u4e00-\u9fa5A-Za-z]{2,6})\s*(?:[:：=]\s*)?(\d+(?:\.\d+)?)\s*(%?)", text)
    weights = {}
    for name, val, pct in pairs:
        comp = COMP_ALIASES.get(name)
        if comp is None:
            raise SyllabusError(f"无法识别的考核环节「{name}」（可用：平时/实验/期末）")
        v = float(val)
        if pct or v > 1.0:
            v = v / 100.0
        weights[comp] = weights.get(comp, 0.0) + v
    if not weights:
        raise SyllabusError(f"无法解析支撑环节权重「{text}」")
    return weights


def _md_sections_parse(text, source=""):
    secs = _sections(text)
    obj_buf = _find_section(secs, "课程目标") or _find_section(secs, "目标")
    kp_buf = _find_section(secs, "知识点")
    if not obj_buf:
        raise SyllabusError("未找到「## 课程目标」段落")
    rows = _table_rows(obj_buf)
    if len(rows) < 2:
        raise SyllabusError("课程目标表为空")
    headers, body = rows[0], rows[1:]
    ci_id = _col(headers, "编号", "目标")
    ci_desc = _col(headers, "描述", "名称", "内容")
    ci_w = _col(headers, "支撑", "环节", "权重")
    if ci_id is None or ci_w is None:
        raise SyllabusError("课程目标表缺少「目标编号」或「支撑环节」列")
    objectives, seen = [], set()
    for r in body:
        if len(r) <= max(ci_id, ci_w):
            continue
        oid = r[ci_id].strip()
        if not oid:
            continue
        if oid in seen:
            raise SyllabusError(f"目标编号重复：{oid}")
        seen.add(oid)
        weights = parse_weights(r[ci_w])
        s = sum(weights.values())
        warn = ""
        if abs(s - 1.0) > 0.02:
            warn = f"目标 {oid} 的支撑权重合计为 {round(s, 3)}，已按比例归一"
            weights = {k: v / s for k, v in weights.items()}
        objectives.append({
            "id": oid,
            "desc": (r[ci_desc].strip() if ci_desc is not None and ci_desc < len(r) else ""),
            "weights": weights,
            "objective": oid,
            "warning": warn,
        })
    if not objectives:
        raise SyllabusError("课程目标表没有有效行")
    kps = []
    if kp_buf:
        krows = _table_rows(kp_buf)
        if len(krows) >= 2:
            kh, kb = krows[0], krows[1:]
            ki_id = _col(kh, "知识点编号", "编号", "知识点")
            ki_name = _col(kh, "知识点名称", "名称", "内容", "知识点", exclude=("编号",))
            ki_obj = _col(kh, "对应目标", "目标")
            ki_w = _col(kh, "支撑", "环节", "权重")
            for r in kb:
                if ki_id is None or ki_id >= len(r):
                    continue
                kid = r[ki_id].strip()
                if not kid:
                    continue
                weights = {}
                if ki_w is not None and ki_w < len(r) and r[ki_w].strip():
                    weights = parse_weights(r[ki_w])
                    s = sum(weights.values())
                    if abs(s - 1.0) > 0.02:
                        weights = {k: v / s for k, v in weights.items()}
                kps.append({
                    "id": kid,
                    "name": (r[ki_name].strip() if ki_name is not None and ki_name < len(r) else ""),
                    "objective": (r[ki_obj].strip() if ki_obj is not None and ki_obj < len(r) else ""),
                    "weights": weights,
                })
    return {"objectives": objectives, "knowledge_points": kps, "source": source}


_CN_NUM = "0-9一二三四五六七八九十"


def _objectives_from_paragraphs(text):
    """段落式大纲：识别「三、课程目标」下的“目标1（…）：描述”条目。"""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    start = None
    for i, l in enumerate(lines):
        if "课程目标" in l and len(l) <= 24:
            start = i
            break
    seg = lines[start + 1:] if start is not None else lines
    objs = []
    for l in seg:
        if re.match(r"^[一二三四五六七八九十]+、", l):
            break
        m = re.match(r"^目标\s*([%s]+)\s*[（(：:、.]\s*(.*)$" % _CN_NUM, l)
        if m:
            oid, desc = "目标" + m.group(1), m.group(2)
        else:
            m2 = re.match(r"^(G\d+)\s*[.、:：]\s*(.*)$", l)
            if not m2:
                continue
            oid, desc = m2.group(1), m2.group(2)
        m3 = re.match(r"^([^）)]{1,12})[）)]\s*[：:]?\s*(.*)$", desc)
        if m3:
            desc = m3.group(2)
        desc = desc.strip().rstrip("。；;")
        if desc:
            objs.append({"id": oid, "desc": desc, "weights": {}, "objective": oid, "warning": ""})
    return objs


def _composition(text):
    try:
        import stats as _st
        c = _st._extract_composition(text)
    except Exception:  # noqa: BLE001
        c = None
    if c:
        return {k: v / 100.0 for k, v in (("usual", c.get("usual_pct")), ("experiment", c.get("experiment_pct")), ("final", c.get("final_pct"))) if v}
    return _composition_from_text(text)



def _kps_from_outline(tables, text):
    """散文式大纲：从“教学内容与学时分配”表或“第X章”提纲提取知识点清单（不赋值）。"""
    kps = []
    for rows in tables:
        for hi, headers in enumerate(rows[:10]):
            if not any(h in " ".join(headers) for h in ("章节", "单元", "模块")):
                continue
            ci = _pick(headers, "主要教学内容", "教学内容", "内容", "章节名称")
            if ci is None:
                continue
            for r in rows[hi + 1:]:
                name = (r[0] or "").strip()
                if not name or name.startswith(("合计", "注：", "注:")):
                    continue
                if not re.match(r"^(第\s*\d+\s*[章节]|模块|单元|\d+[.、])", name):
                    continue
                detail = (r[ci].strip() if ci < len(r) else "")
                hours = 0.0
                for x in r:
                    if re.fullmatch(r"\d+(?:\.\d+)?", (x or "").strip()):
                        hours += float(x.strip())
                kps.append({"id": f"K{len(kps) + 1:02d}", "name": name, "detail": detail,
                            "hours": (hours or None), "weights": {}, "objective": "",
                            "mean": None, "rate": None, "level": ""})
            if kps:
                return kps
    m = re.search(r"(教学内容|课程内容|教学基本要求)", text or "")
    if not m:
        return []
    for line in text[m.start():].splitlines():
        line = line.strip()
        if re.match(r"^[一二三四五六七八九十]+、", line) and "教学内容" not in line:
            break
        mm = re.match(r"^(第\s*\d+\s*[章节][^，。；]{0,40})", line)
        if mm:
            kps.append({"id": f"K{len(kps) + 1:02d}", "name": mm.group(1), "detail": "",
                        "hours": None, "weights": {}, "objective": "",
                        "mean": None, "rate": None, "level": ""})
    return kps


def _text_tables(text):
    rows = []
    for line in text.splitlines():
        if "|" not in line:
            continue
        cells = _cells(line)
        if cells and not _is_sep(cells):
            rows.append(cells)
    return rows


def _docx_tables(path):
    try:
        import zipfile
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml")
    except (KeyError, OSError, Exception) as e:  # noqa: BLE001
        raise SyllabusError(f"无法读取 Word 大纲：{e}")
    import xml.etree.ElementTree as ET
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise SyllabusError(f"Word 大纲解析失败：{e}")
    tables = []
    for tbl in root.iter(W + "tbl"):
        rows = []
        for tr in tbl.findall(W + "tr"):
            cells = []
            for tc in tr.findall(W + "tc"):
                cells.append("".join(t.text or "" for t in tc.iter(W + "t")).strip())
            if any(cells):
                rows.append(cells)
        if rows:
            tables.append(rows)
    if not tables:
        raise SyllabusError("Word 大纲中没有表格；请把课程目标/知识点做成表格后重试")
    return tables


def _docx_text(path):
    import zipfile
    import xml.etree.ElementTree as ET
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
    except (KeyError, OSError, ET.ParseError) as e:
        raise SyllabusError(f"无法读取 Word 大纲：{e}")
    return "\n".join(t.text or "" for t in root.iter(W + "t"))


def _xlsx_tables(path):
    try:
        import stats as _st
    except Exception as e:  # noqa: BLE001
        raise SyllabusError(f"无法加载成绩读取模块：{e}")
    try:
        try:
            matrix, _ = _st.read_xlsx_openpyxl(path)
        except Exception:  # noqa: BLE001
            matrix, _ = _st.read_xlsx_stdlib(path)
    except Exception as e:  # noqa: BLE001
        raise SyllabusError(f"无法读取 Excel 大纲：{e}")
    rows = [[("" if c is None else str(c)).strip() for c in r] for r in matrix]
    return [rows] if rows else []


def _csv_table(path):
    import csv as _csv
    rows = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in _csv.reader(f):
                cells = [c.strip() for c in r]
                if any(cells):
                    rows.append(cells)
    except OSError as e:
        raise SyllabusError(f"无法读取 CSV 大纲：{e}")
    return rows


def _composition_from_text(text):
    pairs = re.findall(
        r"(平时|实验|上机|期末|理论|卷面|考试)\s*(?:成绩)?\s*(?:[×xX*:：]|占)?\s*(\d{1,3})\s*[%％]",
        text or "",
    )
    comp = {}
    for name, val in pairs:
        k = COMP_ALIASES.get(name)
        if k and k not in comp:
            comp[k] = float(val) / 100.0
    s = sum(comp.values())
    if comp and s > 0:
        return {k: round(v / s, 4) for k, v in comp.items()}
    return {}


def _comp_names(text):
    names = []
    for alias, k in COMP_ALIASES.items():
        if alias in (text or "") and k not in names:
            names.append(k)
    return [k for k in ("usual", "experiment", "final") if k in names]


def _infer_weights(cell, composition):
    names = _comp_names(cell)
    if not names:
        return {}, ""
    if composition and all(k in composition for k in names):
        w = {k: composition.get(k, 0.0) for k in names}
        s = sum(w.values())
        if s > 0:
            return {k: round(v / s, 4) for k, v in w.items()}, "按课程总评构成比例分配到所列环节"
    eq = round(1.0 / len(names), 4)
    return {k: eq for k in names}, "未给权重，按所列环节均分"


def _header_has(headers, *keys):
    return any(any(k in h for h in headers) for k in keys)


def _objectives_from_tables(tables, composition):
    for rows in tables:
        for hi, headers in enumerate(rows[:10]):
            if not (_header_has(headers, "目标编号", "课程目标") or
                    (_header_has(headers, "目标") and _header_has(headers, "支撑", "环节", "权重", "考核"))):
                continue
            ci_id = _pick(headers, "目标编号", "编号", "目标", default=0)
            ci_desc = _pick(headers, "目标描述", "描述", "名称", "内容", default=(1 if len(headers) > 1 else 0))
            ci_w = _pick(headers, "支撑环节", "支撑", "环节", "权重", "考核", default=len(headers) - 1)
            out, warnings, seen = [], [], set()
            for r in rows[hi + 1:]:
                if ci_id >= len(r):
                    continue
                if any(("知识点" in c) or ("目标编号" in c) for c in r):
                    break
                oid = r[ci_id].strip()
                if not oid or oid in seen:
                    continue
                if not ("目标" in oid or re.fullmatch(r"[A-Za-z]{1,6}[-_]?\d+", oid)):
                    continue
                seen.add(oid)
                cell = r[ci_w] if ci_w < len(r) else ""
                weights, note = {}, ""
                if re.search(r"\d", cell):
                    try:
                        weights = parse_weights(cell)
                        s = sum(weights.values())
                        if abs(s - 1.0) > 0.02:
                            warnings.append(f"目标 {oid} 的支撑权重合计为 {round(s, 3)}，已按比例归一")
                            weights = {k: v / s for k, v in weights.items()}
                    except SyllabusError as e:
                        warnings.append(f"目标 {oid} 权重解析失败（{e}），改为按环节名推断")
                        weights, note = _infer_weights(cell, composition)
                else:
                    weights, note = _infer_weights(cell, composition)
                if not weights:
                    warnings.append(f"目标 {oid} 未给出可识别的支撑环节，无法计算达成度")
                out.append({
                    "id": oid,
                    "desc": (r[ci_desc].strip() if ci_desc is not None and ci_desc < len(r) else ""),
                    "weights": weights,
                    "objective": oid,
                    "warning": (("；".join(x for x in [note, ""] if x)).strip() if note else ""),
                })
            if out:
                return out, warnings
    return [], []


def _kps_from_tables(tables, composition=None):
    for rows in tables:
        for hi, headers in enumerate(rows[:10]):
            if not _header_has(headers, "知识点"):
                continue
            ki_id = _pick(headers, "知识点编号", "编号", "知识点", default=0)
            ki_name = _pick(headers, "知识点名称", "名称", "内容", "知识点",
                            default=(1 if len(headers) > 1 else 0), exclude=("编号",))
            ki_obj = _pick(headers, "对应目标", "目标")
            ki_w = _pick(headers, "支撑环节", "支撑", "环节", "权重")
            kps = []
            for r in rows[hi + 1:]:
                if ki_id >= len(r):
                    continue
                if any(("目标编号" in c) or ("课程目标" in c) for c in r):
                    break
                kid = r[ki_id].strip()
                if not kid:
                    continue
                weights = {}
                if ki_w is not None and ki_w < len(r) and r[ki_w].strip():
                    if re.search(r"\d", r[ki_w]):
                        try:
                            weights = parse_weights(r[ki_w])
                            s = sum(weights.values())
                            if abs(s - 1.0) > 0.02:
                                weights = {k: v / s for k, v in weights.items()}
                        except SyllabusError:
                            weights = {}
                    else:
                        weights, _note = _infer_weights(r[ki_w], composition or {})
                kps.append({
                    "id": kid,
                    "name": (r[ki_name].strip() if ki_name is not None and ki_name < len(r) else ""),
                    "objective": (r[ki_obj].strip() if ki_obj is not None and ki_obj < len(r) else ""),
                    "weights": weights,
                })
            if kps:
                return kps
    return []


def _pick(headers, *keys, default=None, exclude=()):
    return _col(headers, *keys, default=default, exclude=exclude)


def parse_syllabus(path):
    """读取大纲（.md/.txt/.docx/.xlsx/.csv），返回结构化目标/知识点。

    模板格式（Markdown）走严格解析；Word/Excel 表格走自动识别：
    找到含「目标编号/课程目标」的表头，按列名映射；
    支撑环节只写名称未写数字时，按课程总评构成比例分配；再不行均分。
    """
    import os as _os
    ext = _os.path.splitext(path)[1].lower()
    src = _os.path.basename(path)
    text = ""
    try:
        if ext in (".md", ".markdown", ".txt"):
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
            secs = _sections(text)
            if _find_section(secs, "课程目标") or _find_section(secs, "目标"):
                return _md_sections_parse(text, src)
            tables = [_text_tables(text)]
        elif ext == ".docx":
            tables = _docx_tables(path)
            text = _docx_text(path)
        elif ext in (".xlsx", ".xlsm"):
            tables = _xlsx_tables(path)
            text = "\n".join(" ".join(r) for t in tables for r in t)
        elif ext == ".csv":
            tables = [_csv_table(path)]
            text = "\n".join(" ".join(r) for r in tables[0])
        elif ext == ".pdf":
            raise SyllabusError("暂不直接读取 PDF；请另存为 .docx 或把目标/知识点表格复制到 .md/.txt 后重试")
        else:
            raise SyllabusError(f"不支持的大纲格式：{ext}（支持 .md/.txt/.docx/.xlsx/.csv）")
    except OSError as e:
        raise SyllabusError(f"无法读取大纲文件：{e}")

    composition = _composition(text)
    objectives, warnings = _objectives_from_tables(tables, composition)
    if not objectives:
        para_objs = _objectives_from_paragraphs(text)
        if para_objs:
            for o in para_objs:
                if composition:
                    o["weights"] = dict(composition)
                    o["warning"] = "大纲未给目标与考核环节的对应关系，按课程总评构成统一映射"
                else:
                    o["warning"] = "未识别总评构成，无法计算达成度"
            if composition:
                warnings.append("大纲未给目标—环节映射，已按课程总评构成统一映射到全部目标")
            else:
                warnings.append("大纲未给目标—环节映射，也未识别总评构成，目标达成度无法计算")
            objectives = para_objs
    if not objectives:
        raise SyllabusError("未识别到课程目标（表格或段落均可；段落式需以“目标1（…）：描述”开头）")
    kps = _kps_from_tables(tables, composition)
    if not kps:
        kps = _kps_from_outline(tables, text)
        if kps:
            warnings.append("知识点来自章节提纲，大纲未给分值或环节权重，只列清单、不计算掌握度")
    return {
        "objectives": objectives,
        "knowledge_points": kps,
        "source": src,
        "composition_hint": composition,
        "warnings": warnings,
    }


def _score(weights, row):
    if not weights:
        return None
    total = 0.0
    for comp, w in weights.items():
        v = row.get(comp)
        if v is None:
            return None
        total += v * w
    return total


def _level(mean):
    if mean is None:
        return "无数据"
    v = mean / 100.0
    if v >= 0.70:
        return "达成"
    if v >= 0.60:
        return "基本达成"
    return "未达成"


def compute_attainment(spec, rows, knowledge=None):
    """rows 为 student-level dict（usual/experiment/final/t）。返回 attainment 块。

    knowledge 为成绩表的知识点分析块；存在同名知识点时，知识点达成度优先用它
    （直接来自学生得分），否则回退到“环节:权重”映射。
    """
    warnings = []
    objectives = []
    for o in spec["objectives"]:
        scores = [s for s in (_score(o["weights"], r) for r in rows) if s is not None]
        mean = round(sum(scores) / len(scores), 2) if scores else None
        rate = round(sum(1 for s in scores if s >= PASS_LINE) / len(scores) * 100, 1) if scores else None
        objectives.append({
            "id": o["id"], "desc": o["desc"], "weights": o["weights"],
            "mean": mean, "rate": rate, "level": _level(mean), "count": len(scores),
        })
        if o.get("warning"):
            warnings.append(o["warning"])
        if mean is None:
            warnings.append(f"目标 {o['id']} 缺少可用分项，无法计算达成度")
    kps = []
    obj_ids = {o["id"] for o in spec["objectives"]}
    _items = (knowledge or {}).get("items") or []
    if isinstance(_items, dict):
        kn_items = [dict(v, id=k) for k, v in _items.items() if isinstance(v, dict)]
    else:
        kn_items = [it for it in _items if isinstance(it, dict)]
    for k in spec["knowledge_points"]:
        scores = [s for s in (_score(k["weights"], r) for r in rows) if s is not None]
        mean = round(sum(scores) / len(scores), 2) if scores else None
        rate = round(sum(1 for s in scores if s >= PASS_LINE) / len(scores) * 100, 1) if scores else None
        src = "环节级映射"
        if not kn_items:
            mean, rate, src = None, None, "未提供知识点得分"
        _want_id = _kn.kp_key(k["id"])
        _want_name = _kn.kp_key(k["name"])
        _want_num = _kn.kp_num(k["id"]) or _kn.kp_num(k["name"])
        for it in kn_items:
            nm = str(it.get("name") or "")
            _it_num = _kn.kp_num(it.get("id")) or _kn.kp_num(nm)
            # 优先编号/名称精确一致，编号相同仅作最后兜底（数据里同一编号有多种写法时避免错配）
            if ((_kn.kp_key(it.get("id")) and _kn.kp_key(it.get("id")) == _want_id)
                    or (_kn.kp_key(nm) and _kn.kp_key(nm) == _want_name)
                    or (nm and k["name"] and (nm in k["name"] or k["name"] in nm))
                    or (_want_num is not None and _it_num is not None and _it_num == _want_num)):
                mean, rate, src = it.get("mean"), it.get("pass_rate"), "成绩表知识点得分"
                break
        kps.append({
            "id": k["id"], "name": (f'{k["id"]} {k["name"]}'.strip() if k["name"] and k["name"] != k["id"] else k["id"]),
            "objective": k["objective"],
            "weights": k["weights"], "mean": mean, "rate": rate,
            "level": _level(mean), "count": len(scores), "method": src,
        })
        if k["objective"] and k["objective"] not in obj_ids:
            warnings.append(f"知识点 {k['id']} 指向不存在的目标 {k['objective']}")
        if not k["weights"]:
            warnings.append(f"知识点 {k['id']} 未给支撑环节，仅列出名称")
    mapped = sum(1 for k in kps if k["weights"])
    warnings = list(dict.fromkeys(warnings))
    return {
        "objectives": objectives,
        "knowledge_points": kps,
        "coverage": {
            "objectives": len(objectives),
            "knowledge_points": len(kps),
            "mapped_knowledge_points": mapped,
        },
        "warnings": warnings,
        "method": "环节级映射：按大纲给出的“考核环节:权重”加权学生分项得分；未提供题级得分，不能定位到单题。",
    }
