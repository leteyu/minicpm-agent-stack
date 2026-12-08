SHELL := /bin/sh
-include .env
export

.PHONY: help init up down restart logs ps test pack version selftest clean-models

help:
	@echo "make init      生成 .env（首次）"
	@echo "make up        构建并启动全部服务（含自动下载模型）"
	@echo "make down      停止并移除容器（保留模型文件）"
	@echo "make logs      跟踪模型服务日志"
	@echo "make test      冒烟测试（模型 + 技能全链路）"
	@echo "make selftest  在容器内跑技能的 54 组自检"
	@echo "make pack      打包技能 zip 到 dist/"
	@echo "make version   查看 llama.cpp 镜像版本（需要 b12847 或更新）"

init:
	@[ -f .env ] && echo ".env 已存在" || { cp .env.example .env; sed -i "s/^PUID=.*/PUID=$$(id -u)/; s/^PGID=.*/PGID=$$(id -g)/" .env; echo "已生成 .env（PUID/PGID 已按当前用户填写）"; }

up: init
	docker compose up -d --build

down:
	docker compose down

restart:
	docker compose restart llm

logs:
	docker compose logs -f --tail=100 llm

ps:
	docker compose ps

test:
	@./scripts/smoke-test.sh

selftest:
	docker compose run --rm --no-deps -T skill-runner python /skills/course-grade-diagnosis/scripts/stats.py --selftest

pack:
	@./scripts/pack-skill.sh

version:
	docker run --rm --entrypoint /app/llama-server $${LLAMA_IMAGE:-ghcr.io/ggml-org/llama.cpp:server-cuda13} --version 2>&1 | head -3

clean-models:
	@echo "将删除 models/ 下的 .gguf 与 .part 文件，Ctrl+C 取消，回车继续"; read _; rm -f models/*.gguf models/*.part
