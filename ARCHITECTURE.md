# Lumen Launcher — архитектура

Лаунчер Minecraft: Java Edition для Windows 10/11.
Стек: Python 3.12+, PySide6 (Qt 6), httpx, minecraft-launcher-lib, SQLite, asyncio (менеджер загрузок).

## Принципы

* **Ядро не зависит от Qt.** Всё в `lumen/core`, `versions`, `mods`, `java`, `auth`, `profiles`,
  `downloads`, `launch` — обычный Python и тестируется без интерфейса. Qt есть только в `lumen/ui`.
* **Интерфейс никогда не блокируется.** Длинные операции идут через `TaskManager` (пул потоков),
  загрузка файлов — через `DownloadManager` (отдельный поток с циклом asyncio).
* **Без заглушек.** Если кнопка есть в интерфейсе — она выполняет реальное действие.
* **Атомарность и проверка.** Файлы скачиваются в `*.part`, проверяются (размер, SHA-1/SHA-512)
  и только потом атомарно переименовываются. Версия считается установленной только после
  записи маркера завершения.

## Структура папок

```
main.py                     точка входа (python main.py)
requirements.txt
lumen/
  __init__.py               имя, версия, User-Agent
  app.py                    запуск: заставка, одиночный экземпляр (на папку данных), главное окно
  services.py               контейнер сервисов (связывает все модули)
  distribution.py           distribution.json рядом с программой: ключи распространителя по умолчанию
  selftest.py               LumenLauncher.exe --self-test: проверка собранной программы без окна
  core/                     — Launcher Core (общая инфраструктура)
    paths.py                AppPaths: каталоги данных, игры, сборок, кэша, логов, бэкапов
    log.py                  логирование в файл с ротацией
    errors.py               иерархия ошибок с понятными пользователю сообщениями
    http.py                 HTTP-клиент (повторы, тайм-ауты, кэш JSON)
    safety.py               безопасные пути/имена, безопасная распаковка архивов
    hashing.py              SHA-1/SHA-512, murmur2 (отпечатки CurseForge)
    tasks.py                TaskManager / Operation: очередь фоновых операций, отмена, повтор
    utils.py                атомарная запись, форматирование размеров/времени и т.п.
    winplatform.py          Windows: тёмный заголовок окна, ОЗУ, открытие папок, DPAPI
  db/database.py            — Database: SQLite (WAL), миграции, проверка целостности, бэкапы
  settings/settings.py      — Settings: типизированные настройки, хранятся в БД
  downloads/manager.py      — Download Manager: asyncio, параллельность, лимит скорости,
                              пауза/возобновление (HTTP Range), отмена, повторы, проверка хэшей
  versions/                 — Version Manager
    manifest.py             официальный манифест версий Mojang (+ офлайн-кэш)
    installer.py            установка версии: json, клиент, библиотеки, natives, ассеты
    loaders.py              Fabric / Quilt / Forge / NeoForge: списки версий и установка
  java/manager.py           — Java Manager: поиск Java, проверка версии, загрузка рантаймов Mojang
  auth/                     — Authentication
    microsoft.py            Microsoft OAuth (device code) → Xbox Live → XSTS → Minecraft Services
    accounts.py             аккаунты, обновление токенов, офлайн-режим, демо-режим
    secure_store.py         шифрование токенов: Windows DPAPI; macOS/Linux — ключ в Keychain/Secret Service
                            или в файле 0600, HMAC-SHA256 (пароли не хранятся вообще)
  profiles/                 — система профилей/сборок
    models.py               Profile, ProfileSettings
    manager.py              создание, копирование, переименование, удаление (в корзину)
    transfer.py             импорт/экспорт (.zip, .mrpack), резервные копии
  mods/                     — Mod Manager + Dependency Resolver
    models.py               модели проектов, версий, файлов, зависимостей
    providers/modrinth.py   Modrinth API v2
    providers/curseforge.py CurseForge API v1 (если задан API-ключ)
    jarmeta.py              чтение fabric.mod.json / quilt.mod.json / mods.toml / mcmod.info
    resolver.py             рекурсивное разрешение зависимостей → InstallPlan
    manager.py              установка/удаление/обновление/вкл-выкл/совместимость
  launch/
    launcher.py             подготовка и запуск игры (проверка файлов, natives, аргументы)
    process.py              процесс игры: логи, статистика CPU/RAM, завершение
    legacy_home.py          Minecraft до 1.6: подмена «домашней» папки, чтобы данные шли в папку сборки
  news/news.py              новости Minecraft (launchercontent.mojang.com)
  updater/updater.py        автообновление: Windows — архив поверх программы; macOS/Linux — ссылка на установщик
  i18n/                     локализация (ru — исходный язык, en — перевод)
  mods/versionrange.py      сравнение версий и диапазоны (Fabric SemVer, Maven-диапазоны Forge)
  ui/                       — UI (PySide6)
    theme.py, icons.py      темы (QSS, 2 темы × 5 акцентов), SVG-иконки с перекраской
    winframe.py             тёмный заголовок окна Windows 10/11 (DWM)
    bridge.py               мост событий ядра → сигналы Qt в главном потоке
    context.py              общие сценарии UI: запуск игры, план установки модов, удаление
    actions.py              действия со сборками (переименование, копия, экспорт, бэкап, проверка)
    async_utils.py          фоновые задачи с доставкой результата в главный поток
    images.py               загрузка изображений с кэшем, аватары, лица скинов
    widgets/                карточки, кнопка «Играть», переходы, тосты, переключатели, скелетоны
    pages/                  главная, сборки/версии, сборка (моды, настройки, логи, копии), каталог,
                            загрузки, аккаунты, настройки
    dialogs/                новая сборка, план установки, удаление, карточка проекта, вход Microsoft
    main_window.py
tools/extract_strings.py    проверка полноты перевода
tools/build.ps1             Windows: LumenLauncher.exe (PyInstaller), самопроверка, Setup.exe, zip, манифест
tools/build_unix.sh         macOS: .app → .dmg; Linux: .deb и .tar.gz (запускать на целевой системе)
tools/e2e_versions.py       установка и реальный запуск версий/загрузчиков в .dev-data
installer/windows/LumenLauncher.iss   сценарий установщика Inno Setup 6
.github/workflows/build.yml сборка установщиков всех систем на серверах GitHub
tools/install.ps1           установка собранной программы в папку + ярлыки
tools/make_icon.py          assets/lumen.ico, lumen.icns, lumen.png из векторного логотипа
tests/                      pytest: ядро и загрузки, резолвер и моды, перенос сборок, авторизация,
                            версии/загрузчики, Java, запуск
```

## Данные на диске

Корень данных (`core/paths.py: default_data_root`):

| Как запущен                              | Где данные                          |
|------------------------------------------|-------------------------------------|
| задан `LUMEN_DATA_DIR`                   | эта папка                           |
| рядом с программой лежит `portable.txt`  | `data\` рядом с программой          |
| из исходников (`python main.py`)         | `.dev-data\` в проекте              |
| установленный `LumenLauncher.exe`        | `%APPDATA%\LumenLauncher`           |

Так разработка никогда не трогает сборки и аккаунты игрока.

```
lumen.db                    SQLite: настройки, профили, моды, аккаунты, сессии, кэш
minecraft/                  общие файлы игры (можно перенести в настройках)
  versions/ libraries/ assets/ runtime/ natives/
instances/<папка сборки>/   игровая папка сборки: mods/ config/ saves/ resourcepacks/ ...
cache/ logs/ backups/ temp/
```

## Ключевые классы

| Класс | Ответственность |
|---|---|
| `Services` | создаёт и связывает все сервисы, единая точка доступа для UI |
| `TaskManager`, `Operation`, `OperationContext` | очередь фоновых операций, статус, прогресс, отмена, повтор |
| `DownloadManager`, `DownloadBatch`, `FileSpec` | параллельная загрузка файлов с проверкой и возобновлением |
| `VersionManifest` | список всех версий (release/snapshot/old_beta/old_alpha) |
| `VersionInstaller` | установка и проверка/ремонт версии |
| `LoaderService` | версии и установка Fabric, Quilt, Forge, NeoForge |
| `JavaManager` | обнаружение Java, совместимость, установка рантайма Mojang |
| `AccountManager`, `MicrosoftAuth` | вход Microsoft, хранение и обновление токенов |
| `ProfileManager` | CRUD профилей, изоляция папок |
| `ModrinthProvider`, `CurseForgeProvider` | поиск, проекты, версии, обновления |
| `DependencyResolver` | рекурсивный план установки с проверками совместимости |
| `ModManager` | применение планов, удаление с анализом зависимостей, обновления |
| `GameLauncher`, `GameProcess` | запуск игры и мониторинг процесса |
