#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_DIR="$HOME/AI/minicpm-agent-stack"
REPO_NAME="minicpm-agent-stack"
BRANCH="main"

cd "$PROJECT_DIR"

echo "=========================================="
echo "       MiniCPM Agent Stack GitHub 发布"
echo "=========================================="

# 1. 检查工具和登录状态
for cmd in git gh; do
    command -v "$cmd" >/dev/null 2>&1 || {
        echo "[错误] 缺少命令：$cmd"
        exit 1
    }
done

gh auth status

OWNER="$(gh api user --jq .login)"
FULL_REPO="$OWNER/$REPO_NAME"
REPO_URL="https://github.com/$FULL_REPO.git"

echo
echo "[1/6] GitHub 账号：$OWNER"
echo "[2/6] 检查项目忽略规则..."

# 2. 写入安全忽略规则，避免重复追加
if ! grep -q "# AI-PROJECT-SECURITY-RULES" .gitignore 2>/dev/null; then
cat >> .gitignore <<'EOF'

# AI-PROJECT-SECURITY-RULES
.env
.env.*
!.env.example
*.pem
*.key
*.p12
*.pfx
*_secret*
*_credentials*
secrets/
credentials/

# Model weights
*.gguf
*.ggml
*.safetensors
*.ckpt
*.pt
*.pth
*.onnx
*.model
models/*
!models/README.md

# Runtime data
data/
datasets/
uploads/
storage/
volumes/
prometheus_data/
grafana_data/
logs/
*.log
*.sqlite
*.sqlite3
*.db

# Python and cache
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
.ruff_cache/
.venv/
venv/
.cache/
cache/

# IDE and temporary files
.idea/
.vscode/
*.swp
*.swo
.DS_Store
Thumbs.db
EOF
fi

# 3. 初始化仓库
echo "[3/6] 检查本地 Git 仓库..."

if [[ ! -d .git ]]; then
    git init
fi

git branch -M "$BRANCH"

if [[ -z "$(git config user.name || true)" ]]; then
    git config user.name "$OWNER"
fi

if [[ -z "$(git config user.email || true)" ]]; then
    read -rp "请输入 Git 提交邮箱: " GIT_EMAIL
    git config user.email "$GIT_EMAIL"
fi

# 4. 创建或检查 GitHub 私有仓库
echo "[4/6] 检查 GitHub 远程仓库..."

if gh repo view "$FULL_REPO" >/dev/null 2>&1; then
    echo "仓库已存在：$FULL_REPO"
else
    echo "正在自动创建 GitHub 私有仓库..."
    gh repo create "$FULL_REPO" \
        --private \
        --description "MiniCPM Agent Stack - Local LLM Agent Platform"
fi

if git remote get-url origin >/dev/null 2>&1; then
    CURRENT_REMOTE="$(git remote get-url origin)"
    echo "检测到已有 origin：$CURRENT_REMOTE"

    if [[ "$CURRENT_REMOTE" != "$REPO_URL" ]]; then
        echo "[警告] 当前远程地址与目标仓库不一致。"
        read -rp "是否将 origin 改为 $REPO_URL？(yes/no): " CHANGE_REMOTE
        [[ "$CHANGE_REMOTE" == "yes" ]] || exit 1
        git remote set-url origin "$REPO_URL"
    fi
else
    git remote add origin "$REPO_URL"
fi

# 5. 添加文件并进行安全检查
echo "[5/6] 检查待上传文件..."

git add -A

if git diff --cached --name-only | grep -Ei \
'(^|/)(\.env($|\.)|id_rsa|id_ed25519|credentials|secrets)(/|$)|\.(pem|key|p12|pfx)$'; then
    echo "[错误] 发现疑似敏感文件，停止发布！"
    exit 1
fi

# 检查待提交文件是否超过 GitHub 单文件 100MB 限制
while IFS= read -r -d '' file; do
    if [[ -f "$file" ]]; then
        size=$(stat -c%s "$file")
        if (( size > 100 * 1024 * 1024 )); then
            echo "[错误] 文件超过 100MB：$file"
            exit 1
        fi
        if (( size > 50 * 1024 * 1024 )); then
            echo "[警告] 大文件超过 50MB：$file"
        fi
    fi
done < <(git diff --cached --name-only -z)

echo
echo "========== 本次待提交文件 =========="
git status --short

echo
echo "请确认以上文件不包含真实密码、API Key、模型权重或个人数据。"
read -rp "确认创建提交并推送？输入 yes 继续: " CONFIRM

if [[ "$CONFIRM" != "yes" ]]; then
    echo "已取消。"
    exit 0
fi

# 6. 提交并推送
echo "[6/6] 提交并推送 GitHub..."

if ! git diff --cached --quiet; then
    git commit -m "Initial commit: MiniCPM Agent Stack"
else
    echo "没有新的文件需要提交。"
fi

git push -u origin "$BRANCH"

echo
echo "=========================================="
echo "          GitHub 发布完成"
echo "=========================================="
echo "仓库地址：https://github.com/$FULL_REPO"
echo "仓库类型：Private"
echo "分支：$BRANCH"
echo "=========================================="
