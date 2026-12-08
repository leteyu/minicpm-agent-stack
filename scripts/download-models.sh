#!/bin/sh
# 在 curlimages/curl 容器里运行：下载 GGUF（支持断点续传、已存在则跳过、校验 GGUF 魔数）。
set -eu

HF="${HF_ENDPOINT:-https://huggingface.co}"
mkdir -p /models

fetch() {
  repo="$1"; file="$2"; dest="/models/$file"
  if [ -f "$dest" ] && [ "$(head -c4 "$dest")" = "GGUF" ] && [ "$(wc -c < "$dest")" -gt 100000000 ]; then
    echo "[model-init] 已存在，跳过: $file"; return 0
  fi
  url="$HF/$repo/resolve/main/$file"
  echo "[model-init] 下载 $url"
  echo "[model-init] 进度可在宿主机查看: ls -lh models/  （下载中的文件为 *.part）"
  curl -fL -sS --retry 5 --retry-delay 5 -C - -o "$dest.part" "$url"
  if [ "$(head -c4 "$dest.part")" != "GGUF" ]; then
    echo "[model-init] 下载内容不是 GGUF（可能是网页或鉴权错误），已删除: $file" >&2
    rm -f "$dest.part"; exit 1
  fi
  mv "$dest.part" "$dest"
  echo "[model-init] 完成: $file"
}

fetch "${MODEL_REPO:?}" "${MODEL_FILE:?}"
if [ "${ENABLE_DSPARK:-0}" = "1" ]; then
  fetch "${DRAFT_REPO:?}" "${DRAFT_FILE:?}"
fi
echo "[model-init] 全部就绪"
