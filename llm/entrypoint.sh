#!/bin/sh
# llama-server 启动封装：把可选项（鉴权、推测解码）按环境变量拼进命令行。
set -eu

BIN="${LLAMA_BIN:-/app/llama-server}"
MODEL="/models/${MODEL_FILE:?未设置 MODEL_FILE}"

[ -f "$MODEL" ] || { echo "[llm] 找不到模型文件: $MODEL（先运行 model-init）" >&2; exit 1; }

EXTRA=""
if [ -n "${LLAMA_API_KEY:-}" ]; then
  EXTRA="$EXTRA --api-key $LLAMA_API_KEY"
fi
if [ "${ENABLE_DSPARK:-0}" = "1" ]; then
  DRAFT="/models/${DRAFT_FILE:?未设置 DRAFT_FILE}"
  [ -f "$DRAFT" ] || { echo "[llm] 找不到草稿模型: $DRAFT" >&2; exit 1; }
  EXTRA="$EXTRA -md $DRAFT --spec-type draft-dspark --spec-draft-n-max ${SPEC_N:-7} --spec-draft-p-min 0 --n-gpu-layers-draft 99"
fi

# --min-p 0：模型卡说明 llama.cpp 默认 min_p=0.05 可能诱发重复，需显式关闭
# --jinja：使用模型自带聊天模板（工具调用需要）
# shellcheck disable=SC2086
exec "$BIN" \
  -m "$MODEL" \
  -a "${SERVED_MODEL_NAME:-MiniCPM5-15B-A2.5B}" \
  --host 0.0.0.0 --port 8080 \
  -ngl "${N_GPU_LAYERS:-99}" \
  -c "${CTX_SIZE:-32768}" \
  --parallel "${N_PARALLEL:-1}" \
  -fa on --min-p 0 --temp "${LLM_TEMP:-1.0}" --top-p "${LLM_TOP_P:-0.95}" \
  --jinja --metrics \
  $EXTRA ${LLAMA_EXTRA_ARGS:-}
