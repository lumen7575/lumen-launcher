"""Тесты менеджера модов: резолвер зависимостей, удаление, совместимость, метаданные jar."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from lumen.core.paths import AppPaths
from lumen.db.database import Database
from lumen.mods.jarmeta import read_jar_meta
from lumen.mods.manager import ModManager
from lumen.mods.models import (Category, Dependency, InstalledMod, ModFile, ModVersion, ProjectDetails, ProjectHit,
                               SearchResult)
from lumen.mods.providers.base import ModProvider
from lumen.mods.resolver import DependencyResolver
from lumen.profiles.manager import ProfileManager
from lumen.settings.settings import Settings

MC = "1.21.1"


def ver(pid, vid, deps=(), gv=(MC,), loaders=("fabric",), vtype="release", date="2025-01-01", url="https://x/f"):
    return ModVersion("fake", vid, pid, vid, vid, list(gv), list(loaders), vtype, date,
                      [ModFile(url, f"{pid}-{vid}.jar", 100, None, None, True)],
                      [Dependency(d[0], d[1] if len(d) > 1 else None, d[2] if len(d) > 2 else "required")
                       for d in deps])


class FakeProvider(ModProvider):
    name = "fake"
    display_name = "Fake"

    def __init__(self, versions: dict[str, list[ModVersion]]):
        self.versions = versions
        self.calls = 0

    def search(self, *a, **k):
        return SearchResult([], 0, 0, 0)

    def get_project(self, project_id):
        return ProjectDetails("fake", project_id, project_id, project_id.upper(), "")

    def get_projects(self, ids):
        return [ProjectHit("fake", i, i, i.upper(), "") for i in ids]

    def get_versions(self, project_id, *, game_version=None, loaders=None):
        self.calls += 1
        return [v for v in self.versions.get(project_id, []) if v.supports(game_version, loaders)]

    def get_version(self, version_id):
        for vs in self.versions.values():
            for v in vs:
                if v.id == version_id:
                    return v
        from lumen.core.errors import ModError
        raise ModError("nf")

    def categories(self, project_type="mod"):
        return [Category("x", "x")]


def installed(pid, vid, mid=1, title=None, reason="dependency", deps=(), enabled=True, ids=()):
    return InstalledMod(mid, "p", "mod", f"{pid}.jar", enabled, "fake", pid, vid, title or pid.upper(), vid, "",
                        None, "", None, None, None, [MC], ["fabric"],
                        [Dependency(d, None, "required") for d in deps], {"ids": list(ids)}, reason, 0.0)


def test_recursive_dependencies_and_optional():
    prov = FakeProvider({
        "a": [ver("a", "a1", deps=[("b",), ("c",), ("fapi",), ("e", None, "optional")])],
        "b": [ver("b", "b1", deps=[("d",)])],
        "c": [ver("c", "c1", deps=[("fapi",)])],
        "d": [ver("d", "d1")],
        "fapi": [ver("fapi", "f1")],
        "e": [ver("e", "e1", deps=[("g",)])],
        "g": [ver("g", "g1")],
    })
    res = DependencyResolver(prov, MC, "fabric", [installed("d", "d1")])
    plan = res.resolve([("a", None)])
    assert [i.project_id for i in plan.items] == ["a", "b", "c", "fapi"]
    assert [s.project_id for s in plan.satisfied] == ["d"]
    assert [o.project_id for o in plan.optional] == ["e"]
    fapi = next(i for i in plan.items if i.project_id == "fapi")
    assert set(fapi.required_by) == {"A", "C"}
    assert not plan.errors
    # необязательная зависимость, выбранная пользователем, тянет свои обязательные
    plan2 = DependencyResolver(prov, MC, "fabric", [installed("d", "d1")]).resolve([("a", None)], {"e"})
    assert {i.project_id for i in plan2.items} == {"a", "b", "c", "fapi", "e", "g"}
    assert not plan2.optional


def test_cycle_and_incompatible_and_missing():
    prov = FakeProvider({
        "a": [ver("a", "a1", deps=[("b",)])],
        "b": [ver("b", "b1", deps=[("a",), ("x", None, "incompatible"), ("nope",)])],
        "x": [ver("x", "x1")],
        "nope": [ver("nope", "n1", gv=("1.12.2",))],
    })
    plan = DependencyResolver(prov, MC, "fabric", [installed("x", "x1", title="X")]).resolve([("a", None)])
    assert [i.project_id for i in plan.items] == ["a", "b"]
    messages = " | ".join(i.message for i in plan.errors)
    assert "несовместим" in messages
    assert "недоступна" in messages  # 'nope' нет для 1.21.1


def test_pinned_incompatible_version_falls_back_and_prefers_release():
    prov = FakeProvider({
        "a": [ver("a", "a1", deps=[("b", "b_old")])],
        "b": [ver("b", "b_beta", vtype="beta", date="2025-05-01"), ver("b", "b_rel", date="2025-03-01"),
              ver("b", "b_old", gv=("1.16.5",), date="2020-01-01")],
    })
    plan = DependencyResolver(prov, MC, "fabric", []).resolve([("a", None)])
    b = next(i for i in plan.items if i.project_id == "b")
    assert b.version.id == "b_rel"
    assert any("не подходит" in w.message for w in plan.warnings)


def test_quilt_accepts_fabric_and_already_installed_requested():
    prov = FakeProvider({"a": [ver("a", "a1", loaders=("fabric",))]})
    plan = DependencyResolver(prov, MC, "quilt", []).resolve([("a", None)])
    assert plan.items and plan.items[0].version.id == "a1"
    plan2 = DependencyResolver(prov, MC, "fabric", [installed("a", "a1", reason="user")]).resolve([("a", None)])
    assert not plan2.items
    assert any(i.level == "info" for i in plan2.issues)


def test_missing_download_url_is_error():
    prov = FakeProvider({"a": [ver("a", "a1", url=None)]})
    plan = DependencyResolver(prov, MC, "fabric", []).resolve([("a", None)])
    assert not plan.items and "запретил" in plan.errors[0].message


# ---------------------------------------------------------------- ModManager (удаление/совместимость)
def make_jar(path: Path, mod_id: str, depends: dict | None = None, breaks: dict | None = None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fabric.mod.json", json.dumps({
            "schemaVersion": 1, "id": mod_id, "version": "1.0", "name": mod_id.title(),
            "depends": depends or {}, "breaks": breaks or {}, "icon": "assets/icon.png"}))
        zf.writestr("assets/icon.png", b"\x89PNG fake")
    path.write_bytes(buf.getvalue())


@pytest.fixture()
def env(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    db = Database(paths.db_file)
    settings = Settings(db)
    profiles = ProfileManager(db, paths, settings)
    manager = ModManager(db, paths, profiles, {})
    profile = profiles.create("Тест", MC, "fabric", "0.16.0")
    yield paths, db, profiles, manager, profile
    db.close()


def test_sync_reads_jar_metadata(env):
    paths, db, profiles, manager, profile = env
    mods_dir = profiles.content_dir(profile)
    make_jar(mods_dir / "alpha.jar", "alpha", depends={"minecraft": ">=1.21", "beta": "*"})
    make_jar(mods_dir / "beta.jar.disabled", "beta")
    mods = manager.installed(profile)
    by_name = {m.file_name: m for m in mods}
    assert set(by_name) == {"alpha.jar", "beta.jar"}
    assert by_name["alpha.jar"].title == "Alpha" and by_name["alpha.jar"].mod_ids == ["alpha"]
    assert not by_name["beta.jar"].enabled
    issues = manager.check_compatibility(profile)
    assert any("отключён" in i.message and i.fix == ("enable", by_name["beta.jar"].id) for i in issues)
    manager.set_enabled(profile, by_name["beta.jar"], True)
    assert (mods_dir / "beta.jar").exists()
    assert not [i for i in manager.check_compatibility(profile) if i.level == "error"]
    (mods_dir / "alpha.jar").unlink()
    assert {m.file_name for m in manager.installed(profile)} == {"beta.jar"}


def test_removal_keeps_shared_dependencies(env):
    paths, db, profiles, manager, profile = env
    mods_dir = profiles.content_dir(profile)
    make_jar(mods_dir / "a.jar", "amod", depends={"bmod": "*", "smod": "*"})
    make_jar(mods_dir / "c.jar", "cmod", depends={"smod": "*"})
    make_jar(mods_dir / "b.jar", "bmod")
    make_jar(mods_dir / "s.jar", "smod")
    mods = {m.file_name: m for m in manager.installed(profile)}
    db.execute("UPDATE mods SET reason='dependency' WHERE file_name IN ('b.jar','s.jar')")
    (profiles.game_dir(profile) / "config").mkdir(exist_ok=True)
    (profiles.game_dir(profile) / "config" / "amod.json").write_text("{}", encoding="utf-8")
    (profiles.game_dir(profile) / "config" / "unrelated.toml").write_text("", encoding="utf-8")
    mods = {m.file_name: m for m in manager.installed(profile)}
    plan = manager.plan_removal(profile, [mods["a.jar"].id])
    assert [m.file_name for m in plan.orphans] == ["b.jar"]
    assert [(m.file_name, users) for m, users in plan.kept] == [("s.jar", ["Cmod"])]
    assert [p.name for p in plan.configs] == ["amod.json"]
    manager.apply_removal(profile, plan, [o.id for o in plan.orphans], [])
    assert sorted(p.name for p in mods_dir.iterdir()) == ["c.jar", "s.jar"]
    assert (profiles.game_dir(profile) / "config" / "amod.json").exists()  # без подтверждения конфиги не трогаем


def test_breaks_and_wrong_loader(env):
    paths, db, profiles, manager, profile = env
    mods_dir = profiles.content_dir(profile)
    make_jar(mods_dir / "a.jar", "a", breaks={"b": "*"})
    make_jar(mods_dir / "b.jar", "b")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/mods.toml", 'modLoader="javafml"\n[[mods]]\nmodId="forgemod"\nversion="1"\n'
                                          'displayName="Forge Mod"\n')
    (mods_dir / "forgemod.jar").write_bytes(buf.getvalue())
    issues = manager.check_compatibility(profile)
    texts = " | ".join(f"{i.title}: {i.message}" for i in issues)
    assert "Конфликтует" in texts
    assert "Forge Mod: Мод сделан для Forge" in texts


def test_version_ranges():
    from lumen.mods.versionrange import compare, matches

    assert compare("0.169.2+26.4", "0.120.0") == 1
    assert compare("1.0.0-beta.2", "1.0.0") == -1
    assert compare("1.0.0-beta.10", "1.0.0-beta.2") == 1
    assert matches("0.169.2+26.4", "<0.120.0") is False
    assert matches("1.12.3+mc26.4", ">=1.12 <2") is True
    assert matches("1.20.1", "1.20.x") is True and matches("1.21", "1.20.x") is False
    assert matches("1.20.4", "~1.20.1") is True and matches("1.21", "~1.20.1") is False
    assert matches("2.5", "^2.1") is True and matches("3.0", "^2.1") is False
    assert matches("47.2.0", "[47,)") is True and matches("46.0", "[47,)") is False
    assert matches("1.5", "[1.0,2.0)") is True and matches("2.0", "[1.0,2.0)") is False
    assert matches("1.0", ["<0.5", ">=0.9"]) is True
    assert matches("weird", ">=1.0") is None  # неизвестно — не считаем ошибкой
    assert matches("26.4", ">=1.20") is True


def test_breaks_respect_version_ranges(env):
    paths, db, profiles, manager, profile = env
    mods_dir = profiles.content_dir(profile)
    make_jar(mods_dir / "sodium.jar", "sodium", breaks={"iris": "<1.8.0"})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "iris", "version": "1.12.3+mc26.4"}))
    (mods_dir / "iris.jar").write_bytes(buf.getvalue())
    assert not [i for i in manager.check_compatibility(profile) if "Конфликтует" in i.message]
    (mods_dir / "iris.jar").unlink()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "iris", "version": "1.7.0"}))
    (mods_dir / "iris-old.jar").write_bytes(buf.getvalue())
    assert [i for i in manager.check_compatibility(profile) if "Конфликтует" in i.message]


def test_jarmeta_forge_toml(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/neoforge.mods.toml", """
modLoader="javafml"
loaderVersion="[1,)"
[[mods]]
modId="examplemod"
version="${file.jarVersion}"
displayName="Example Mod"
authors="Alice, Bob"
[[dependencies.examplemod]]
modId="neoforge"
type="required"
versionRange="[21,)"
[[dependencies.examplemod]]
modId="jei"
type="optional"
[[dependencies.examplemod]]
modId="badmod"
type="incompatible"
""")
        zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nImplementation-Version: 2.5.1\n")
    p = tmp_path / "ex.jar"
    p.write_bytes(buf.getvalue())
    meta = read_jar_meta(p)
    assert meta.loader == "neoforge" and meta.ids == ["examplemod"] and meta.version == "2.5.1"
    assert meta.depends == {"neoforge": "[21,)"} and meta.breaks == {"badmod": "*"}
    assert meta.authors == ["Alice", "Bob"]
