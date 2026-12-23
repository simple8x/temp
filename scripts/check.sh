#!/usr/bin/env bash
# Chạy toàn bộ test, chỉ in lỗi. Test Docker/Postgres tự bỏ qua nếu thiếu biến môi trường:
#   HGAO_TEST_DOCKER=1                      -> chạy DockerSandbox với Docker daemon thật
#   HGAO_TEST_PG_DSN=postgresql://u@h:p/db  -> chạy PostgresStore với PostgreSQL thật
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
out="$("$PY" -m unittest discover -s tests 2>&1)" || { echo "$out" | tail -60; exit 1; }
echo "$out" | tail -3
