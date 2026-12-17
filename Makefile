# Capstone Day 28. Chạy trong WSL2/Linux/macOS (bash).
#   make init     sinh .env (bí mật ngẫu nhiên), kiểm .llm.env
#   make models   tải mô hình embedding vào ./models (make up tự gọi; đã có thì bỏ qua)
#   make up       dựng toàn bộ (idempotent): PROFILES=core để chỉ bật phần core; EMBED=vllm để dùng vLLM
#   make verify   tự kiểm các chặng đã làm (ghi evidence/)
#   make datagen [SEED=n] | datagen-check | cdc-tail T=vin.crm.accounts
#   make test [RUNS=3]  bộ chấp nhận 10 case (gọi /chat thật) -> evidence/acceptance.txt
#   make demo [DEMO_PAUSE=1]  đổi CRM -> Gold -> hỏi -> tạo yêu cầu -> duyệt -> trace (evidence/cp7-demo.txt)
#   make secret-scan          quét bí mật: lịch sử git, log mọi container, evidence
#   make status | logs [S=svc] | stop | clean (XÓA volume)
SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

PROFILES ?= core,data,agents,obs
EMBED    ?= tei
COMPOSE_FILES := -f compose.yaml $(if $(filter vllm,$(EMBED)),-f compose.vllm.yaml,)
export COMPOSE_PROFILES := $(PROFILES)
export COMPOSE := docker compose $(COMPOSE_FILES)
MODEL_DIR ?= paraphrase-multilingual-MiniLM-L12-v2
APP_IMAGE := vin-day28/app:dev
SEED ?= $(or $(shell grep -E '^SEED=' .env 2>/dev/null | cut -d= -f2),42)

.PHONY: help init models pull up wait bootstrap verify verify-cp1 verify-cp2 verify-cp3 verify-cp4 verify-cp5 verify-cp6 demo secret-scan clean-room build-app datagen datagen-check cdc-tail test status logs stop down clean

help:
	@sed -n '2,9p' Makefile | sed 's/^# //'

init:
	@chmod +x scripts/*.sh postgres/init/*.sh
	@scripts/init-env.sh

models:
	@scripts/download-models.sh

pull:
	$(COMPOSE) pull --ignore-buildable

up: init models             # máy trống: tự tải mô hình embedding (giảng viên chỉ chạy make up && make test)
	@test -f models/$(MODEL_DIR)/model.safetensors || { echo "Thiếu mô hình models/$(MODEL_DIR): kiểm mạng rồi chạy lại 'make models'"; exit 1; }
	$(COMPOSE) up -d --build --remove-orphans
	@scripts/check-mounts.sh
	@$(MAKE) --no-print-directory wait
	@$(MAKE) --no-print-directory bootstrap
	@$(COMPOSE) ps --format 'table {{.Service}}\t{{.State}}\t{{.Health}}'

wait:
	@scripts/wait-healthy.sh 600

bootstrap:
	@scripts/bootstrap-litellm.sh

verify: verify-cp1 verify-cp2 verify-cp3 verify-cp4 verify-cp5 verify-cp6

verify-cp1:
	@scripts/verify-cp1.sh

verify-cp2:
	@scripts/verify-cp2.sh

verify-cp3:
	@scripts/verify-cp3.sh

verify-cp4:
	@scripts/verify-cp4.sh

verify-cp5:
	@scripts/verify-cp5.sh

verify-cp6:                 # CHAOS=0 để bỏ bài tắt pipeline (~8 phút)
	@CHAOS=$(or $(CHAOS),1) scripts/verify-cp6.sh

build-app:
	@docker build -q -t $(APP_IMAGE) app >/dev/null

datagen: build-app
	@mkdir -p data/generated
	docker run --rm --user $$(id -u):$$(id -g) -v "$$PWD/data:/data" $(APP_IMAGE) \
	  python -m day28.datagen --seed $(SEED) --out /data/generated

datagen-check: build-app
	@scripts/datagen-check.sh $(SEED)

cdc-tail:
	@$(COMPOSE) exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka /opt/kafka/bin/kafka-console-consumer.sh \
	  --bootstrap-server localhost:9092 --topic $(or $(T),vin.crm.accounts) --partition 0 \
	  --offset $(or $(FROM),earliest) --max-messages $(or $(N),3) --property print.key=true --timeout-ms 15000

test:                       # RUNS=3 để chạy như giảng viên chấm (mỗi lần rớt <= 1, trung bình >= 8/10, case 4/7/10 đạt cả 3)
	@python3 tests/acceptance/run.py --runs $(or $(RUNS),1)

demo:
	@python3 scripts/demo.py

secret-scan:
	@scripts/secret-scan.sh

clean-room:                 # tổng duyệt máy trống: XÓA volume, clone mới, make up + make test RUNS=3
	@scripts/clean-room.sh

status:
	@$(COMPOSE) ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}\t{{.Ports}}'
	@docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' $$($(COMPOSE) ps -q) 2>/dev/null || true

logs:
	$(COMPOSE) logs -f --tail=200 $(S)

stop:
	$(COMPOSE) stop

down:
	$(COMPOSE) down --remove-orphans

clean:
	$(COMPOSE) down -v --remove-orphans
