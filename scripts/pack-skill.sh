#!/bin/sh
# 把 skills/<名字> 打成 zip（去掉缓存和中间文件），默认打包 course-grade-diagnosis。
set -eu
NAME="${1:-course-grade-diagnosis}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$ROOT/skills/$NAME/SKILL.md" ] || { echo "找不到 skills/$NAME/SKILL.md" >&2; exit 1; }
mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/$NAME.zip"
rm -f "$OUT"
( cd "$ROOT/skills" && find "$NAME" -type f ! -path '*/__pycache__/*' ! -path '*/.grade-tmp/*' | sort | zip -q "$OUT" -@ )
echo "已生成: $OUT"
