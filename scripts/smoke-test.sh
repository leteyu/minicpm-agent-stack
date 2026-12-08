#!/bin/sh
# 冒烟测试：检查模型服务、技能服务、以及从上传到复核的完整链路。
set -u
LLM="http://127.0.0.1:${LLM_PORT:-8010}"
RUN="http://127.0.0.1:${RUNNER_PORT:-8020}"
AUTH=""; [ -n "${LLAMA_API_KEY:-}" ] && AUTH="Authorization: Bearer ${LLAMA_API_KEY}"
RAUTH=""; [ -n "${RUNNER_TOKEN:-}" ] && RAUTH="Authorization: Bearer ${RUNNER_TOKEN}"
SAMPLE="$(dirname "$0")/../skills/course-grade-diagnosis/scripts/anonymized_sample.csv"
fail=0
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$1"; fail=1; }

echo "[1] 模型服务 $LLM"
curl -fsS "$LLM/health" >/dev/null 2>&1 && ok "/health" || bad "/health 不通（模型可能仍在加载：docker compose logs -f llm）"
r=$(curl -fsS -H "Content-Type: application/json" ${AUTH:+-H "$AUTH"} "$LLM/v1/chat/completions" \
  -d '{"model":"MiniCPM5-15B-A2.5B","messages":[{"role":"user","content":"用一句话说你好"}],"max_tokens":64,"chat_template_kwargs":{"enable_thinking":false}}' 2>&1)
echo "$r" | grep -q '"choices"' && ok "chat/completions 有返回" || bad "chat/completions 失败: $(echo "$r" | head -c 200)"

echo "[2] 技能服务 $RUN"
curl -fsS "$RUN/healthz" >/dev/null 2>&1 && ok "/healthz" || bad "/healthz 不通"
if [ -f "$SAMPLE" ]; then
  r=$(curl -sS ${RAUTH:+-H "$RAUTH"} -F "files=@$SAMPLE" -F semester=冒烟测试 "$RUN/api/grade/analyze")
  echo "$r" | grep -q '"verify_match": true' && ok "上传→统计→Word→复核 全链路通过" || bad "全链路失败: $(echo "$r" | head -c 300)"
else
  bad "找不到样例 $SAMPLE"
fi
exit $fail
