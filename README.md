# Qwen Local LLM Agent Platform

<p align="center">
  <strong>基于 Qwen 本地大模型的智能 Agent 应用平台</strong>
</p>

<p align="center">
  本地模型推理 · Agent 工作流 · Skill 技能调用 · 服务监控 · Docker 容器化部署
</p>

---

## 项目简介

本项目是一个基于本地大语言模型构建的 AI Agent 应用平台。

项目以 Qwen 系列模型为核心，通过 llama.cpp 提供本地模型推理能力，在此基础上构建 Agent 应用层、Skill 技能调用机制和配套的运行监控体系。

平台将大模型推理、任务处理、技能执行与系统监控进行整合，形成从模型服务到 Agent 应用，再到运行状态观测的完整技术链路。

项目重点不是单纯运行一个大模型，而是探索如何将本地大模型接入实际应用，通过 Agent 和 Skills 扩展模型的任务处理能力，并通过监控体系掌握服务运行状态。

## 核心技术栈

| 模块 | 技术 | 主要用途 |
|---|---|---|
| 基础环境 | Fedora / Linux | 项目运行环境 |
| 大语言模型 | Qwen3.5-4B | 本地大模型 |
| 模型格式 | GGUF | 模型量化与部署格式 |
| 推理引擎 | llama.cpp | 本地模型推理服务 |
| Agent 应用 | MiniCPM Agent Stack | Agent 应用与任务处理 |
| 技能执行 | Skill Runner | Skill 加载与调用 |
| 技能体系 | Skills | 扩展 Agent 任务能力 |
| 容器部署 | Docker Compose | 服务编排与部署 |
| 指标采集 | Prometheus | 监控指标采集 |
| 可视化 | Grafana | 监控数据展示 |
| 系统监控 | Node Exporter | 主机资源监控 |
| 容器监控 | cAdvisor | 容器运行指标采集 |
| GPU 监控 | GPU Exporter | GPU 资源监控 |
| HTTP 检测 | Blackbox Exporter | 服务可用性检测 |
| 告警 | Prometheus Alerting | 异常状态告警 |

## 系统架构

```mermaid
flowchart TB
    U["用户 / API 请求"]

    subgraph APP["Agent 应用层"]
        A["MiniCPM Agent Stack"]
        B["任务处理与调度"]
        C["上下文与结果处理"]
        A --> B --> C
    end

    subgraph SKILL["技能执行层"]
        D["Skill Runner"]
        E["本地 Skills"]
        F["技能执行结果"]
        D --> E --> F
    end

    subgraph MODEL["模型推理层"]
        G["Qwen3.5-4B GGUF"]
        H["llama.cpp"]
        I["本地模型推理 API"]
        G --> H --> I
    end

    subgraph MON["可观测性监控层"]
        J["Prometheus"]
        K["Grafana"]
        L["Node Exporter"]
        M["cAdvisor"]
        N["GPU Exporter"]
        O["Blackbox Exporter"]
        L --> J
        M --> J
        N --> J
        O --> J
        J --> K
    end

    U --> A
    B --> D
    F --> C
    B --> I
    I --> C
```

## 核心模块

### 1. Qwen 本地大模型部署

使用 Qwen3.5-4B GGUF 作为本地模型，通过 llama.cpp 提供模型推理服务。

主要涉及：

- GGUF 模型文件管理
- 量化模型部署
- llama.cpp 推理服务
- 模型 API 接入
- 本地推理服务运行管理

本地部署能够减少对外部模型 API 的依赖，并为 Agent 应用提供自主可控的模型推理环境。

### 2. Agent 应用层

基于 MiniCPM Agent Stack 构建 Agent 应用层，将模型能力接入具体任务处理流程。

主要职责：

- 接收用户请求
- 组织任务处理流程
- 调用模型完成推理
- 根据任务需要调用 Skills
- 整理和返回执行结果

### 3. Skill 技能调用系统

通过 Skill Runner 与本地 Skills 扩展 Agent 的任务处理能力。

核心组成：

- `skill-runner/`：技能运行与调用相关模块
- `skills/`：本地技能资源
- `reading/`：阅读相关技能
- `writing/`：写作相关技能
- `naming/`：命名相关技能
- `resolving/`：问题处理相关技能
- `exporting/`：导出相关技能
- `transferring/`：转换与传递相关技能

技能体系将不同任务能力模块化，使 Agent 可以根据任务需求调用相应技能，而不是将所有业务逻辑集中在一个提示词中。

### 4. Prometheus + Grafana 监控体系

通过 Prometheus 采集基础设施和服务运行指标，使用 Grafana 进行可视化展示。

监控组件：

| 组件 | 监控职责 |
|---|---|
| Prometheus | 指标采集、存储与查询 |
| Grafana | 监控仪表盘 |
| Node Exporter | 主机 CPU、内存、磁盘等指标 |
| cAdvisor | Docker 容器资源指标 |
| GPU Exporter | GPU 资源指标 |
| Blackbox Exporter | HTTP 等服务可用性检测 |

监控方向：

- 主机资源运行状态
- Docker 容器运行状态
- GPU 资源采集状态
- 模型 HTTP 健康检查
- 核心服务可用性
- 告警状态与异常排查

说明：具体监控目标和指标以实际部署配置及 Exporter 支持情况为准。

## 项目目录

```text
minicpm-agent-stack/
├── llm/                  # 大模型相关模块
├── skill-runner/         # Skill 运行与调用
├── skills/               # 本地技能资源
├── reading/              # 阅读相关技能
├── writing/              # 写作相关技能
├── naming/               # 命名相关技能
├── resolving/            # 问题处理相关技能
├── exporting/            # 导出相关技能
├── transferring/         # 转换与传递相关技能
├── scripts/              # 自动化脚本
├── models/               # 模型相关目录（模型权重不上传）
├── backups/              # 本地备份
├── docker-compose.yml    # Docker 服务编排
├── Makefile              # 常用任务入口
├── README.md             # 项目说明
└── publish-to-github.sh  # GitHub 发布脚本
```

实际目录以仓库当前文件为准。

## 部署环境

项目主要运行于 Linux 环境，使用 Docker Compose 管理相关服务。

基础环境：

- Linux / Fedora
- Git
- Docker Engine
- Docker Compose
- llama.cpp
- Python（按相关模块依赖安装）

## 部署说明

### 1. 克隆项目

```bash
git clone https://github.com/你的GitHub用户名/minicpm-agent-stack.git
cd minicpm-agent-stack
```

### 2. 检查配置文件

根据实际部署环境检查：

- Docker Compose 配置
- 模型服务地址
- 模型文件路径
- 服务端口
- 环境变量
- Skills 配置

不要将真实密码、API Key 或访问令牌提交到公开仓库。

### 3. 准备本地模型

将已下载的 Qwen GGUF 模型放入本地模型目录，并按照实际 llama.cpp 启动配置指定模型路径。

模型权重文件不包含在 GitHub 仓库中，需要单独获取。

### 4. 启动服务

如果当前部署配置已经准备完成，可以使用：

```bash
docker compose up -d
```

查看容器状态：

```bash
docker compose ps
```

查看服务日志：

```bash
docker compose logs -f
```

注意：具体启动方式以各服务的实际配置为准。

## 项目设计特点

**1. 本地化模型推理**

以 Qwen 本地模型为核心，结合 llama.cpp 构建模型推理服务。

**2. Agent 与 Skills 解耦**

通过 Skill Runner 和模块化 Skills 扩展任务能力，便于维护和增加新技能。

**3. 容器化部署**

使用 Docker Compose 管理相关服务，降低环境部署和维护成本。

**4. 可观测性建设**

通过 Prometheus、Grafana 和多种 Exporter 对基础设施、容器、GPU 及服务可用性进行监控。

**5. 模块化架构**

将模型推理、Agent 应用、技能执行和监控体系划分为不同模块，便于后续扩展。

## 后续优化方向

- 扩展更多本地模型和模型服务接入方式
- 完善 Agent 任务规划与技能路由
- 增加 Skills 管理和执行结果追踪
- 完善模型推理性能监控
- 优化模型服务健康检查与告警
- 增强服务日志和异常排查能力

## 安全说明

本仓库不应包含：

- `.env` 等真实环境配置
- API Key、Access Token
- 数据库密码
- SSH 私钥及证书
- 本地模型权重
- 个人数据和运行日志

请在公开仓库发布前检查 Git 提交历史，避免已经提交的敏感信息继续暴露。

---

## License

根据实际项目授权情况补充 License。
