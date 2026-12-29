"""Regression tests for the code-audit fixes, perf wins, and packaging shrink."""

import hashlib
import json
import zipfile

import pack
from mod_update_checker import checker, downloads, installer, modrinth, report, scanner, serverinfo
from mod_update_checker.versioning import compare


def test_versioning_compare_is_transitive_across_prerelease_and_text_suffixes():
    """The triple (1.0.0.a, 1.0.0, 1.0.0-1) must not form a cycle."""
    versions = ("1.0.0.a", "1.0.0", "1.0.0-1")
    for a in versions:
        for b in versions:
            assert compare(a, b) == -compare(b, a)
            for c in versions:
                ab = compare(a, b)
                bc = compare(b, c)
                ac = compare(a, c)
                if ab > 0 and bc > 0:
                    assert ac > 0, (a, b, c, ab, bc, ac)
                if ab < 0 and bc < 0:
                    assert ac < 0, (a, b, c, ab, bc, ac)


def test_serverinfo_lower_bounds_ignores_spaced_upper_bound():
    bounds = serverinfo._lower_bounds(">= 1.21.4 < 1.22")
    assert "1.21.4" in bounds
    assert "1.22" not in bounds


def test_scanner_quilt_list_style_minecraft_dependency(tmp_path):
    jar_path = tmp_path / "quilt-mod.jar"
    quilt_json = {
        "schema_version": 1,
        "quilt_loader": {
            "id": "demo_quilt",
            "version": "1.2.3",
            "metadata": {"name": "Demo Quilt"},
            "depends": [
                {"id": "quilt_loader", "versions": ">=0.20.0"},
                {"id": "minecraft", "versions": ">=1.21.4 <1.22"},
            ],
        },
    }
    with zipfile.ZipFile(jar_path, "w") as zf:
        zf.writestr("quilt.mod.json", json.dumps(quilt_json))

    scanned = scanner.scan_jar(jar_path, hashes=False)
    assert scanned.mod_id == "demo_quilt"
    assert scanned.metadata is not None
    assert scanned.metadata.mc_range == ">=1.21.4 <1.22"


def test_retire_older_download_refuses_empty_sha1_record(tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    target = folder / "demo-1.0.jar"
    target.write_bytes(b"admin-owned-bytes")

    ledger = downloads.DownloadLedger(tmp_path / "ledger.json")
    entry = report.UpdateEntry(
        file_name="demo-1.0.jar",
        mod_id="demo",
        name="Demo",
        local_version="1.0",
        latest_version="2.0",
        download_sha1="a" * 40,
        download_filename="demo-2.0.jar",
    )
    ledger.record(
        downloads.entry_key(entry),
        file_name="demo-1.0.jar",
        sha1="",
        version="1.0",
        at="2026-01-01T00:00:00Z",
        installed_file="demo-1.0.jar",
    )

    dl = downloads.Downloader(
        options=downloads.DownloadOptions(folder=folder),
        http=None,  # type: ignore[arg-type]
        ledger=ledger,
    )
    assert dl._retire_older_download(entry) is None
    assert target.exists()


def test_download_ledger_save_short_circuits_when_clean(tmp_path, monkeypatch):
    ledger_path = tmp_path / "ledger.json"
    ledger = downloads.DownloadLedger(ledger_path)
    writes = []
    real_write = downloads.write_json

    def spy_write(path, payload, **kwargs):
        writes.append(path)
        return real_write(path, payload, **kwargs)

    monkeypatch.setattr(downloads, "write_json", spy_write)
    ledger.save()
    assert writes == []

    ledger.record("k1", file_name="a.jar", sha1="1" * 40, version="1.0", at="2026-01-01T00:00:00Z")
    ledger.save()
    assert len(writes) == 1
    ledger.save()
    assert len(writes) == 1


def test_sweep_consumed_downloads_removes_forgotten_orphan(tmp_path):
    mods_dir = tmp_path / "mods"
    dl_dir = tmp_path / "downloads"
    mods_dir.mkdir()
    dl_dir.mkdir()

    old_jar = mods_dir / "foo-1.0.jar"
    old_jar.write_bytes(b"old-version")

    new_bytes = b"new-version-payload"
    new_sha1 = hashlib.sha1(new_bytes).hexdigest()
    orphan_jar = dl_dir / "foo-2.0.orphan.jar"
    orphan_jar.write_bytes(new_bytes)
    admin_jar = dl_dir / "hand-placed.jar"
    admin_jar.write_bytes(b"hands-off")

    ledger = downloads.DownloadLedger(tmp_path / "ledger.json")
    ledger.mark_consumed(new_sha1)
    ledger.save()

    opts = installer.InstallOptions(
        mods_folder=mods_dir,
        downloads_folder=dl_dir,
    )
    removed = installer._sweep_consumed_downloads(ledger, opts)
    assert removed == ["foo-2.0.orphan.jar"]
    assert not orphan_jar.exists()
    assert admin_jar.exists()


def test_channel_fallback_filters_by_server_mc_version():
    """When beta is excluded, channel fallback must not pick a release for another MC version."""
    mod = scanner.ScannedMod(
        file_name="demo-1.0.jar",
        path="/mods/demo-1.0.jar",
        sha1="1" * 40,
        metadata=scanner.ModMetadata(
            mod_id="demo",
            name="Demo",
            version="1.0.0",
            loader="fabric",
            metadata_file="fabric.mod.json",
        ),
    )
    entry = report.UpdateEntry(
        file_name=mod.file_name,
        mod_id=mod.mod_id,
        name=mod.name,
        local_version="1.0.0",
    )
    local_ver = modrinth.ModrinthVersion(
        id="v100",
        project_id="proj1",
        version_number="1.0.0",
        version_type="release",
        game_versions=("1.21.4",),
        loaders=("fabric",),
        date_published="2026-01-01T00:00:00Z",
        files=(
            modrinth.ModrinthFile(
                filename="demo-1.0.jar", url="https://x/1.jar", sha1="1" * 40
            ),
        ),
    )
    beta_1214 = modrinth.ModrinthVersion(
        id="v200b",
        project_id="proj1",
        version_number="2.0.0-beta.1",
        version_type="beta",
        game_versions=("1.21.4",),
        loaders=("fabric",),
        date_published="2026-02-01T00:00:00Z",
        files=(
            modrinth.ModrinthFile(
                filename="demo-2.0b.jar", url="https://x/2b.jar", sha1="2" * 40
            ),
        ),
    )
    release_1215 = modrinth.ModrinthVersion(
        id="v210",
        project_id="proj1",
        version_number="2.1.0",
        version_type="release",
        game_versions=("1.21.5",),
        loaders=("fabric",),
        date_published="2026-03-01T00:00:00Z",
        files=(
            modrinth.ModrinthFile(
                filename="demo-2.1.jar", url="https://x/21.jar", sha1="3" * 40
            ),
        ),
    )

    chk = checker.Checker(
        options=checker.CheckOptions(loader="fabric", include_beta=False, include_alpha=False),
    )
    server = serverinfo.ServerContext(loader="fabric", mc_version="1.21.4")
    chk._apply_modrinth(
        mod=mod,
        entry=entry,
        local_version=local_ver,
        latest_by_hash={mod.sha1: beta_1214},
        project=None,
        context={"proj1": [release_1215, beta_1214]},
        context_failures=set(),
        latest_failed=False,
        server=server,
    )
    assert entry.status == report.STATUS_NO_COMPATIBLE_BUILD
    assert entry.download_url == ""


def test_settle_by_versions_does_not_record_download_for_excluded_prerelease_or_wrong_mc():
    chk = checker.Checker(
        options=checker.CheckOptions(loader="fabric", include_beta=False, include_alpha=False),
    )
    server = serverinfo.ServerContext(loader="fabric", mc_version="1.21.4")

    beta_only = [
        modrinth.ModrinthVersion(
            id="vb",
            project_id="p1",
            version_number="2.0.0-beta.1",
            version_type="beta",
            game_versions=("1.21.4",),
            loaders=("fabric",),
            date_published="2026-02-01T00:00:00Z",
            files=(
                modrinth.ModrinthFile(
                    filename="b.jar", url="https://x/b.jar", sha1="b" * 40
                ),
            ),
        )
    ]
    entry1 = report.UpdateEntry(file_name="m.jar", mod_id="m", name="M", local_version="1.0.0")
    chk._settle_by_versions(
        entry1,
        beta_only,
        server,
        "https://modrinth.com/mod/m",
        "M",
        report.MATCHED_BY_MANUAL,
        "note.mapped_to",
        {"target": "m"},
    )
    assert entry1.status == report.STATUS_NO_COMPATIBLE_BUILD
    assert entry1.download_url == ""

    wrong_mc = [
        modrinth.ModrinthVersion(
            id="vr",
            project_id="p1",
            version_number="2.0.0",
            version_type="release",
            game_versions=("1.21.5",),
            loaders=("fabric",),
            date_published="2026-03-01T00:00:00Z",
            files=(
                modrinth.ModrinthFile(
                    filename="r.jar", url="https://x/r.jar", sha1="c" * 40
                ),
            ),
        )
    ]
    entry2 = report.UpdateEntry(file_name="m2.jar", mod_id="m2", name="M2", local_version="1.0.0")
    chk._settle_by_versions(
        entry2,
        wrong_mc,
        server,
        "https://modrinth.com/mod/m2",
        "M2",
        report.MATCHED_BY_MANUAL,
        "note.mapped_to",
        {"target": "m2"},
    )
    assert entry2.status == report.STATUS_NO_COMPATIBLE_BUILD
    assert entry2.download_url == ""


def test_pack_strips_class_attribute_docstrings_and_minifies_json(tmp_path):
    out = tmp_path / "out.mcdr"
    pack.build(out)
    with zipfile.ZipFile(out) as zf:
        cfg_src = zf.read("mod_update_checker/config.py").decode("utf-8")
        assert "服务器" not in cfg_src
        lang_raw = zf.read("mod_update_checker/lang/en_us.json").decode("utf-8")
        assert "\n  " not in lang_raw
        assert json.loads(lang_raw)
