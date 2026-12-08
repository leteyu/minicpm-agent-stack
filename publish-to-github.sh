#!/usr/bin/env bash
set -Eeuo pipefail

# ==========================================
# MiniCPM Agent Stack 一键发布 GitHub
# ==========================================

PROJECT_DIR="$HOME/AI/minicpm-agent-stack"
BRANCH="main"

echo "=========================================="
echo "       AI 项目 GitHub 一键发布工具"
echo "=========================================="

# 1. 检查项目目录
if [[ ! -d "$PROJECT_DIR" ]]; then
    echo "[错误] 项目目录不存在：$PROJECT_DIR"
    exit 1
fi

cd "$PROJECT_DIR"

echo "[1/7] 检查 Git 环境..."

if ! command -v git >/dev/null 2>&1; then
    echo "正在安装 Git..."
    sudo dnf install -y git
fi

# 2. 创建安全 .gitignore
echo "[2/7] 检查 .gitignore..."

touch .gitignore

cat >> .gitignore <<'EOF'

# ===== AI 项目安全排除规则 =====

# 环境变量和密钥
.env
.env.*
!.env.example
*.pem
*.key
*.p12
*.pfx
secrets/
credentials/
*_secret*
*_credentials*

# 模型权重
*.gguf
*.ggml
*.safetensors
*.ckpt
*.pt
*.pth
*.onnx
*.model
*.bin

# 模型和缓存目录
models/*
!models/README.md
huggingface/
.cache/
cache/
transformers_cache/

# 运行数据
data/
datasets/
uploads/
storage/
volumes/
prometheus_data/
grafana_data/

# 日志和临时文件
*.log
logs/
tmp/
temp/
*.pid
*.sock

# Python
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
.ruff_cache/
.venv/
venv/
env/

# IDE
.idea/
.vscode/
*.swp
*.swo

# 系统文件
.DS_Store
Thumbs.db

# 数据库
*.sqlite
*.sqlite3
*.db

EOF

# 3. 初始化 Git
echo "[3/7] 初始化 Git..."

if [[ ! -d ".git" ]]; then
    git init
fi

git branch -M "$BRANCH"

# 4. 检查身份
echo "[4/7] 检查 Git 用户信息..."

if [[ -z "$(git config user.name || true)" ]]; then
    read -rp "请输入 Git 用户名: " GIT_NAME
    git config user.name "$GIT_NAME"
fi

if [[ -z "$(git config user.email || true)" ]]; then
    read -rp "请输入 Git 邮箱: " GIT_EMAIL
    git config user.email "$GIT_EMAIL"
fi

# 5. 添加文件
echo "[5/7] 添加项目文件..."

git add -A

echo
echo "========== 本次准备提交的文件 =========="
git status --short

echo
echo "========== 大文件检查 =========="

find . -type f -not -path './.git/*' \
    -size +50M -print || true

echo
echo "========== 敏感内容初步检查 =========="

if git diff --cached --name-only | grep -Ei \
    '(^|/)(\.env($|\.)|id_rsa|id_ed25519|credentials|secrets)(/|$)|\.(pem|key|p12|pfx)$'; then
    echo "[警告] 发现疑似敏感文件，请检查后再发布。"
    exit 1
fi

if git diff --cached --unified=0 | grep -Ei \
    '^\+[^+].*(api[_-]?key|access[_-]?token|secret[_-]?key|password)[[:space:]]*[:=][[:space:]]*["'\''][^"'\'']{8,}' \
    | head -20; then
    echo "[警告] 发现疑似密钥或密码内容。"
    echo "请检查上面的文件，确认没有真实凭据后再重新执行。"
    exit 1
fi

echo
echo "[重要] 请确认没有提交真实密码、API Key、用户数据或模型文件。"
read -rp "确认继续提交？(yes/no): " CONFIRM

if [[ "$CONFIRM" != "yes" ]]; then
    echo "已取消提交。"
    exit 0
fi

# 6. 提交
echo "[6/7] 创建 Git 提交..."

if git diff --cached --quiet; then
    echo "没有新的文件需要提交。"
else
    git commit -m "Initial commit: AI Agent Platform"
fi

# 7. 配置远程仓库
echo "[7/7] 配置 GitHub 远程仓库..."

if git remote get-url origin >/dev/null 2>&1; then
    REMOTE_URL="$(git remote get-url origin)"
    echo "检测到已有远程仓库：$REMOTE_URL"
else
    echo
    echo "请先在 GitHub 创建一个仓库。"
    echo "建议选择 Private（私有仓库）。"
    echo "不要勾选自动创建 README、License 或 .gitignore。"
    echo

    read -rp "请输入 GitHub 仓库地址: " REMOTE_URL

    if [[ -z "$REMOTE_URL" ]]; then
        echo "[错误] 仓库地址不能为空。"
        exit 1
    fi

    git remote add origin "$REMOTE_URL"
fi

echo
echo "开始推送到 GitHub..."

git push -u origin "$BRANCH"

echo
echo "=========================================="
echo "          GitHub 发布完成"
echo "=========================================="
echo "项目目录：$PROJECT_DIR"
echo "分支：$BRANCH"
echo "远程仓库：$(git remote get-url origin)"
echo
echo "后续更新可执行："
echo "git add -A"
echo 'git commit -m "Update project"'
echo "git push"
