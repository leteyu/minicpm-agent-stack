"""知识点掌握分析（可选数据）。

数据来源二选一：
  1) 成绩表中的知识点列（列名如 K1 / 知识点1 / 知识点_数组 / 单元2 / 章节三）；
  2) 单独的知识点长表（CSV：学号,知识点,得分）。
只做“知识点级”统计，不做题级推断；没有数据时返回 available=False，由上层降级。
"""
import csv
import os
import re

import diagnostics as _d

COL_RE = None


_KP_COL_RE = re.compile(
    r'^(K|知识点|单元|章节|专题|实验项目|项目)\s*[_\-—·\s]*(\d+|[一二三四五六七八九十]+)\s*[_\-—·\s]*(.*)$',
    re.I)


def is_kp_column(name):
    """判断表头是否为知识点列；返回统一展示名（无 → None）。

    展示名一律归一为「K4·综合应用」：编号后若带名称，分隔符统一用「·」。
    这样同一知识点无论列名写作「K4 综合应用」「K4·综合应用」还是「K4-综合应用」，
    展示名都相同，避免长表与宽表出现「K4 综合应用」/「K4·综合应用」两种写法。
    """
    s = str(name or "").strip()
    if not s:
        return None
    m = _KP_COL_RE.match(s)
    if not m:
        return None
    tail = re.sub(r'\s+', ' ', m.group(3) or '').strip(" _-—·")
    head = m.group(1).upper() if m.group(1).upper() == "K" else m.group(1)
    return f"{head}{m.group(2)}" + (f"·{tail}" if tail else "")

def _kp_tail(t):
    t = re.sub(r"^[\s·_\-—、,，.。:：()（）]+", "", t or "")
    t = re.sub(r"[\s·_\-—、,，.。:：()（）]+$", "", t)
    return t.lower()


def kp_key(name):
    """知识点编号归一化：K01 / K1 / K-01 / K1·数组 → k1 / k1数组。用于覆盖判定与去重。"""
    s = str(name or "").strip()
    if not s:
        return ""
    s = re.sub(r"\s+", "", s)
    m = re.match(r"^[Kk]0*(\d+)$", s)
    if m:
        return "k%d" % int(m.group(1))
    m = re.match(r"^(?:知识点|单元|章节|专题)[_\-—]?0*(\d+)(.*)$", s)
    if m:
        return "k%d%s" % (int(m.group(1)), _kp_tail(m.group(2)))
    m = re.match(r"^[Kk][_\-—]?0*(\d+)(.*)$", s)
    if m:
        return "k%d%s" % (int(m.group(1)), _kp_tail(m.group(2)))
    return s.lower()


def kp_num(name):
    """知识点编号（整数）：K01 / K1 / K-01 / K1·数组 → 1；无编号返回 None。

    用于「大纲按编号、成绩表按名称」时的编号通道匹配：只要两侧编号相同即视为
    同一知识点，不要求名称完全一致。
    """
    m = re.match(r"^k(\d+)", kp_key(name))
    return int(m.group(1)) if m else None


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        s = str(v).strip().replace("％", "%").replace(" ", "")
        if not s or not re.match(r'^-?\d+(\.\d+)?%?$', s):
            return None
        try:
            x = float(s.rstrip("%"))
        except ValueError:
            return None
    if 0 <= x <= 1 and isinstance(v, str) and v.strip().endswith("%"):
        x *= 100
    return x if 0 <= x <= 100 else None


def _kp_stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return {"n": len(vals), "mean": round(_d._mean(vals), 2),
            "std": round(_d._std(vals), 2), "min": round(min(vals), 2),
            "max": round(max(vals), 2),
            "pass_rate": round(sum(1 for v in vals if v >= 60) / len(vals) * 100, 2)}


def analyze(records, overall_mean=None, total_by_sid=None):
    """records 中带 _kp 的列（宽表）或已并入 _kp 的长表得分。"""
    items, by_kp = [], {}
    for rec in records:
        _seen = set()
        for name, raw in (rec.get("_kp") or {}).items():
            v = _num(raw)
            if v is None:
                continue
            k = kp_key(name)
            if not k:
                continue
            # 知识点以「编号」为身份：K4 与 K4·综合应用 视为同一知识点（编号相同），
            # 同一条记录只计一次，避免宽表与长表命名不同造成重复计入/多行统计。
            _n = kp_num(name)
            bucket = f"n{_n}" if _n is not None else k
            if bucket in _seen:
                continue
            _seen.add(bucket)
            disp = is_kp_column(name) or str(name).strip()
            slot = by_kp.setdefault(bucket, {"name": disp, "names": {}, "vals": []})
            # 展示名优先取信息更全的写法（带名称 > 只有编号），同长取先出现者
            slot["names"][disp] = slot["names"].get(disp, 0) + 1
            if len(disp) > len(str(slot["name"])):
                slot["name"] = disp
            slot["vals"].append((v, rec.get("学号"), rec.get("班级")))
    if not by_kp:
        return {"available": False, "reason": "成绩表中未发现知识点得分列（列名需形如 K1/知识点1/单元2）"}

    totals = total_by_sid or {}

    for k in sorted(by_kp, key=lambda x: (len(x), x)):
        name = by_kp[k]["name"]
        pairs = by_kp[k]["vals"]
        vals = [v for v, _s, _c in pairs]
        st = _kp_stats(vals)
        if not st:
            continue
        # 与总分的相关（按学号对齐，若总分可得）
        xs, ys = [], []
        for v, sid, _c in pairs:
            t = totals.get(str(sid))
            if t is not None:
                xs.append(v); ys.append(t)
        r = _d._pearson(xs, ys) if len(xs) >= 5 else None
        cls = {}
        for v, _s, c in pairs:
            c = c or "（未分班）"
            cls.setdefault(c, []).append(v)
        st["by_class"] = {c: round(_d._mean(vs), 2) for c, vs in cls.items() if vs}
        st["r"] = round(r, 3) if r is not None else None
        if overall_mean is not None:
            st["gap_vs_overall"] = round(st["mean"] - overall_mean, 2)
        st["weak"] = bool(st["mean"] < 60 or (overall_mean is not None and st["mean"] < overall_mean - 10))
        _weak = sorted({str(sid) for v, sid, _c in pairs if sid and v < 60})
        st["weak_count"] = len(_weak)
        st["weak_sids"] = _weak
        _n = kp_num(name)
        # id 为编号通道（K1/K01 → K1），供 coverage/达成度按编号对齐；无编号时留空，只走名称匹配
        items.append({"name": name, "id": f"K{_n}" if _n is not None else "", **st})
    items.sort(key=lambda x: x["mean"])
    weak = [i for i in items if i.get("weak")]
    sources = sorted({rec.get("_kp_source") or "成绩表知识点列" for rec in records if rec.get("_kp")})
    return {
        "available": True,
        "source": " + ".join(sources) if sources else "成绩表知识点列",
        "sources": sources,
        "items": items,
        "weak": weak,
        "note": "知识点得分按列/长表直接统计，不做题级推断；薄弱判定：均分<60 或低于总体均分10分以上。",
    }


def parse_long(path, col_id="学号", col_kp="知识点", col_score="得分"):
    """解析知识点长表 CSV：学号,知识点,得分。返回 {学号: {知识点: 得分}}。"""
    out = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return out
        fields = {f.strip(): f for f in reader.fieldnames}

        def pick(*names):
            for n in names:
                if n in fields:
                    return fields[n]
            return None
        cid = pick("学号", "id", "student_id") or col_id
        ckp = pick("知识点", "kp", "knowledge") or col_kp
        csc = pick("得分", "score", "成绩") or col_score
        for row in reader:
            sid = (row.get(cid) or "").strip()
            kp = (row.get(ckp) or "").strip()
            if not sid or not kp:
                continue
            v = _num(row.get(csc))
            if v is None:
                continue
            kp = is_kp_column(kp) or kp   # 与宽表统一展示名（K4 综合应用 → K4·综合应用）
            out.setdefault(sid, {})[kp] = v
    return out


def merge_long(records, long_map):
    """把长表得分并入 records 的 _kp；返回命中记录数。

    长表按「学号+知识点」给分，粒度比宽表细，同编号以长表为准：长表写「K4」而宽表列名为
    「K4·综合应用」时，把长表分值写到宽表同一编号的槽位（沿用宽表的展示名），避免同一知识点
    出现两行、或长表分值被宽表覆盖。
    """
    hit = 0
    for rec in records:
        sid = str(rec.get("学号") or "").strip()
        if sid not in long_map:
            continue
        slot = rec.setdefault("_kp", {})
        for lname, val in long_map[sid].items():
            _ln = kp_num(lname)
            tgt = None
            if _ln is not None:
                for existing in slot:
                    if kp_num(existing) == _ln:
                        tgt = existing
                        break
            slot[tgt or lname] = val
        rec["_kp_source"] = "知识点长表"
        hit += 1
    return hit


def coverage(items, expected_names):
    """知识点覆盖：大纲有、数据无。

    expected_names 支持名称字符串或 (id, name)。匹配通道依次为：
      ① 编号通道：两侧编号相同即视为同一知识点（大纲 K01 ↔ 成绩表 K1·线性表）；
      ② 名称通道：名称归一化后完全相同，或名称去掉编号前缀后相同（大纲只有名称时）；
    编号优先，避免“大纲按编号、成绩表按名称+编号”造成 0/N 的误报。
    """
    if not expected_names:
        return {"expected": 0, "covered": 0, "missing": []}
    items = list(items.values()) if isinstance(items, dict) else list(items or [])
    have_keys, have_nums, have_tails = set(), set(), set()
    for it in items:
        if not isinstance(it, dict):
            continue
        for cand in (it.get("id"), it.get("name")):
            kk = kp_key(cand)
            if not kk:
                continue
            have_keys.add(kk)
            n = kp_num(cand)
            if n is not None:
                have_nums.add(n)
            have_tails.add(re.sub(r"^k\d+", "", kk))

    missing = []
    for e in expected_names:
        if isinstance(e, (tuple, list)):
            eid, ename = (e[0] if len(e) > 0 else None), (e[1] if len(e) > 1 else None)
        else:
            eid, ename = None, e
        ek = kp_key(eid)
        en = kp_key(ename)
        ok = bool(ek) and ek in have_keys
        if not ok and ek:
            n = kp_num(eid)
            ok = n is not None and n in have_nums
        if not ok and en:
            n = kp_num(ename)
            if n is not None:
                ok = en in have_keys or n in have_nums
            else:
                ok = en in have_keys or en in have_tails
        if not ok:
            missing.append(ename or eid)
    return {"expected": len(expected_names), "covered": len(expected_names) - len(missing), "missing": missing}
