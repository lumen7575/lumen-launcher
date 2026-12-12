#!/usr/bin/env bash
# Lumen Launcher из исходников (копия для разработки: данные в .dev-data). Сначала: bash setup.sh
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo "Нет .venv — сначала выполните: bash setup.sh" >&2
    exit 1
fi
exec .venv/bin/python main.py "$@"
