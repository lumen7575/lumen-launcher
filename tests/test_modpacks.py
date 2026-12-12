"""Установка модпака: выбор версии Minecraft и версии модпака, название новой сборки, все файлы CurseForge."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from lumen.mods import modpacks  # noqa: E402
from lumen.mods.models import ModFile, ModVersion  # noqa: E402
from lumen.mods.providers.curseforge import CurseForgeProvider  # noqa: E402


def pack(vid, mc, loader="fabric", vtype="release", date="2025-01-01", url="https://x/pack.mrpack"):
    return ModVersion("fake", vid, "p", f"Pack {vid}", vid, list(mc), [loader], vtype, date,
                      [ModFile(url, f"{vid}.mrpack", 1024, None, None, True)], [])


VERSIONS = [
    pack("a1", ["1.20.1"], "forge", date="2024-03-01"),
    pack("a2", ["1.20.1"], "forge", date="2024-06-01"),
    pack("b1", ["1.21.1"], "neoforge", date="2025-01-10"),
    pack("b2", ["1.21.1"], "neoforge", "beta", date="2025-02-10"),
    pack("c1", ["24w14a"], date="2024-04-05"),
    pack("d1", ["1.19.2"], url=None, date="2023-01-01"),  # без ссылки на скачивание — не предлагаем
    pack("e1", ["1.12.2"], "forge", date="2019-01-01"),
]
ORDER = ["1.21.4", "1.21.1", "24w14a", "1.20.1", "1.19.2", "1.12.2"]  # манифест: от новых к старым


def test_mc_versions_follow_manifest_and_skip_unavailable():
    assert modpacks.mc_versions(VERSIONS, ORDER) == ["1.21.1", "24w14a", "1.20.1", "1.12.2"]


def test_mc_versions_without_manifest_sorts_releases_by_number():
    versions = [pack("x", ["1.9.4"]), pack("y", ["1.20.1"]), pack("z", ["1.12.2"]), pack("s", ["24w14a"])]
    assert modpacks.mc_versions(versions) == ["1.20.1", "1.12.2", "1.9.4", "24w14a"]
    assert modpacks.mc_versions([]) == []


def test_versions_for_newest_first_and_default_prefers_release():
    candidates = modpacks.versions_for(VERSIONS, "1.21.1")
    assert [v.id for v in candidates] == ["b2", "b1"]
    assert modpacks.default_version(candidates).id == "b1"  # бета новее, но по умолчанию — релиз
    assert [v.id for v in modpacks.versions_for(VERSIONS, "1.20.1")] == ["a2", "a1"]
    assert modpacks.versions_for(VERSIONS, "1.19.2") == []


def test_default_mc_version():
    available = ["24w14a", "1.21.1", "1.20.1"]
    assert modpacks.default_mc_version(available) == "1.21.1"  # самый новый релиз, не снапшот
    assert modpacks.default_mc_version(available, "1.20.1") == "1.20.1"  # версия из фильтра каталога
    assert modpacks.default_mc_version(available, "1.8.9") == "1.21.1"
    assert modpacks.default_mc_version(["24w14a"]) == "24w14a"
    assert modpacks.default_mc_version([]) is None


def test_default_mc_version_prefers_stable_modpack_release():
    versions = VERSIONS + [pack("n1", ["1.21.4"], vtype="alpha", date="2025-06-01")]  # для 1.21.4 только альфа
    available = modpacks.mc_versions(versions, ORDER)
    assert available[0] == "1.21.4"
    assert not modpacks.has_stable(versions, "1.21.4") and modpacks.has_stable(versions, "1.21.1")
    assert modpacks.default_mc_version(available, versions=versions) == "1.21.1"
    assert modpacks.default_mc_version(available, "1.21.4", versions) == "1.21.4"  # фильтр каталога важнее
    only_tests = [pack("t1", ["1.21.4"], vtype="beta")]
    assert modpacks.default_mc_version(["1.21.4"], versions=only_tests) == "1.21.4"


def test_suggest_name_avoids_duplicates():
    assert modpacks.suggest_name("Fabulously Optimized", "1.21.1", ["Моя сборка"]) == "Fabulously Optimized"
    assert modpacks.suggest_name("Fabulously Optimized", "1.21.1",
                                 ["fabulously optimized"]) == "Fabulously Optimized 1.21.1"
    assert modpacks.suggest_name("FO", "1.21.1", ["FO", "FO 1.21.1"]) == "FO 1.21.1 (2)"


class PagedHttp:
    """CurseForge отдаёт файлы проекта страницами по 50."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.requests: list[dict] = []

    def get_json(self, url, params=None, headers=None, cache_ttl=0):
        self.requests.append(dict(params))
        start, size = params["index"], params["pageSize"]
        files = [{"id": i, "modId": 7, "displayName": f"Pack {i}", "fileName": f"pack-{i}.zip",
                  "gameVersions": ["1.20.1", "Forge"], "releaseType": 1, "fileDate": f"2024-01-01T00:00:{i % 60:02d}Z",
                  "downloadUrl": f"https://edge/pack-{i}.zip", "hashes": []}
                 for i in range(start, min(start + size, self.total))]
        return {"data": files, "pagination": {"index": start, "pageSize": size, "resultCount": len(files),
                                              "totalCount": self.total}}


def test_curseforge_reads_all_pages_of_files():
    http = PagedHttp(120)
    versions = CurseForgeProvider(http, lambda: "key").get_versions("7")
    assert len(versions) == 120
    assert [r["index"] for r in http.requests] == [0, 50, 100]
    assert versions[0].loaders == ["forge"] and versions[0].game_versions == ["1.20.1"]


def test_curseforge_single_page_makes_one_request():
    http = PagedHttp(3)
    assert len(CurseForgeProvider(http, lambda: "key").get_versions("7")) == 3
    assert len(http.requests) == 1


# ---------------------------------------------------------------------------------------------- окно установки
@pytest.fixture()
def qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class FakeProvider:
    def __init__(self, versions):
        self.versions = versions

    def get_versions(self, project_id, *, game_version=None, loaders=None):
        return list(self.versions)


def make_dialog(monkeypatch, versions, preferred=None, profiles=()):
    from lumen.ui.dialogs import modpack_install

    # фоновые задачи выполняем сразу — в тесте нет цикла событий
    def run_now(fn, *args, on_done=None, on_error=None, owner=None):
        try:
            result = fn(*args)
        except Exception as exc:  # noqa: BLE001
            on_error and on_error(exc)
        else:
            on_done and on_done(result)

    monkeypatch.setattr(modpack_install, "run_async", run_now)
    services = SimpleNamespace(
        providers={"fake": FakeProvider(versions)},
        manifest=SimpleNamespace(load=lambda: [SimpleNamespace(id=i) for i in ORDER]),
        profiles=SimpleNamespace(list=lambda: [SimpleNamespace(name=n) for n in profiles]),
    )
    ctx = SimpleNamespace(window=None, services=services)
    return modpack_install.ModpackInstallDialog(ctx, "fake", "p", "Cool Pack", preferred_mc=preferred)


def test_dialog_lists_minecraft_versions_and_picks_matching_pack(qt_app, monkeypatch):
    dlg = make_dialog(monkeypatch, VERSIONS)
    mcs = [dlg.mc_combo.itemData(i) for i in range(dlg.mc_combo.count())]
    assert mcs == ["1.21.1", "24w14a", "1.20.1", "1.12.2"]
    assert dlg.selected_mc() == "1.21.1"
    assert dlg.selected_version().id == "b1"
    assert dlg.loader_label.text() == "NeoForge"
    assert dlg.install_btn.isEnabled()

    dlg.mc_combo.setCurrentIndex(mcs.index("1.20.1"))
    assert [dlg.pack_combo.itemData(i) for i in range(dlg.pack_combo.count())] == ["a2", "a1"]
    assert dlg.selected_version().id == "a2"
    assert dlg.loader_label.text() == "Forge"

    dlg.pack_combo.setCurrentIndex(1)
    dlg._accept()
    assert dlg.version_id == "a1"
    assert dlg.profile_name == "Cool Pack"


def test_dialog_uses_catalog_filter_and_suggests_free_name(qt_app, monkeypatch):
    dlg = make_dialog(monkeypatch, VERSIONS, preferred="1.12.2", profiles=["Cool Pack"])
    assert dlg.selected_mc() == "1.12.2"
    assert dlg.selected_version().id == "e1"
    assert dlg.name_edit.text() == "Cool Pack 1.12.2"
    dlg.name_edit.setText("  Моя сборка  ")
    dlg._on_name_edited("Моя сборка")
    dlg.mc_combo.setCurrentIndex(0)  # смена версии не затирает название, которое ввёл игрок
    assert dlg.name_edit.text() == "  Моя сборка  "
    dlg._accept()
    assert dlg.profile_name == "Моя сборка"


def test_dialog_marks_test_only_versions_and_skips_them_by_default(qt_app, monkeypatch):
    dlg = make_dialog(monkeypatch, VERSIONS + [pack("n1", ["1.21.4"], vtype="alpha", date="2025-06-01")])
    assert dlg.mc_combo.itemData(0) == "1.21.4"
    assert "только тестовые" in dlg.mc_combo.itemText(0)
    assert "только тестовые" not in dlg.mc_combo.itemText(1)
    assert dlg.selected_mc() == "1.21.1"


def test_dialog_without_files_cannot_install(qt_app, monkeypatch):
    dlg = make_dialog(monkeypatch, [pack("d1", ["1.19.2"], url=None)])
    assert dlg.mc_combo.count() == 0
    assert not dlg.install_btn.isEnabled()
    assert not dlg.form_widget.isEnabled()


def test_dialog_shows_error_and_retry(qt_app, monkeypatch):
    class Broken:
        def get_versions(self, *a, **k):
            from lumen.core.errors import ModError
            raise ModError("сеть недоступна")

    dlg = make_dialog(monkeypatch, [])
    dlg.provider = Broken()
    dlg._load()
    assert "сеть недоступна" in dlg.info.text()
    assert not dlg.retry_btn.isHidden()
    assert not dlg.install_btn.isEnabled()
