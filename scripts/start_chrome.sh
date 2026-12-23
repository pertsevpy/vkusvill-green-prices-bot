#!/usr/bin/env bash
# Запуск обычного Chrome/Chromium с CDP для бота.
#
# Если CDP уже доступен, повторно браузер не запускается.
# Профиль по умолчанию — существующий .venv/chrome-profile-main,
# иначе $XDG_DATA_HOME/vv-green-chrome.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CDP_URL="${CDP_URL:-}"
if [[ -z "$CDP_URL" && -f "$ROOT/.env" && -x "$ROOT/.venv/bin/python" ]]; then
  CDP_URL="$("$ROOT/.venv/bin/python" - <<'PY' 2>/dev/null || true
from dotenv import dotenv_values
print((dotenv_values(".env").get("CDP_URL") or "").strip())
PY
)"
fi
CDP_URL="${CDP_URL:-http://127.0.0.1:9222}"

# Допускаем запись без схемы и с завершающим слешем.
if [[ "$CDP_URL" != http://* && "$CDP_URL" != https://* ]]; then
  CDP_URL="http://$CDP_URL"
fi
CDP_URL="${CDP_URL%/}"

if ! command -v curl >/dev/null 2>&1; then
  echo "Не найден curl — не могу проверить CDP." >&2
  exit 1
fi

if curl -fsS --max-time 2 "$CDP_URL/json/version" >/dev/null 2>&1; then
  echo "CDP уже доступен: $CDP_URL"
  exit 0
fi

case "$CDP_URL" in
  *://127.0.0.1:*|*://localhost:*|*://\[::1\]:*) ;;
  *)
    echo "CDP недоступен, а CDP_URL не локальный: $CDP_URL" >&2
    exit 1
    ;;
esac

CDP_PORT="$(printf '%s' "$CDP_URL" | sed -E 's#^[a-zA-Z]+://[^:/]+:([0-9]+).*#\1#')"
if ! [[ "$CDP_PORT" =~ ^[0-9]+$ ]]; then
  CDP_PORT=9222
fi

if [[ -z "${CHROME_BIN:-}" ]]; then
  for candidate in google-chrome google-chrome-stable chromium chromium-browser; do
    if command -v "$candidate" >/dev/null 2>&1; then
      CHROME_BIN="$(command -v "$candidate")"
      break
    fi
  done
fi
if [[ -z "${CHROME_BIN:-}" ]]; then
  echo "Не найден Chrome/Chromium. Установите его или задайте CHROME_BIN." >&2
  exit 1
fi

if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
  echo "Нет DISPLAY/WAYLAND_DISPLAY — Chrome с окном не запустится." >&2
  exit 1
fi

if [[ -z "${CHROME_PROFILE:-}" ]]; then
  if [[ -d "$ROOT/.venv/chrome-profile-main" ]]; then
    CHROME_PROFILE="$ROOT/.venv/chrome-profile-main"
  else
    CHROME_PROFILE="${XDG_DATA_HOME:-$HOME/.local/share}/vv-green-chrome"
  fi
fi
mkdir -p "$CHROME_PROFILE"

if [[ -z "${CHROME_HOME:-}" && -d "$ROOT/.venv/chrome-home-main" ]]; then
  CHROME_HOME="$ROOT/.venv/chrome-home-main"
fi

CHROME_LOG="${CHROME_LOG:-$ROOT/data/chrome.log}"
mkdir -p "$(dirname "$CHROME_LOG")"

CHROME_ARGS=(
  "--remote-debugging-port=$CDP_PORT"
  "--remote-debugging-address=127.0.0.1"
  "--user-data-dir=$CHROME_PROFILE"
  "--no-first-run"
  "--no-default-browser-check"
  "about:blank"
)
if [[ "${CHROME_DISABLE_GPU:-1}" == "1" ]]; then
  CHROME_ARGS+=("--disable-gpu")
fi
if [[ "${CHROME_NO_SANDBOX:-1}" == "1" ]]; then
  CHROME_ARGS+=("--no-sandbox")
fi
if [[ -n "${WAYLAND_DISPLAY:-}" || "${XDG_SESSION_TYPE:-}" == "wayland" ]]; then
  CHROME_ARGS+=("--ozone-platform=x11")
fi
if [[ -n "${CHROME_EXTRA_ARGS:-}" ]]; then
  # Дополнительные аргументы через пробел.
  # shellcheck disable=SC2206
  CHROME_ARGS+=(${CHROME_EXTRA_ARGS})
fi

echo "Запуск Chrome: $CHROME_BIN (CDP $CDP_URL, профиль $CHROME_PROFILE)"
if [[ -n "${CHROME_HOME:-}" ]]; then
  nohup env HOME="$CHROME_HOME" "$CHROME_BIN" \
    "${CHROME_ARGS[@]}" >"$CHROME_LOG" 2>&1 </dev/null &
else
  nohup "$CHROME_BIN" "${CHROME_ARGS[@]}" \
    >"$CHROME_LOG" 2>&1 </dev/null &
fi
disown || true

for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "$CDP_URL/json/version" >/dev/null 2>&1; then
    echo "CDP готов: $CDP_URL"
    exit 0
  fi
  sleep 1
done

echo "Chrome не поднял CDP за 30 с. Лог: $CHROME_LOG" >&2
tail -n 30 "$CHROME_LOG" >&2 || true
exit 1
