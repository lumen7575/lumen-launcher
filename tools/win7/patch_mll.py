"""Сделать minecraft-launcher-lib 8.0 совместимым с Python 3.8 (сборка для Windows 7).

    .venv38\\Scripts\\python.exe tools\\win7\\patch_mll.py

Библиотека официально требует Python 3.10, но использует из нового лишь три вещи — их и правим в установленной копии:
* `list[str]`, `str | None` в аннотациях — добавляем `from __future__ import annotations`;
* `match`/`case` со строковыми вариантами — переписываем в `if`/`elif`/`else`;
* псевдонимы типов вида `X = dict[str, list[Y]]` — переписываем через typing.Dict/List.
Всё остальное скрипт не трогает; на незнакомой конструкции он останавливается с ошибкой. В конце импортирует
все модули библиотеки — если что-то не так, сборка падает здесь, а не у игрока на Windows 7.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import pkgutil
import re
import shutil
import sys
from pathlib import Path

EXPECTED_VERSION = "8.0"
FUTURE = "from __future__ import annotations\n"
TYPING = "from typing import Dict, List, Set, Tuple, Type  # lumen-win7\n"
_MATCH = re.compile(r"^(\s*)match (.+):\s*$")
_CASE = re.compile(r"^(\s*)case (.+):\s*$")
_LITERALS = re.compile(r'"[^"\\]*"(\s*\|\s*"[^"\\]*")*')
_ALIAS = re.compile(r"^[A-Za-z_]\w*\s*=\s*.*\b(dict|list|tuple|set|type)\[")
_GENERIC = re.compile(r"\b(dict|list|tuple|set|type)\[")


def convert_match(lines: list[str], name: str) -> list[str]:
    """match со строковыми case → if/elif/else (тело сдвигается на один уровень влево)."""
    out: list[str] = []
    i = n = 0
    while i < len(lines):
        m = _MATCH.match(lines[i])
        if not m:
            out.append(lines[i])
            i += 1
            continue
        indent, expr = m.groups()
        n += 1
        var = f"_lumen_match_{n}"
        out.append(f"{indent}{var} = {expr}\n")
        i += 1
        first, case_indent = True, None
        while i < len(lines):
            line = lines[i]
            if line.strip() and len(line) - len(line.lstrip()) <= len(indent):
                break
            c = _CASE.match(line)
            if c and (case_indent is None or len(c.group(1)) == case_indent):
                case_indent = len(c.group(1))
                pattern = c.group(2).strip()
                if pattern == "_":
                    out.append(f"{indent}else:\n")
                elif _LITERALS.fullmatch(pattern):
                    values = [v.strip() for v in pattern.split("|")]
                    cond = f"{var} == {values[0]}" if len(values) == 1 else f"{var} in ({', '.join(values)},)"
                    out.append(f"{indent}{'if' if first else 'elif'} {cond}:\n")
                    first = False
                else:
                    raise SystemExit(f"{name}: незнакомый case: {line.strip()}")
            elif case_indent is None:
                raise SystemExit(f"{name}: после match нет case: {line.strip()}")
            else:
                shift = case_indent - len(indent)
                out.append(line[shift:] if line[:shift].strip() == "" else line)
            i += 1
    return out


def patch_file(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if "# lumen-win7" in text:
        return False
    lines = convert_match(text.splitlines(keepends=True), path.name)
    lines = [_GENERIC.sub(lambda m: m.group(1).capitalize() + "[", line) if _ALIAS.match(line) else line
             for line in lines]
    body = "".join(lines)
    if "from __future__ import annotations" not in body:
        body = FUTURE + body
    with open(path, "w", encoding="utf-8", newline="") as fh:  # Path.write_text(newline=) — только с Python 3.10
        fh.write(body.replace(FUTURE, FUTURE + TYPING, 1))
    return True


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # русский текст в журнале сборки при любой кодировке консоли
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    version = importlib.metadata.version("minecraft-launcher-lib")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"ожидается minecraft-launcher-lib {EXPECTED_VERSION}, установлена {version}")
    spec = importlib.util.find_spec("minecraft_launcher_lib")
    root = Path(spec.origin).parent
    changed = sum(patch_file(p) for p in sorted(root.rglob("*.py")))
    for cache in root.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    package = importlib.import_module("minecraft_launcher_lib")
    modules = [m.name for m in pkgutil.walk_packages(package.__path__, "minecraft_launcher_lib.")]
    for name in modules:
        importlib.import_module(name)
    print(f"minecraft-launcher-lib {version}: исправлено файлов {changed}, импортируется модулей {len(modules) + 1} "
          f"(Python {sys.version.split()[0]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
