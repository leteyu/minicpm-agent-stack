# 完整工作流（原 SKILL.md 全文，供按需阅读；精简版见上级 SKILL.md）


# 学情分析小助手（课程成绩分析报告与学情诊断）

## 零号原则：无出处不成数

每一个数字都必须能追溯到输入（成绩表字段、课程大纲、知识点得分、过程数据、上期结果）或明示公式；没有输入就不出数字、不出章节、不下结论。报告末尾“附录 数据来源与口径”逐项列出“分析内容—数据来源—本次状态（已提供/未提供）”。

## 七条总则

1. **先报告后扩展**：步骤5 生成基础报告后才能按用户明确要求进入步骤6 扩展层。
2. **本地处理不上传**：成绩数据全部本地计算，禁止任何网络调用或外部服务上传。生成的 docx 中出现的 `schemas.openxmlformats.org` 是 OOXML 标准命名空间常量，不产生网络请求。
3. **按需加载**：步骤2 读 `references/profiles/generic.md` 或检测 `references/profiles/` 已有画像；步骤3/4 读 `references/grade-rules.md`、`references/dashboard.md`（看板结构与读数）；用户提供大纲时读 `references/syllabus-template.md`（结构化模板）；步骤5 依次读 `references/report-structure.md`、`references/report-format-spec.md`、`references/report-reference.md`（结构/语言/样式均以 report-reference.md 为准）；步骤1/7 异常时读 `references/edge-cases.md`；触发判断参考 `references/trigger-examples.md`（可选）；电信/通信类课程另读 `references/telecom-adaptation.md`（专业适配包：权重预设/认证映射/知识点命名）；示例背景与画像说明见 `references/examples/README.md`。
   # references/skill-description.md —— 仅供人工审阅，运行时不加载
4. **无出处不成数**：报告中所有数字必须来自 `scripts/stats.py` 输出或用户确认的数值，禁止模型手算或估算。
5. **脏数据不入库**：超出 0–100 的成绩值、非数值记录一律剔除出统计计算集，单列数据质量附录呈现；统计量仅基于干净子集。发现即隔离，不带着异常算。
6. **分项不全不拼总分**：加权总分只在**全部启用构成项都有有效成绩**时计算；任一分项缺失/越界该条记录不参与总分统计（`weighted_excluded` 披露），严禁"用剩余分项直接相加"当总分（会把 60/70/— 算成 39 分，制造假不及格）。
7. **结论必须有证据**：每条诊断/处方都要能指回 `report.json` 的字段或看板中的记录行；数据不足时写明"当前材料只能做到哪一层"（`diagnosis.readiness`），禁止把推断说成事实、禁止编造动机/参与度/抄袭等无数据支撑的结论。

## 工作流

### 步骤0 预扫描 + 确认五连问（未答完不得开始分析）

**0.1 先预扫描，再提问**（强制顺序）：拿到数据文件后，先执行

```bash
python3 scripts/stats.py preflight <file...> [--class-col 班级]
```

preflight 只读数据、**不写 `.grade-tmp`**，返回：`course_name`/`course_name_source`（标题行优先、文件名兜底）、`semester_hint`、`mode_hint`（single_class/multi_class）、`class_names`/`class_counts`、`suggested_composition`（从表尾备注或标题行解析出的构成比例）、`record_count`，以及每个文件的 `header_row`/`columns`/`notes_skipped` 与 `warnings`。预扫描失败按 E33 降级，不得因此中断。

**0.2 用预扫描结果预填，再逐条确认**（缺一项追问一项）：

① **课程名与学期**（如"2026-2027学年第一学期《Java程序设计》"）。
   - **已识别课程名**：正文写明「已从{标题行/文件名}识别课程名：《X》」，**同时**在五连问表单里保留一项「课程名确认」——选项预填识别值并标注来源（如「计算机操作系统（来自文件名）」，推荐）与「其他（自定义）」；用户不改就沿用识别值。**严禁再问"课程名是什么"，也严禁让用户空白重填。**
   - **未识别（course_name=null）**：才追问课程名，用户答复即最终口径。
   - **学期**：`semester_hint` 有值则复述确认；无则追问。用户口径始终优先。
② **成绩构成比例**：平时/实验/期末 百分比，和=100%。
   - `suggested_composition` 有值（如数据备注写着"总成绩=平时成绩×30%+实验成绩×30%+理论成绩×40%"）→ 复述该比例并请用户确认；
   - 无值 → 说明"将按**通用默认 40/0/60** 计算"，用户可改（高校常见构成，可用 `--usual-pct` 等覆盖）。
②′ **课程大纲（可选，决定能否做目标达成度）**：用户**直接上传 Word/Excel/Markdown 格式的大纲即可，不需要手写模板**；先执行
```bash
python3 scripts/stats.py syllabus-check <大纲文件>
```
把识别到的目标、知识点、支撑环节权重复述一遍（一次性确认，如"识别到 4 个目标、6 个知识点，G1 按平时 43%/期末 57% 加权，是否正确？"），用户确认后步骤3 加 `--syllabus`。支持 `.docx/.xlsx/.csv/.md/.txt`；Word 里是“目标1（…）：描述”的段落式目标也能读，若大纲只给总评构成、没给目标—环节对应关系，则按总评构成统一映射并在报告注明。散文式大纲（只有“第X章”提纲、没有知识点分值）也能读：知识点只列清单、不计算掌握度，绝不臆造权重。PDF 请另存为 docx（E37）。无法提供大纲则明确说明"报告只到成绩层次，不计算课程目标达成度"，不得用分数段冒充达成度。
③ **模板模式两选**（交互仅展示 A/B 两个选项；命名不得用"其他"等泛称，避免与交互工具自带的自定义输入选项重名）：
   - **A. 通用预设（推荐）**：内置通用报告格式，适合大多数高校教务提交要求；
   - **B. 使用本校模板**：提供本校模板文件或格式描述，先解析再生成（进入步骤2B）。用户直接键入自定义描述时同样视为选 B。
④ **隐私告知**：成绩在本地处理，不上传任何服务；报告默认不含学生姓名。
⑤ **页眉与落款信息（可选）**：页眉文字？（留空则不显示页眉）；落款单位名称？（留空则写"开课单位"）。选项说明中不得出现任何具体学校/学院名称，仅用"XX学院"类通用占位，**严禁编造**。

**无文件时**：先请用户提供数据文件路径（或粘贴表格文本），再预扫描；**禁止在未读数据前凭猜测填写课程名/构成比例**。

**多班级识别**（预扫描后自动判断，直接采用 `mode_hint`）：多文件→多班级（班级名从文件名/标题行提取：文件名整体匹配"…班"模式，多段文件名不再误取末段；文件名无"班"时兜底标题行）；单文件含"班级"列且多值→多班级（`--class-col`）；其余→单班级。`mode_hint=multi_class` 时把 `class_names`/`class_counts` 复述给用户确认（含"班级人数≤2"等 warnings）；构成比例应用于所有班级，不一致时提醒确认。

### 步骤1 取数

- **A.** `python3 scripts/stats.py stats <file>` 读取 xlsx/csv（智能识别表头行，列名模糊匹配变体；步骤0 已预扫描时列映射与表头行沿用其 `columns`/`header_row`）。
- **B.** 用户粘贴表格文本 → 解析为临时 csv。粘贴时建议省略姓名列（报告不使用姓名；若含姓名仅用于异常检测，不写入报告或中间产物）。
- **多班级**：单文件含班级列时用 `--class-col 班级`；失败时读 `references/edge-cases.md`，不中断。

### 步骤2 模板装载或导入

- **2A 通用预设**：读取 `references/profiles/generic.md`（F01–F13 字段）。
- **2B 导入新模板**：检测 `references/profiles/` 下已有确认画像（仅扫描 profiles/，examples/ 不在检测范围）→有则提示"检测到已有画像 {id}，是否直接使用？"；无则：读取模板→解析草稿→字段确认清单→用户确认后落正式画像并装载。草稿未确认**禁止用于生成**。

### 步骤3 确定性统计

```bash
python3 scripts/stats.py stats <file...> [--usual-pct N] [--experiment-pct N] [--final-pct N] [--class-col 班级] [--history|--previous <上次结果>] [--syllabus <大纲>] [--kp-long <知识点长表.csv>] [--process <过程性数据表>] [--dashboard <看板.html>] [--semester "学期"] [--output report.json]
# 多文件=多班级；--class-col 用于单文件含班级列；--history=与上次考核纵向对比（第三章增"（四）"小节）
# --dashboard=同时生成单文件 HTML 学情看板；--semester 仅用于看板标题（报告学期由 generate_docx 传）
# --kp-long=知识点长表（学号,知识点,得分），与成绩表知识点列二选一
# --previous/--history=上次结果（report.json / 报告.docx / 看板.html），用于纵向复诊
# --syllabus=课程大纲（.docx/.xlsx/.csv/.md/.txt 均可；Word/Excel 自动读表格，不需手写模板）
# --kp-long=知识点长表（学号,知识点,得分）；--process=独立的出勤/作业/实验完成度表（按学号自动并入，支持 .xlsx/.csv）
# 提供后计算课程目标与知识点达成度；先跑 syllabus-check 与用户确认识别结果
```

输出 report.json 数字旁路（含难度/区分度；--history 时含 history_comparison），后续全部数字引用此文件，禁止手算。多班级输出 `mode=multi_class` + `classes` + `overall`（合并重算非均值简单平均）+ `class_comparison`。另含 `course_name`（标题行优先、文件名兜底自动识别）与 `course_name_source`（标注来源）；多文件冲突时记入 course_name_candidates；未识别为 null，见 E31/E32。`aux_rows_skipped` 记录被剔除的表尾备注/说明行数（不计入学生记录，见 E33 与 grade-rules.md）。

**结构诊断**：`diagnosis` 字段（`components` 分项画像、`correlation` 相关矩阵、`stacking` 及格线堆积、`shape` 分布形态、`class_effect` 班际效应量、`findings` 发现、`prescriptions` 处方、`readiness` 证据层级）由同一份数据算出，写在 report.json 内；看板直接消费，对话答复也以它为准（docx 报告仍按八章模板生成，新增第五章“个体学情与分层建议”）。诊断口径与阈值见 `references/grade-rules.md`；看板分区与读数说明见 `references/dashboard.md`。**个体学情**：`learners` 字段（`profiles` 逐生画像、`tiers` 分层、`watchlist` 预警名单、`summary` 计数）由 `scripts/learners.py` 按“总分+分项短板+临界/均衡”规则生成；看板“个体学情与分层”与 docx 第五章共用，姓名学号不进入任何交付物。

**课程目标达成度（可选）**：`--syllabus` 提供结构化大纲时，`attainment` 字段给出课程目标/知识点的环节级达成度（按“考核环节:权重”加权学生分项得分）、达成率、评价与覆盖提示；`diagnosis.readiness` 升到 L3，并生成 F14/F15/F16 发现与处方。docx 第四章变为“成绩层次分布与课程目标达成度”（新增目标/知识点两张表），看板结构诊断区出现达成度卡；未提供大纲时保持“只到成绩层次”，不冒充达成度。大纲解析失败不阻断主流程（E37）。

**可选数据（默认支持，缺了自动降级）**：①知识点得分——成绩表中的 `K1/K2/知识点1/单元2` 等列，或 `--kp-long` 长表；产出 `knowledge`（items/weak/sources/coverage），看板“知识点掌握”与 docx 第四章新增一张表，并触发 F17/F18。②过程性数据——`出勤率/缺勤次数/作业提交率/作业均分/实验完成度` 等列，产出 `process`（index_mean/corr_total/at_risk），只作补充判断、不改加权总分，触发 F19/F20。③上次结果——`--previous` 或 `--history`，产出 `history_comparison`（总体/班级/逐人/知识点变化），触发 F21/F22。三类都缺时报告与看板保持原样，不出现空表。字段口径见 `references/grade-rules.md`，输入契约见 `references/evidence-contract.md`。

**加权与质量口径**：`weighted_excluded`（分项缺失/越界而未纳入加权总分的记录，含学号与缺失项）、`student_id_issues`（学号含空格/非数字/位数异常）、`composition_note`（某构成项整列缺失时按剩余占比归一化的说明）、`class_column_issues`（多文件模式下班级列取值与文件归属班级不一致）、`total_consistency.skipped_incomplete`（因分项不全未参与总分一致性校验的条数）、`sequence_gaps`（序号断号：count/duplicate_count/missing/details，用于发现漏行；断号未解释前先提示核对名单，不补行、不猜缺失学生成绩）。报告中必须同时标注"原始记录数（total_records）"与"纳入加权统计人数（count）"，班级表用"纳入/原始"呈现；不得用"有效人数=原始条数"的模糊表述。字段定义与阈值见 `references/grade-rules.md`；Windows 环境说明见 `references/edge-cases.md`。

**输出路径安全校验**：`--output` / `--dashboard` / docx 输出在写入前统一经 `path_guard` 校验——拒绝系统目录（`/dev`、`/etc`、`C:\Windows` 等）、盘符根、裸设备名（NUL/CON/COM1…）、目录路径及上级为普通文件的路径，报错退出不落盘；工作目录之外的绝对路径会提示确认但不阻断。

**中间产物约定**：report.json 与临时文件统一存于工作目录下 `.grade-tmp/`（stats 默认写入；`--output` 显式指定则尊重，传 `-` 仅打印 stdout）。**清理边界**：只清理本次运行生成且可确认属于本工具的中间文件，不删除 `.grade-tmp/` 目录本身，不删除用户放入该目录的其他文件，禁止用递归删除命令清理整个目录；无法确认归属时保留并告知路径；用户需保留 report.json 做跨学期对比时先复制再清理。目录不可写时仅在当前工作目录可写的情况下回退并明确提示（E30）；当前目录也不可写时只输出 stdout，不写入其他位置。

### 步骤4 异常检测与教学问题诊断

按 `references/grade-rules.md` 阈值表逐条判定，命中项在第六章"存在问题分析"呈现；同时基于数据模式生成教学问题诊断（规则与句式见 report-reference.md）：每条含"现象+数据支撑+原因分析"，统一编号，供第七章逐条对应。

**考核质量量化分析**：难度系数 P 与区分度指数 D 由 `scripts/stats.py` 计算，结论在第二章呈现；阈值见 `references/grade-rules.md`；D<0.20 时自动触发第六章诊断。

**结构诊断与处方**：读取 `diagnosis.findings`（severity=high/medium 优先）与 `prescriptions`，用于看板呈现与对话中对用户解释（"先改什么、怎么验证"）。docx 的第六章/第七章仍由 generate_docx 按既有模板生成，两者结论口径必须一致、不得互相矛盾；`diagnosis.readiness` 说明证据只到哪一层（只有成绩表时 L2 封顶），不得越层下结论，禁止把推断项（如班际差异归因）写成因果。

### 步骤5 生成《课程成绩分析报告》（.docx）与学情看板

**交付组合**：默认"Word 报告（教务提交）+ HTML 学情看板（教师自查/教研讨论）"双件套；用户只要其一时按需生成。看板与报告同源（同一 report.json、同一脱敏记录），两者数字必须一致；看板生成失败按 E34 降级为 docx-only，不得阻塞交付。

1. 依次读取 `references/report-structure.md`、`references/report-format-spec.md`、`references/report-reference.md`（**结构/语言/表格/图表/落款以 report-reference.md 为准**；八章单/多班级同构）。
2. 使用 `scripts/generate_docx.py` 生成 Word 报告（自动识别单/多班级模式）：
   ```bash
   python3 scripts/generate_docx.py report.json -o "{输出名}.docx" [--course "{课程名}"] --semester "{学期}" [--header "{页眉}"] [--unit "{落款单位}"] [--teacher "{授课教师}"] [--exam-form "{考核形式}"] [--exam-info "{试卷结构}"]
   ```
   `--course` 可选：未传时自动回退 report.json 的 course_name（数据文件标题行识别）；两者均无时报错退出、禁止编造（E31）；用户显式指定优先于自动识别。
   考核形式/试卷结构仅用户主动提供时传入（--exam-form/--exam-info），未提供则省略并注明"基于成绩数据推断"，禁止编造与占位；输出文件已存在时确认覆盖（非交互环境自动中止，重跑加 `--yes`）。
3. **命名规则**：单班级 `{课程名}_成绩分析报告.docx`；多班级 `{课程名}_多班级成绩分析报告.docx`。
4. **图表**：单班级 3 张/多班级最多 6 张；单类别占比≥95%或100%/0%时跳过饼图改文字；matplotlib 不可用或无中文字体时降级纯表格（不阻塞）；参数见 report-reference.md 第五节与 report-format-spec.md。
5. **禁止占位符**：用户未提供的字段（如授课教师）**整行省略**，禁止"[待填写]"占位；五连问不追问教师姓名（敏感，主动提供才填入）。
6. 无 python-docx 时自动降级最小可用 docx（E20），不中断交付。

### 步骤6 扩展层：知识点达成度与追问下钻

- **追问与下钻（Agent 原生，不改变报告文件）**：报告交付后，用户可就 `report.json` 自由追问——"2303 班期末为什么低""哪些人只是期末拖后腿""把 K03 薄弱名单给我""如果平时占 50% 会怎样"。回答只能引用 `report.json` / `diagnosis` / `learners` / `history_comparison` 中已有的字段，逐条带证据（记录号、统计量或知识点编号），**不得重算、不得引入外部数据**；超出数据范围时明确说"报告里没有这个字段"，按 E33 降级。这是与 Excel/教务系统最本质的差别：同一份事实源可被追问，而不是再手工做一张表。
- **启用条件**：用户提供知识点映射表（知识点—考核环节/题号—分值）时启用；未提供时整体跳过，第四章注明"未提供知识点映射表，本节按通用层次分析"（E17）。
- **执行与产出**：按 `references/knowledge-map-template.md` 解析，计算分知识点得分率（<60% 判薄弱）；薄弱清单并入第六章（三），第七章建议挂靠知识点编号（如 [K01]）。

### 步骤7 复查闭环（后台执行，不在报告中展示）

```bash
python3 scripts/stats.py verify report.json <原始数据文件...>   # 多班级：逐文件+逐班+总体比对
```

- 数字不一致 → exit 3 打印差异，修正重生成；一致 → 对话中告知"✓ 数字一致性校验通过"，**不写入报告正文**。
- 复查通过且报告交付后，可按需清理**本次运行在 `.grade-tmp/` 中生成的文件**；不删除目录、不删除用户其他文件，无法确认归属时保留并告知路径（用户需保留 report.json 做 `--history` 对比时先复制再清理）。

## 专业适配（通信/电子信息）

默认流程不变；面向通信工程、电子信息工程等专业，`references/telecom-adaptation.md` 提供：

- **课程类型权重预设**（理论课/实验课/课程设计），只作为五连问的提问起点，最终以用户教学大纲为准；
- **工程教育认证指标点映射示例**（课程目标→毕业要求指标点→支撑环节）与达成度阈值口径，并明确"课程目标达成度不等于毕业要求达成度"；
- **典型知识点命名**（K1–K8）与实验多次取平均、缺做/免修、合班上课等数据坑；
- **交付后追问模板**（目标达成、实验弱项、薄弱名单、权重模拟、复诊）。

专业适配只改预设与术语，不改统计口径、证据层级与交付边界。

## 示例文件与可测试性（示例不是用户数据）

> **示例数据声明**：本技能附带的 `anonymized_sample.csv`、`sample_report.json`、`sample_dashboard.html` 均为脱敏演示样例，**不是真实学生成绩，也不是用户应提交的数据**。它们只用于自检与版式演示；实际分析必须使用用户自己提供的成绩文件，禁止把示例数据当作真实成绩生成或交付报告。

- 演示输入：`scripts/anonymized_sample.csv`（脱敏样例，含标题行；仅用于验证工具链）。
- 演示输出：`scripts/sample_report.json`（上述演示输入的对应输出，供 verify 演示与回归比对；时间戳会变，数字应与重算一致）。
- 自检：`python3 scripts/stats.py --selftest`（54 组断言，含 preflight/备注行/构成解析/严格加权口径/看板结构与分区编号/诊断算法/序号断号/原始与纳入人数口径/个体画像与预警名单/课程大纲达成度与名称列/Word大纲自动读取/段落式大纲/散文式章节提纲/知识点列与长表/知识点覆盖率按编号匹配/宽表长表合并去重/过程性列与独立过程表/上期三种输入/字母前缀学号/文件名兜底/示例输出新鲜度/过程数据并集与越界隔离/预警截断标注/单班标签与跨模式匹配/输出路径安全校验/百分比与相关系数统一舍入）；预扫描：preflight 子命令；数字复查：verify 子命令。
- 演示看板：`assets/sample_dashboard.html`（由同一演示输入生成，仅供查看版式，单文件离线可开）。

## 边界与拒绝话术

越权行为识别与拒绝话术见 `references/edge-cases.md`"边界与拒绝话术"节。

## 降级摘要

全部降级场景与处理动作见 `references/edge-cases.md`（E01–E42）。核心原则：依赖缺失均降级不中断，降级后对话中提示用户；**脏数据先隔离再计算**（见总则5/E25）；**先预扫描再提问**（步骤0，失败按 E33 降级为手工五连问）。

## 触发设计

- 触发："帮我生成课程成绩分析报告" / "合并分析两个班的成绩" / "做个学情看板" / "这批学生的问题出在哪" / "哪些知识点薄弱" / "出勤和作业情况如何" / "跟上学期比怎么样" / "2303 班期末为什么低" 等；不触发：录入成绩、改分数、做 Excel 表格。
- 电信/通信专业课：先读 `references/telecom-adaptation.md`（课程类型权重预设、工程教育认证指标点映射、典型知识点命名与追问模板），跨班级完整示例见 `references/examples/telecom.md`。
- 完整例句（中英对照+不触发清单）见 `references/trigger-examples.md`。
### 报告内容随材料自适应（硬性）

报告**只呈现有数据支撑的分析**：未提供知识点得分时，知识点一节只列提纲、不给分数；未提供过程性数据、上期结果时，不生成对应章节。第一章固定写“本次输入为：…；未提供：…，报告不呈现对应分析”。任何缺数据时都不要用环节权重反推知识点分数。
