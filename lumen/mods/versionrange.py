"""Сравнение версий модов и проверка диапазонов.

Поддерживаются предикаты Fabric/Quilt (``>=1.2 <2``, ``~1.2.3``, ``^1.2``, ``1.20.x``, ``*``, списки через
``||``) и диапазоны Maven, которые использует Forge/NeoForge (``[1.2,)``, ``[1.0,2.0)``, ``(,1.5]``).
Если предикат разобрать не удалось, ``matches`` возвращает None — тогда проверка пропускается,
чтобы не выдавать ложных ошибок.
"""
from __future__ import annotations

import re

_NUM = re.compile(r"\d+")
_OP = re.compile(r"^(>=|<=|>|<|=|~|\^)?\s*(.+)$")


def _parse(version: str) -> tuple[list[int], list[str]] | None:
    v = version.strip().lstrip("vV")
    if not v:
        return None
    v = v.split("+", 1)[0]
    main, _, pre = v.partition("-")
    parts = main.split(".")
    nums: list[int] = []
    for part in parts:
        m = _NUM.match(part)
        if not m:
            return None if not nums else (nums, [pre] if pre else [])
        nums.append(int(m.group()))
    return nums, [p for p in re.split(r"[.\-]", pre) if p] if pre else []


def compare(a: str, b: str) -> int | None:
    pa, pb = _parse(a), _parse(b)
    if pa is None or pb is None:
        return None
    na, nb = pa[0], pb[0]
    length = max(len(na), len(nb))
    na = na + [0] * (length - len(na))
    nb = nb + [0] * (length - len(nb))
    if na != nb:
        return -1 if na < nb else 1
    prea, preb = pa[1], pb[1]
    if not prea and not preb:
        return 0
    if not prea:
        return 1  # релиз новее пре-релиза
    if not preb:
        return -1
    for x, y in zip(prea, preb):
        if x == y:
            continue
        if x.isdigit() and y.isdigit():
            return -1 if int(x) < int(y) else 1
        if x.isdigit():
            return -1
        if y.isdigit():
            return 1
        return -1 if x < y else 1
    return (len(prea) > len(preb)) - (len(prea) < len(preb))


def _bump(version: str, index: int) -> str:
    parsed = _parse(version)
    if parsed is None:
        return version
    nums = list(parsed[0]) + [0] * 3
    nums = nums[: max(index + 1, len(parsed[0]))]
    nums[index] += 1
    for i in range(index + 1, len(nums)):
        nums[i] = 0
    return ".".join(str(n) for n in nums)


def _single(version: str, pred: str) -> bool | None:
    pred = pred.strip()
    if pred in ("", "*", "x", "X"):
        return True
    m = _OP.match(pred)
    if not m:
        return None
    op, target = m.group(1) or "", m.group(2).strip()
    if target.endswith((".x", ".X", ".*")) and not op:
        base = target[:-2]
        parsed = _parse(base)
        if parsed is None:
            return None
        lower = compare(version, base)
        upper = compare(version, _bump(base, len(parsed[0]) - 1))
        if lower is None or upper is None:
            return None
        return lower >= 0 and upper < 0
    cmp = compare(version, target)
    if cmp is None:
        return None
    if op in ("", "="):
        return cmp == 0
    if op == ">=":
        return cmp >= 0
    if op == "<=":
        return cmp <= 0
    if op == ">":
        return cmp > 0
    if op == "<":
        return cmp < 0
    parsed = _parse(target)
    if parsed is None:
        return None
    if op == "~":
        upper = compare(version, _bump(target, 1 if len(parsed[0]) > 1 else 0))
        return cmp >= 0 and upper is not None and upper < 0
    if op == "^":
        upper = compare(version, _bump(target, 0))
        return cmp >= 0 and upper is not None and upper < 0
    return None


def _maven(version: str, pred: str) -> bool | None:
    ranges = re.findall(r"[\[(][^\])]*[\])]", pred)
    if not ranges:
        return None
    for rng in ranges:
        inner = rng[1:-1]
        if "," not in inner:
            result = compare(version, inner)
            if result is None:
                return None
            if result == 0:
                return True
            continue
        low, high = (x.strip() for x in inner.split(",", 1))
        ok = True
        if low:
            c = compare(version, low)
            if c is None:
                return None
            ok = ok and (c >= 0 if rng[0] == "[" else c > 0)
        if high:
            c = compare(version, high)
            if c is None:
                return None
            ok = ok and (c <= 0 if rng[-1] == "]" else c < 0)
        if ok:
            return True
    return False


def matches(version: str, predicate: str | list | None) -> bool | None:
    """True/False — подходит ли версия под предикат; None — неизвестно (не удалось разобрать)."""
    if predicate is None:
        return True
    if isinstance(predicate, list):
        results = [matches(version, p) for p in predicate]
        if any(r is True for r in results):
            return True
        return None if any(r is None for r in results) else False
    predicate = str(predicate).strip()
    if predicate in ("", "*"):
        return True
    if not version:
        return None
    if "||" in predicate:
        return matches(version, [p for p in predicate.split("||")])
    if predicate[0] in "[(":
        return _maven(version, predicate)
    result: bool | None = True
    for part in predicate.split():
        single = _single(version, part)
        if single is None:
            return None
        result = result and single
    return result
