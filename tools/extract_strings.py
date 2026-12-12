"""Извлечь все строки, переводимые через t("..."), и показать те, которых нет в lumen/i18n/en.py.

Запуск: python tools/extract_strings.py [--all]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# строки из словарей, которые переводятся через t(variable)
EXTRA = [
    "Моды", "Ресурспаки", "Шейдеры", "Модпаки", "По релевантности", "По загрузкам", "По популярности", "Новые",
    "Недавно обновлённые", "Тёмная", "Светлая", "Изумруд", "Аметист", "Янтарь", "Океан", "Рубин", "Выбран вами",
    "Зависимость", "Необязательная", "моды", "ресурспаки", "шейдеры", "Офлайн",
    "Бесплатный аккаунт со своим скином. Работают серверы Ely.by и одиночная игра.",
    "Официальный аккаунт с купленной Minecraft: лицензионные серверы и скин.",
    "Только имя игрока, без входа. Одиночная игра и серверы без проверки лицензии.",
]


def collect() -> list[str]:
    found: dict[str, None] = {}
    for path in sorted((ROOT / "lumen").rglob("*.py")):
        if "i18n" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "t" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found[arg.value] = None
    for s in EXTRA:
        found[s] = None
    return list(found)


def main() -> None:
    strings = collect()
    sys.path.insert(0, str(ROOT))
    try:
        from lumen.i18n.en import STRINGS
    except ImportError:
        STRINGS = {}
    missing = [s for s in strings if s not in STRINGS]
    unused = [s for s in STRINGS if s not in strings]
    show = strings if "--all" in sys.argv else missing
    for s in show:
        print(repr(s))
    print(f"# всего: {len(strings)}, без перевода: {len(missing)}, лишних в en.py: {len(unused)}", file=sys.stderr)


if __name__ == "__main__":
    main()
