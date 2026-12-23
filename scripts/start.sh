#!/usr/bin/env bash
# Полный запуск: venv → Chrome с CDP (если ещё не запущен) → бот.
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

# CDP_URL: окружение → .env → локальный порт 9222.
if [[ -z "${CDP_URL:-}" && -f "$ROOT/.env" ]]; then
  CDP_URL="$(python - <<'PY' 2>/dev/null || true
from dotenv import dotenv_values
print((dotenv_values(".env").get("CDP_URL") or "").strip())
PY
)"
fi
CDP_URL="${CDP_URL:-http://127.0.0.1:9222}"
if [[ "$CDP_URL" != http://* && "$CDP_URL" != https://* ]]; then
  CDP_URL="http://$CDP_URL"
fi
CDP_URL="${CDP_URL%/}"
export CDP_URL

bash "$ROOT/scripts/start_chrome.sh"
echo "Запуск бота. Ctrl+C остановит бота; Chrome останется запущенным."
exec bash "$ROOT/scripts/start_bot.sh" "$@"
