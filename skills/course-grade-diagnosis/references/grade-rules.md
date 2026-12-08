<!-- 加载时机：步骤4 加载，步骤0/步骤3 参数引用 -->

# 成绩构成规则表

## 构成项与默认比例

| 构成项 | 默认比例 | 校验规则 |
|--------|----------|----------|
| 平时成绩 | 40% | 0–100 分 |
| 实验成绩 | 0% | 0–100 分（可为0） |
| 期末成绩 | 60% | 0–100 分 |

**校验规则：**
- 三项比例和必须 = 100%，否则报告偏差并请用户确认/修正（依据：通行教学统计口径，可通过 CLI 覆盖）。
- 各项值必须在 0–100 范围内。
- **越界值处理策略 = 剔除不参与计算**：超出 0–100 的成绩值剔除出统计计算集（先隔离再计算），单列脏数据附录（dirty_data_appendix）呈现；统计量仅基于干净子集（edge-cases E25）。
- 非数值记录（如"缺考""A+"）按缺失处理；"数字+单位"（如"80分"）自动提取数值。
- 某项比例为 0 时不出该构成项相关统计。

## 异常阈值表

| 阈值项 | 默认值 | 依据 | 命中处理 |
|--------|--------|------|----------|
| 优秀线 | ≥90 分 | 通行教学统计口径，需改 `SCHOOL` 常量 | 标注优秀人数与比例 |
| 及格线 | ≥60 分 | 通行教学统计口径，需改 `SCHOOL` 常量 | 区分及格/不及格 |
| 不及格率预警 | >15% | 通行预警口径，需改 `SCHOOL` 常量 | 标"⚠需教师说明/关注" |
| 平时-期末均值差预警 | >15 分 | 教学一致性经验口径，需改 `SCHOOL` 常量 | 标"⚠需教师说明/关注" |
| 双峰分布判定 | 两峰间距 ≥20 分且谷深 ≥30% | 分布形态经验口径，需改 `SCHOOL` 常量 | 标"⚠需教师说明/关注" |
| 样本量提示 | <30 条 | 小样本统计惯例 | 提示"统计意义受限，仅供趋势参考" |
| 全满分/全零分 | 全班极值比为 1.0 或无分布 | 异常经验口径 | 标"⚠需教师说明/关注" |
| 缺失率预警 | 任一构成项缺失 >10% | 数据质量经验口径 | 标"⚠需教师说明/关注" |

## 考核质量量化指标（stats.py 确定性计算）

| 指标 | 计算方法 | 判定档位（教学测量学通行口径，需改 `SCHOOL` 常量） | 报告呈现 |
|------|----------|----------|----------|
| 难度系数 P | P = 均值 / 满分(100)，分构成项输出（final_p/total_p 等） | ≥0.85 偏易；0.70–0.85 适中；0.60–0.70 偏难；<0.60 过难 | 第二章量化分析段（优先用期末 P，无期末列时用加权总分 P） |
| 区分度指数 D | 27%高低分组法：D = (高分组均值 − 低分组均值) / 满分(100)，基于加权总分；分组人数 k = max(1, round(n×0.27))；n<2 时不计算（null） | ≥0.40 优秀；0.30–0.40 良好；0.20–0.30 尚可；<0.20 差 | 第二章量化分析段；D<0.20 触发第五章诊断规则（与分数段集中度规则并列） |
| 纵向对比 | --history 提供上期 report.json，对比均值/及格率/优秀率/人数变化（总体+分班：先按班级名、再按班号匹配；单班上期用 `class_label` 或逐生学号重叠推断班级通道） | 两次构成比例不一致时注明"仅供趋势参考"；人数变化/班级 unmatched 时置 `composition_changed=true`，总体均值不得直接作进退步结论，改用 `overall_matched`（两期均有总分的学生） | 第三章"（四）与上次考核纵向对比"小节；无法对比时降级跳过（edge-cases E22）；上期文件缺失/不可识别时 stderr 警告 |

## 图表信息量规则

- **极端饼图跳过**：及格/不及格单类别占比 ≥95%（含 100%/0%）时不生成饼图，改为文字说明（占比高度集中，饼图信息量过低）；表/图编号自动顺延。

## stats.py 输出字段速查（report.json）

| 字段 | 含义 |
|------|------|
| mode | `single_class` 单班级 / `multi_class` 多班级 |
| classes | 多班级模式下各班独立统计 |
| overall | 总体统计（**合并后重新计算，非各班均值简单平均**） |
| class_comparison | 班级对比：均值差 >5 分判定差异显著；某班不及格率 > 总体 +10% 单独预警 |
| difficulty | 难度系数 P（均值/满分，分构成项，判定档位见上表） |
| discrimination | 区分度指数 D（27%高低分组法，n<2 时为 null） |
| history_comparison | 提供 `--history` 时输出（总体+分班变化量、`composition_changed`/`composition_note`、`overall_matched` 同批学生口径；无法对比时 available=false+reason 降级） |
| normalization / non_numeric / anomalies / missing | 数据质量：全角归一化摘要 / 非数值明细（前5条） / 超范围异常（前5条） / 缺失统计 |
| total_records / dirty_records_excluded / data_completeness | 原始记录总数 / 剔除脏数据的记录数（去重） / 数据完整性（有脏数据、缺失或序号断号时为"不完整"，报告禁止写"数据完整有效"） |
| dirty_data_appendix | 脏数据附录（学号/列名/原值/原因/处置，最多20条明细），越界值已剔除不参与任何统计量 |
| duplicate_student_ids / duplicate_sequence | 学号查重 / 序号查重（仅检测报告不删记录，前5组明细） |
| sequence_gaps | 序号断号：count/missing[]/min/max/record_count；`count>0` 说明记录可能被删行或漏读，报告须先提示核对名单 |
| total_consistency | 总成绩列与分项加权重算一致性（容差1分；checked/inconsistency_count/max_diff/skipped_incomplete/前5条明细；仅比对分项齐全的记录；报告以分项重算值为准） |
| name_issues | 姓名异常检测（缺失/零宽字符/特殊符号/全角空格，仅提示不修改） |
| course_name / course_name_source | 课程名（标题行优先，如"数据结构期末成绩（计科2101班）"→"数据结构"；优先取《…》书名号，否则剥离括号/班级名/学年学期词/考核词；**标题行无结果时回退文件名**，去除"期末/成绩/模拟数据/汇总"等噪声词）；未识别为 null；source 标注"数据文件标题行"/"文件名"/未识别原因 |
| course_name_candidates | 多文件识别到不同课程名时的候选清单（采用首个，stderr 提示核实，E32） |
| weighted_excluded | 未纳入加权总分统计的记录（分项缺失/越界）：count/details（学号+缺失项+missing_detail，如"实验(越界120)"、"期末(缺失/非数值)"）/note；加权总分只对全部启用分项齐全的记录计算 |
| composition_note | 某启用分项在数据中整列缺失时，按剩余分项占比归一化到 100% 的说明；无整列缺失为 null |
| student_id_issues | 学号格式异常：count/main_length/details（含首尾空格/字母夹在数字中的非数字字符/位数异常）。字母前缀学号（如 BB230301）属合法形式不报；位数按字母前缀分组比对众数 |
| class_column_issues / class_name_variants | 多文件模式班级列与文件归属不一致的条数与明细 / 归并后同班不同写法 |
| aux_rows_skipped | 被剔除的表尾备注/说明/合计行数（不属于学生记录，不计入 total_records，剔除行文本见 normalization 排除项之外的内部 notes，E33） |
| diagnosis | 结构诊断：components/correlation/stacking/shape/class_effect/findings/prescriptions/readiness（口径见下节；看板与 docx 共用） |

## preflight 子命令字段

`python3 scripts/stats.py preflight <file...> [--class-col 班级]` 只读数据、不写 `.grade-tmp`，用于五连问前预填：

| 字段 | 含义 |
|------|------|
| course_name / course_name_source / course_name_candidates | 同 report.json，预扫描阶段即可给出 |
| semester_hint | 从标题行/文件名推断的学年学期（如"2025-2026学年第一学期"），无则 null |
| mode_hint | `multi_class`（多文件或单文件多班）/ `single_class` |
| class_names / class_count / class_counts | 班级名、班级数、各班记录数 |
| suggested_composition | 从表尾备注/标题行解析出的构成比例 {usual_pct, experiment_pct, final_pct, source}，合计须=100，否则 null |
| default_composition | 通用默认 40/0/60（suggested 缺失时使用） |
| record_count | 学生记录数（已剔除备注行） |
| class_col | 自动识别的班级列名；文件中无班级列时为 null |
| files[] | 每个文件：file/sheet/record_count/header_row/columns/title_text/class_names/class_counts/class_label/class_missing/notes_skipped/warnings（class_label = 该文件归属班级，按“文件名→标题行→班级列众数”推断，与 stats 分组同源；class_missing = 班级列空值条数，统计时归入「未填写班级」） |
| warnings | 课程名冲突/未识别、学期冲突、班级列空、班级人数≤2、多文件构成不一致等提示 |

## 学情诊断字段（diagnosis，看板与 docx 共用）

`stats.py stats` 输出中的 `diagnosis`（多班级模式在顶层与 `overall` 内各一份）只做描述与规则判定，不改变统计口径：

| 字段 | 含义 |
|------|------|
| components[] | 各启用分项的占比/有效人数/均值/标准差/范围/与总分相关 r 及等级 |
| correlation | 分项之间及分项与总分的 Pearson 相关矩阵（完整记录；样本 <3 时为空） |
| stacking | 及格线下方 5 分带（55–60）的人数/占比/是否堆积（人数≥3 且占比≥10%） |
| shape | 总分分布的偏度/峰度/形态标签（\|skew\|≥0.5 判定偏斜） |
| class_effect | 人数≥5 的班中取均分差距最大两班，输出均值差与 Cohen's d（仅多班级） |
| findings[] | 发现列表：id/layer/severity/title/claim/evidence[]/action |
| prescriptions[] | 处方：target/action/basis/indicator/time（由 findings 映射，不重复造结论） |
| readiness | 证据层级（L1–L5）、已具备项与可选增强项（"补什么可解锁"） |

### 发现规则（findings）

| 编号 | 证据层级 | 触发条件 | 严重度 |
|------|----------|----------|--------|
| F1 | L1 | 存在未纳入加权统计/缺失/越界记录 | medium |
| F2 | L2 | 区分度 D < 0.20 | high |
| F3 | L2 | 0.20 ≤ D < 0.30 | medium |
| F4 | L2 | 55–60 分带人数≥3 且占比≥10% | high |
| F5-{usual/experiment/final} | L2 | 分项有效人数≥5 且与总分 r < 0.20 | medium |
| F6 | L2 | 偏度 \|skew\| ≥ 0.5（右偏 low / 左偏 medium） | low/medium |
| F7 | L2 | 既有"双峰分布预警"命中 | medium |
| F8 | L1 | 总成绩列与分项重算不一致（仅比对分项齐全记录） | medium |
| F9 | L2 | 难度 P ≥0.85 或 <0.60 | info |
| F10 | L2 | 班际 \|Cohen's d\| ≥ 0.5（仅多班级） | medium |
| F11 | L2 | 70–89 分合计占比 ≥75%（中段集中） | medium |
| F12 | L2 | 优秀率 <5% 且及格率 ≥85% | info |

### 证据层级（readiness）

| 层级 | 名称 | 数据来源 | 能回答的问题 |
|------|------|----------|--------------|
| L1 | 结果性证据 | 成绩表（总分/分项） | 分数分布、及格/优秀、数据质量 |
| L2 | 结构性证据 | 分项成绩 | 分项结构、相关、区分度、及格线堆积、班际位置 |
| L3 | 目标达成证据 | 课程大纲/课程目标 | 目标达成度、支撑强度 |
| L4 | 过程性证据 | 作业/考勤/实验完成度等列 | 过程与结果是否一致、预警 |
| L5 | 主观证据 | 学情问卷/访谈（可选） | 动机、体验、困难点 |

只有一份成绩表时**最高到 L2**；报告与看板必须按实际层级说明"能得出什么、不能得出什么"。

## 分数段分布

- 桶宽：10 分（依据：教务常用分段，需改 `SCHOOL` 常量）。
- 分段：[0,10), [10,20), ..., [90,100]。
- 优秀段单独统计 ≥90 人数比例。

## 课程目标达成度（attainment，可选）

提供 `--syllabus`（按 `references/syllabus-template.md` 填写）时输出 `attainment`：

| 字段 | 说明 |
|------|------|
| `objectives[]` | 目标编号/描述/环节权重/达成度/达成率/评价/样本数 |
| `knowledge_points[]` | 知识点编号/名称/对应目标/环节权重/得分率/及格率/评价；未映射权重者 mean=null |
| `coverage` | 目标数/知识点数/已映射知识点数 |
| `warnings` | 权重归一、目标缺分项、知识点指向不存在目标、知识点未给环节等 |
| `source` | 大纲文件名；`method` 固定为"环节级映射"说明 |

- 方法：按大纲“考核环节:权重”加权学生分项得分（`usual/experiment/final`）；**没有题级得分，不能定位到单题**。
- 输入：`.docx/.xlsx/.csv/.md/.txt` 均可（`.md/.txt` 走模板表；Word/Excel 自动找“目标编号/课程目标”与“知识点”表头）。支撑环节只写名称未写数字时：若大纲某处写了总评构成（如“平时30%+实验30%+期末40%”“平时×0.4＋期末×0.6”），按构成比例分配到所列环节；否则均分，并在 warnings 注明。段落式目标（“目标1（…）：描述”）且全篇没有目标—环节映射时，按总评构成统一映射到全部目标，并注明“统一映射”，不制造目标间差异。散文式大纲常见“教学内容与学时分配”表（章节/主要内容/学时）而无知识点分值：只提取章节提纲（id/名称/学时），weights 留空、不计算得分率，也不写入 F15/F16 的薄弱结论。
- 达成度 = 加权均分（0–100）；≥70 记“达成”、60–70“基本达成”、<60“未达成”；达成率 = 该目标得分≥60 的学生占比。
- 权重合计偏差 >2% 自动归一并在 warnings 提示；未知环节视为解析错误，整份大纲跳过（E37），统计与报告主流程继续。
- 提供大纲后 readiness 升到 **L3**（目标达成），并生成 F14（目标未达成/偏低）、F15（知识点薄弱）、F16（映射不完整）及对应处方。
- 未提供大纲时不得用分数段冒充达成度；报告固定注明“本节不计算课程目标达成度”。

## 个体画像字段（learners）

`learners` 由 `learners.py` 生成，挂在单班 stats 与多班 out 上（多班为全年级合并画像）。

| 字段 | 说明 |
|------|------|
| `count` | 画像条数（= 记录数，含未纳入） |
| `class_label` | 单班班级名（来自文件名/标题行班号；无真班级标签时为空字符串）；多班为空 |
| `tiers` | 五层：拔尖/良好/达标/预警/未纳入，各含 count 与 ids（前60） |
| `watchlist` | 风险为高/中的前12人（只含纳入加权者），按风险分降序、总分升序 |
| `profiles` | 逐生画像：id/class/record/student_id/total/rank/percentile/level/risk/risk_label/flags/components/advice |
| `summary` | n_profiles/n_included/n_excluded/n_high_risk/n_medium_risk/n_fail/n_excellent/mean |

- 分层阈值：≥90 拔尖、80–89 良好、60–79 达标、<60 预警；无完整加权总分记"未纳入"。
- 风险分 0–100：总分<60 +50、60–64.9 +28；排名后20% +10；分项不及格每项 +10、明显低于班均每项 +6、分项极差≥25 +8；≥60 高、≥30 中、其余低。未纳入记 risk=0、risk_label="待核对"，不进预警名单。
- `record` 为原始数据行号（备注行剔除后按读取顺序），`id` 为 S+序号；核对时用 record/学号，不要把 id 当行号。
- 画像只依据成绩与分项结构，不做动机/参与/抄袭推断；建议只给教学动作，不作处分或标签依据。


## 可选数据字段（知识点 / 过程性 / 纵向复诊）

| 字段 | 位置 | 口径与阈值 |
|---|---|---|
| `knowledge.available` | report.json | 成绩表存在 `K1/K2/知识点1/单元2` 等列，或传入 `--kp-long` 时为 true |
| `knowledge.items[]` | report.json | 每个知识点的 `n/mean/std/min/max/pass_rate/r（与总分 Pearson）/by_class/weak` |
| `knowledge.weak` | report.json | 均分<60，或低于总体均分 10 分以上 → 薄弱；只作教学提示，不作处分依据 |
| `knowledge.coverage` | report.json | 大纲知识点与成绩表知识点的覆盖：`expected/covered/missing`（先比编号 K01=K1，再比名称包含） |
| `process.columns` | report.json | 识别到的过程列：`attendance/submit/experiment/assignment/…`；可来自成绩表列，也可来自 `--process` 独立表 |
| `process.index_mean` | report.json | 过程性指数 = 各过程列（百分制）加权均值的平均；缺列时按可得以列计算 |
| `process.at_risk` | report.json | 过程性预警记录（编号/班级/指数/标记/建议），报告最多展示前 25 人；`at_risk_count` 为全量人数，`at_risk_all` 为完整名单，`at_risk_truncated` 标注是否截断 |
| `process.coverage` / `process.quality` | report.json | 过程数据覆盖（total/parsed/missing/pct）与质量：越界（<0 或 >100）、1–5 之间量纲不明值隔离明细（`out_of_range_samples`），对齐成绩表 non_numeric 披露口径 |
| `process.corr_total` | report.json | 过程性指数与加权总分的 Pearson r；<0.2 视为“过程与成绩脱节” |
| `history_comparison.overall` | report.json | 上期/本期 count、mean、pass_rate、excellent_rate 与 delta；仅在样本构成一致、|Δ均分|≥3 时触发 F21 |
| `history_comparison.overall_matched` | report.json | 两期均有总分的同一批学生口径：count/mean/pass_rate/excellent_rate 与 delta；`composition_changed=true` 时 F21 只按此口径判下降 |
| `history_comparison.composition_changed` / `composition_note` | report.json | 人数变化或班级 unmatched → true，并在 docx/看板写明"样本构成不同，总体均值不宜直接比较" |
| `history_comparison.classes[]` | report.json | 班级名称匹配后的均值/及格率变化 |
| `history_comparison.students` | report.json | 逐人 `progress`（≥+3）/`decline`（≤-3）；仅上期为 report.json 时可用 |
| `history_comparison.knowledge` | report.json | 知识点均分变化（仅上期 json 有 knowledge 时） |
| `history_comparison.source_kind` | report.json | `json` / `docx` / `html`，决定逐人对比是否可用 |

**数据契约**：三类均为“可选增强”，缺失时对应章节/卡片不出现，绝不生成空表或用 0 填充；输入列名约定见 `references/evidence-contract.md`。
