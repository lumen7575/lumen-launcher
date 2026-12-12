"""Сквозная проверка: установить и запустить версии Minecraft (по умолчанию — старые, вплоть до 1.0).

    .venv\\Scripts\\python.exe tools\\e2e_versions.py [версия[:загрузчик] ...]

Работает с данными копии для разработки (.dev-data) — данные игрока не трогает. Для каждой версии создаётся
временная сборка с офлайн-аккаунтом, игра запускается, через 25 с проверяется, что процесс жив и в логе нет
фатальных ошибок, затем игра закрывается, а сборка удаляется. Файлы игры остаются в .dev-data для повторных запусков.
Открывает настоящие окна игры.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import shutil  # noqa: E402

from lumen.core.paths import DEV_DATA_DIR  # noqa: E402
from lumen.services import Services  # noqa: E402

DEFAULT = ["1.0", "1.2.5", "1.4.7", "1.5.2", "1.6.4", "1.7.10", "1.8.9", "1.12.2"]
FATAL = re.compile(r"(Exception in thread \"main\"|java\.lang\.\w*Error|UnsatisfiedLinkError|"
                   r"Could not find or load main class|Failed to start|#@!@#|FATAL|Crash report saved|"
                   r"There were errors during initial FML setup|Unable to launch)")


def main(argv: list[str]) -> int:
    targets = argv or DEFAULT
    services = Services(ROOT / DEV_DATA_DIR)
    account = next((a for a in services.accounts.list() if a.username == "LumenE2E"), None)
    if account is None:
        account = services.accounts.add_offline("LumenE2E")
    services.accounts.set_active(account.id)
    results: list[tuple[str, str, str]] = []
    try:
        for target in targets:
            mc, _, loader = target.partition(":")
            loader = loader or "vanilla"
            profile = services.profiles.create(f"E2E {mc} {loader}", mc, loader, None)
            started = time.time()
            try:
                op = services.play(profile)
                result = op.wait(timeout=3600)
                process = result["process"]
                java = result["java"]
                time.sleep(25)
                lines = list(process.lines)
                if os.environ.get("LUMEN_E2E_DUMP"):  # полный вывод игры для разбора
                    dump = Path(os.environ["LUMEN_E2E_DUMP"]) / f"{target.replace(':', '_')}.log"
                    dump.parent.mkdir(parents=True, exist_ok=True)
                    dump.write_text("\n".join(lines), encoding="utf-8")
                fatal = [line for line in lines if FATAL.search(line)]
                if not process.running:
                    status = f"FAIL: exited with {process.exit_code}"
                elif fatal:
                    status = "FAIL: " + fatal[0][:160]
                else:
                    status = "OK"
                markers = [line for line in lines if any(m in line for m in ("LWJGL", "Setting user", "OpenGL",
                                                                            "Backend library", "Loading"))]
                detail = f"java {java.major if java else '?'}; {len(lines)} log lines; " \
                         f"{markers[0][:90] if markers else 'no startup marker'}"
                if status != "OK" or not markers:
                    detail += "\n    " + "\n    ".join(line[:160] for line in lines[-12:])
                process.stop()
            except Exception as exc:  # noqa: BLE001 — собрать все результаты
                status, detail = f"FAIL: {exc.__class__.__name__}: {exc}", getattr(exc, "details", "") or ""
            results.append((target, status, f"{time.time() - started:.0f}s; {detail}"))
            print(f"[{target}] {status} — {results[-1][2]}", flush=True)
            time.sleep(2)
            try:  # временная сборка удаляется сразу, без корзины
                game_dir = services.profiles.game_dir(services.profiles.require(profile.id))
                services.profiles.delete(profile.id, delete_files=False)
                shutil.rmtree(game_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
    finally:
        services.shutdown()
    print("\nSUMMARY")
    for target, status, _ in results:
        print(f"  {target:16} {status.splitlines()[0]}")
    return 0 if all(s == "OK" for _, s, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
