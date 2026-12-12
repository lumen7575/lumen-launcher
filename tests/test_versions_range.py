"""Списки версий: все релизы до 1.0, Forge только там, где есть установщик."""
from lumen.versions.loaders import forge_has_installer, mc_version_key


def test_mc_version_key():
    assert mc_version_key("1.0") == (1, 0)
    assert mc_version_key("1.7.10_pre4") == (1, 7, 10)
    assert mc_version_key("1.20.1") == (1, 20, 1)
    assert mc_version_key("26.3") == (26, 3)
    assert mc_version_key("1.5.2") > mc_version_key("1.5.1")
    assert mc_version_key("1.10") > mc_version_key("1.9.4")


def test_forge_only_where_installer_exists():
    for old in ("1.1", "1.2.5", "1.3.2", "1.4.7", "1.5", "1.5.1"):
        assert not forge_has_installer(old), old
    for ok in ("1.5.2", "1.6.4", "1.7.10", "1.7.10_pre4", "1.12.2", "1.20.1", "26.3"):
        assert forge_has_installer(ok), ok


def test_forge_list_filters_old_versions(tmp_path):
    from lumen.versions.loaders import LoaderService

    class FakeHttp:
        def get_json(self, url, cache_ttl=None):
            if url.endswith("maven-metadata.json"):
                return {"1.2.5": ["1.2.5-3.4.9.171"], "1.5.2": ["1.5.2-7.8.1.738"], "1.7.10": ["1.7.10-10.13.4.1614"]}
            return {"promos": {}}

    service = LoaderService.__new__(LoaderService)
    service.http = FakeHttp()
    assert service.supported_mc_versions("forge") == {"1.5.2", "1.7.10"}
    assert service.loader_versions("forge", "1.2.5") == []
    assert [v.version for v in service.loader_versions("forge", "1.5.2")] == ["7.8.1.738"]


def test_version_range_hint():
    from lumen.ui.dialogs.new_profile import version_range_hint

    releases = ["26.4", "1.21.1", "1.14", "1.7.10", "1.5.2", "1.0"]
    assert "1.0" in version_range_hint("vanilla", [], releases)
    assert "26.4" in version_range_hint("vanilla", [], releases)
    fabric = version_range_hint("fabric", ["26.4", "1.21.1", "1.14", "25w01a"], releases)
    assert "1.14" in fabric and "Vanilla" in fabric
    assert "1.5.2" in version_range_hint("forge", ["26.4", "1.7.10", "1.5.2"], releases)
    assert version_range_hint("forge", releases, releases) == ""  # поддерживает всё — подсказка не нужна
