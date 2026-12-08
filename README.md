# MiniCPM5 Agent Stack

一条命令部署：**MiniCPM5-15B-A2.5B（llama.cpp）+ 成绩分析技能服务**。

```
┌───────────────┐   OpenAI 兼容 API    ┌─────────────────────────┐
│ 手机 / PC 客户端 │ ───────────────────▶ │ llm   :8010  llama.cpp   │  ← GPU
│ (Cube Agent 等) │                      └─────────────────────────┘
│               │   上传成绩表 / 下载报告  ┌─────────────────────────┐
│               │ ───────────────────▶ │ skill-runner :8020       │  ← 技能脚本
└───────────────┘                      └─────────────────────────┘
        model-init：首次自动下载 GGUF（断点续传、校验、已存在则跳过）
```

## 快速开始

```bash
make up            # 生成 .env → 构建 → 下载模型 → 启动（首次下载较久）
make logs          # 等到出现 "server is listening"
make test          # 冒烟测试：模型有回复 + 上传样例成绩到复核全链路通过
```

- 模型 API：`http://<服务器IP>:8010/v1`，模型名 `MiniCPM5-15B-A2.5B`
- 成绩分析网页：`http://<服务器IP>:8020/`
- Fedora 开放端口：`sudo firewall-cmd --permanent --add-port=8010/tcp --add-port=8020/tcp && sudo firewall-cmd --reload`

## 从你现有的 minicpm5-server 切换

本项目沿用容器名 `minicpm5-server` 和端口 8010，需先停掉旧容器（模型文件不受影响）：

```bash
sudo docker stop minicpm5-server && sudo docker rm minicpm5-server
make up
```

之后手机端无需改地址，只需把模型名改为 `MiniCPM5-15B-A2.5B`。

## 配置（.env）

| 变量 | 说明 |
|---|---|
| `MODEL_FILE` | 默认 Q4_K_M 量化。想要更高精度可改 `MiniCPM5-15B-A2.5B-Q8_0.gguf`（显存要求更高） |
| `CTX_SIZE` | 上下文总长。显存不够先调小；`N_PARALLEL>1` 时会平均分给各槽位 |
| `ENABLE_DSPARK=1` | 开启推测解码（自动下载草稿模型）。量化模型接受率可能下降，可把 `SPEC_N` 降到 2 |
| `LLAMA_API_KEY` / `RUNNER_TOKEN` | 非可信网络务必设置 |
| `HF_ENDPOINT` | 国内可改镜像站，如 `https://hf-mirror.com` |
| `LLAMA_IMAGE` | 需要 llama.cpp **b12847 或更新**；`make version` 查看 |

> 注意：`*-LCO-GGUF`（如 Q4_K_M-LCO）是为 llama.cpp-omni 重打包的格式，**官方 llama.cpp 无法加载**，请使用 `MiniCPM5-15B-A2.5B-GGUF` 仓库里的文件。

## 模型使用提示（来自官方模型卡）

- 默认开启思考模式。要降低延迟（比如工具调用/小任务），请求里加 `"chat_template_kwargs": {"enable_thinking": false}`。
- 思考模式推荐 `temperature=1.0, top_p=0.95, min_p=0`；出现重复可加 `repetition_penalty=1.05`。服务端已默认设置，并显式 `--min-p 0`（llama.cpp 默认 0.05 可能诱发重复）。
- 多步工具调用时，建议把历史的 `reasoning_content` 一并传回。
- 已启用 `--jinja`（工具调用所需）和 `--metrics`（Prometheus 抓取 `http://<IP>:8010/metrics`；设置了 API key 时需带鉴权头）。

## 技能部署（Skill 兼容）

`skills/` 目录就是技能仓库，每个技能一个子目录、根部有 `SKILL.md`（与常见 Agent 的技能规范一致）：

```
skills/
└── course-grade-diagnosis/
    ├── SKILL.md          # 精简版，适合小模型；完整工作流在 references/workflow-full.md
    ├── scripts/          # stats.py、generate_docx.py、check_env.py …
    └── references/
```

- **新增技能**：把目录放进 `skills/`，`curl :8020/api/skills` 即可看到，无需重建镜像。
- **服务端执行**：`skill-runner` 只暴露成绩分析的固定流程（stats → 报告 → verify），参数不经 shell；
  上传文件、产物只存在内存盘，默认 60 分钟后自动删除；容器只读根文件系统、无特权。
- **不依赖模型**：老师直接用网页上传即可，数字由脚本算出并自动复核，小模型也不会算错。
- **分发给手机端**：`http://<IP>:8020/skills/course-grade-diagnosis.zip`（或 `make pack` 得到 `dist/*.zip`）。
- **API**：

```bash
curl -F "files=@2301班.csv" -F "files=@2302班.csv" \
     -F usual_pct=30 -F experiment_pct=30 -F final_pct=40 \
     -F semester="2026-2027学年第一学期" http://<IP>:8020/api/grade/analyze
```

多个文件 = 多个班级（班级名取自文件名里的“xx班”）；学期必填，系统不会编造。
`report.json` 含学号等中间数据，默认不提供下载（需要时设 `EXPOSE_JSON=1`）。

## 目录

```
docker-compose.yml   .env.example   Makefile
llm/entrypoint.sh            llama-server 启动封装（鉴权、推测解码按环境变量拼装）
scripts/download-models.sh   模型下载；smoke-test.sh；pack-skill.sh
skill-runner/                技能 HTTP 服务（仅标准库）
skills/                      技能仓库
models/                      GGUF 存放处（不进版本库）
```

## 排障

| 现象 | 处理 |
|---|---|
| `llm` 一直 starting | 首次加载慢，`make logs`；超过 5 分钟再看是否显存不足 |
| 显存不足 | 调小 `CTX_SIZE`；或换更小量化；`N_PARALLEL=1` |
| 启动报不认识的架构 | llama.cpp 太旧，`make version` 确认并升级 `LLAMA_IMAGE` |
| 容器里 `Permission denied`（Fedora） | 卷已带 `:z`；自行新增挂载时也要加 |
| 网页报“请填写学期” | 报告落款需要，必填 |
