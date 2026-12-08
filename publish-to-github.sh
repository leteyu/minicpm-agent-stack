#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_DIR="$HOME/AI/minicpm-agent-stack"
REPO_NAME="minicpm-agent-stack"
BRANCH="main"

cd "$PROJECT_DIR"

echo "=========================================="
echo "       MiniCPM Agent Stack"
echo "       GitHub 公开仓库一键构建"
echo "=========================================="

# 1. 检查环境
for cmd in git gh; do
    command -v "$cmd" >/dev/null 2>&1 || {
        echo "[错误] 缺少工具：$cmd"
        exit 1
    }
done

gh auth status

OWNER="$(gh api user --jq .login)"
FULL_REPO="$OWNER/$REPO_NAME"
REPO_URL="https://github.com/$FULL_REPO.git"

echo
echo "[1/7] GitHub 账号：$OWNER"
echo "[2/7] 配置安全忽略规则..."

# 2. .gitignore
if ! grep -q "# AI-PROJECT-SECURITY-RULES" .gitignore 2>/dev/null; then
cat >> .gitignore <<'EOF'

# AI-PROJECT-SECURITY-RULES

# Environment and credentials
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

# 3. 初始化 Git
echo "[3/7] 初始化 Git..."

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

# 4. 创建 GitHub 公开仓库
echo "[4/7] 检查 GitHub 仓库..."

if gh repo view "$FULL_REPO" >/dev/null 2>&1; then
    echo "仓库已存在：$FULL_REPO"

    VISIBILITY="$(gh repo view "$FULL_REPO" --json visibility --jq .visibility)"

    if [[ "$VISIBILITY" != "PUBLIC" ]]; then
        echo "正在将现有仓库调整为公开..."
        gh repo edit "$FULL_REPO" \
            --visibility public \
            --accept-visibility-change-consequences
    fi
else
    echo "正在创建公开仓库..."
    gh repo create "$FULL_REPO" \
        --public \
        --description "MiniCPM Agent Stack - Local LLM Agent Platform"
fi

# 5. 配置远程仓库
echo "[5/7] 配置 Git 远程地址..."

if git remote get-url origin >/dev/null 2>&1; then
    CURRENT_REMOTE="$(git remote get-url origin)"
    echo "当前 origin：$CURRENT_REMOTE"

    if [[ "$CURRENT_REMOTE" != "$REPO_URL" ]]; then
        read -rp "是否将 origin 修改为 $REPO_URL？(yes/no): " CHANGE_REMOTE
        [[ "$CHANGE_REMOTE" == "yes" ]] || exit 1
        git remote set-url origin "$REPO_URL"
    fi
else
    git remote add origin "$REPO_URL"
fi

# 6. 添加文件和安全检查
echo "[6/7] 添加项目文件..."

git add -A

echo
echo "========== 待提交文件 =========="
git status --short

echo
echo "========== 敏感文件检查 =========="

if git diff --cached --name-only | grep -Ei \
'(^|/)(\.env($|\.)|id_rsa|id_ed25519|credentials|secrets)(/|$)|\.(pem|key|p12|pfx)$'; then
    echo "[错误] 发现疑似敏感文件，停止发布！"
    exit 1
fi

echo
echo "========== 大文件检查 =========="

while IFS= read -r -d '' file; do
    if [[ -f "$file" ]]; then
        size=$(stat -c%s "$file")
        if (( size > 100 * 1024 * 1024 )); then
            echo "[错误] 文件超过 100MB：$file"
            exit 1
        elif (( size > 50 * 1024 * 1024 )); then
            echo "[警告] 文件超过 50MB：$file"
        fi
    fi
done < <(git diff --cached --name-only -z)

echo
echo "=========================================="
echo "即将发布到 GitHub 公开仓库："
echo "https://github.com/$FULL_REPO"
echo "=========================================="
echo "公开仓库意味着任何人都可以查看和克隆。"
echo "请确认代码中没有密码、API Key、个人数据。"
read -rp "确认继续？输入 yes: " CONFIRM

if [[ "$CONFIRM" != "yes" ]]; then
    echo "已取消发布。"
    exit 0
fi

# 7. 提交并推送
echo "[7/7] 提交并推送..."

if ! git diff --cached --quiet; then
    git commit -m "Initial commit: MiniCPM Agent Stack"
else
    echo "没有新的文件需要提交。"
fi

git push -u origin "$BRANCH"

echo
echo "=========================================="
echo "         GitHub 发布成功"
echo "=========================================="
echo "仓库：https://github.com/$FULL_REPO"
echo "可见性：PUBLIC"
echo "分支：$BRANCH"
echo "=========================================="

gh repo view "$FULL_REPO" --web
