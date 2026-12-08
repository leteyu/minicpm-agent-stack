---
name: course-grade-diagnosis
description: >-
  学情分析小助手：高校课程成绩分析与学情诊断。读取成绩表（xlsx/csv），用脚本确定性计算统计量、
  难度/区分度、结构诊断与教学处方，生成教务格式 Word 报告和离线 HTML 看板，并做数字复核。
  触发词：期末成绩分析报告、成绩分析、学情诊断、学情看板、成绩分布、班级对比、
  试卷难度与区分度、与上学期对比、教学改进建议。不触发：录入成绩、改分数、做 Excel 表。
name_cn: 学情分析小助手
description_cn: >-
  面向高校教师的可复核学情诊断助手：脚本计算、证据可追溯、数字复核，输出 Word 报告与 HTML 看板。
---

# 学情分析小助手

## 先做环境自检（必须）

本技能靠 `scripts/` 里的 Python 脚本算数。`scripts/` 与本文件在同一目录，**先运行**：

```bash
python3 scripts/check_env.py
```

- 显示“环境正常”→ 继续。
- 显示“找不到脚本/无法读取”→ **停止**，告诉用户：技能目录需完整解压到 Agent 的 Python/Shell 工具可访问的工作区（`SKILL.md` 与 `scripts/`、`references/` 同级），然后重新运行 `doctor`。不得凭空估算任何数字。

## 铁律

1. **数字只能来自 `scripts/stats.py` 的输出（`report.json`）**，不得手算、估算、编造。
2. **成绩数据本地处理**，不上传任何外部服务；报告不含学生姓名。
3. 越界成绩（不在 0–100）和非数值记录先隔离，不参与统计；分项不全不拼总分。
4. 没有输入就不出数字、不出结论；缺数据时写明“当前材料只能做到哪一层”。

## 主流程（四步）

**1. 预扫描并确认**（只读，不写文件）

```bash
python3 scripts/stats.py preflight <成绩文件...>
```

把识别到的课程名、学期、班级、成绩构成比例复述给用户确认。比例缺失时说明按默认 40/0/60 计算，由用户确认或修改（`--usual-pct`、`--experiment-pct`、`--final-pct`，合计 100）。课程名已识别就不要再问。

**2. 统计**

```bash
python3 scripts/stats.py stats <成绩文件...> --usual-pct N --experiment-pct N --final-pct N --semester "学期" --dashboard 看板.html --output report.json
```

多个文件视为多个班级；单文件含班级列时加 `--class-col 班级`。可选：`--syllabus 大纲` 做课程目标达成度、`--history 上次结果` 做跨学期对比。

**3. 生成 Word 报告**

```bash
python3 scripts/generate_docx.py report.json -o "课程名_成绩分析报告.docx" --semester "学期"
```

用户没提供的字段（教师、页眉等）直接省略，不要写占位符。

**4. 数字复核**

```bash
python3 scripts/stats.py verify report.json <成绩文件...>
```

一致则告知“数字一致性校验通过”；不一致（退出码 3）就修正后重跑，不交付。

## 交付后追问

用户可就 `report.json` 追问（哪个班为什么低、薄弱知识点、权重改了会怎样）。只引用 `report.json` 里已有字段并给出依据；没有的字段直接说“报告里没有这个字段”。

## 按需阅读（不要一次全读）

- 完整原版工作流与全部细则：`references/workflow-full.md`
- 阈值与口径：`references/grade-rules.md`
- 报告结构/样式：`references/report-structure.md`、`references/report-reference.md`
- 异常与降级（E01–E42）：`references/edge-cases.md`
- 通信/电子专业适配：`references/telecom-adaptation.md`
- 示例说明：`references/examples/README.md`

## 示例与自检

`scripts/anonymized_sample.csv`、`scripts/sample_report.json`、`assets/sample_dashboard.html` 是脱敏演示样例，不是真实成绩，不得当作用户数据交付。自检：`python3 scripts/stats.py --selftest`（54 组断言）。
