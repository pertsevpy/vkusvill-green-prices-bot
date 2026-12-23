#!/usr/bin/env bash
# Активирует .venv и запускает бота в текущем терминале.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -f "$ROOT/.venv/bin/activate" ]]; then
  echo "Не найдено виртуальное окружение: $ROOT/.venv/bin/activate" >&2
  echo "Создайте его: python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt" >&2
  exit 1
fi

# shellcheck disable=SC1091
source "$ROOT/.venv/bin/activate"

export PYTHONUNBUFFERED=1
exec python -m src.bot "$@"
