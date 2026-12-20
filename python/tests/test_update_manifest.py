import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / ".github" / "scripts" / "update_manifest.py"
spec = importlib.util.spec_from_file_location("update_manifest", SCRIPT)
update_manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_manifest)


def write_manifest(path, unstable):
    manifest = {
        "schema": 1,
        "generated_at": "2026-12-01T00:00:00+00:00",
        "channels": {
            "stable": [],
            "beta": [{"kind": "release", "label": "v3.1.3-beta"}],
            "unstable": unstable,
        },
    }
    path.write_text(json.dumps(manifest))
    return manifest


def run(*argv):
    args = update_manifest.parser().parse_args(list(argv))
    args.func(args)


@pytest.mark.unit
def test_prune_removes_builds_of_closed_prs(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(
        path,
        [
            {"kind": "trunk", "label": "nixos-d1657e6"},
            {"kind": "pr", "number": 700, "label": "PR#700-615cd32"},
            {"kind": "pr", "number": 699, "label": "PR#699-33d2f6f"},
            {"kind": "pr", "number": 379, "label": "PR#379-97a983c"},
        ],
    )

    run("prune", "--manifest", str(path), "--open", "700", "--open", "379")

    data = json.loads(path.read_text())
    labels = [item["label"] for item in data["channels"]["unstable"]]
    assert labels == ["nixos-d1657e6", "PR#700-615cd32", "PR#379-97a983c"]
    assert data["channels"]["beta"] == [{"kind": "release", "label": "v3.1.3-beta"}]


@pytest.mark.unit
def test_prune_leaves_file_alone_when_nothing_is_closed(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [{"kind": "pr", "number": 700, "label": "PR#700-615cd32"}])
    before = path.read_text()

    run("prune", "--manifest", str(path), "--open", "700")

    assert path.read_text() == before


@pytest.mark.unit
def test_prune_needs_open_or_none_open(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [{"kind": "pr", "number": 700, "label": "PR#700-615cd32"}])

    with pytest.raises(SystemExit):
        run("prune", "--manifest", str(path))


@pytest.mark.unit
def test_prune_refuses_open_with_none_open(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [{"kind": "pr", "number": 700, "label": "PR#700-615cd32"}])

    with pytest.raises(SystemExit):
        run("prune", "--manifest", str(path), "--open", "700", "--none-open")


@pytest.mark.unit
def test_prune_with_no_open_pr_removes_all_pr_builds(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(
        path,
        [
            {"kind": "trunk", "label": "nixos-d1657e6"},
            {"kind": "pr", "number": 700, "label": "PR#700-615cd32"},
        ],
    )

    run("prune", "--manifest", str(path), "--none-open")

    data = json.loads(path.read_text())
    labels = [item["label"] for item in data["channels"]["unstable"]]
    assert labels == ["nixos-d1657e6"]
    assert data["channels"]["beta"] == [{"kind": "release", "label": "v3.1.3-beta"}]


def release(path, tag, *extra):
    run(
        "release",
        "--manifest",
        str(path),
        "--repository",
        "example/PiFinder",
        "--sha",
        "0" * 40,
        "--tag",
        tag,
        "--version",
        tag.lstrip("v"),
        "--release-type",
        "beta",
        "--store-path",
        "/nix/store/" + "a" * 32 + "-nixos-system-pifinder",
        "--skip-cache-check",
        *extra,
    )
    data = json.loads(path.read_text())
    return next(item for item in data["channels"]["beta"] if item.get("label") == tag)


@pytest.mark.unit
def test_release_writes_only_the_current_key_pair(tmp_path):
    path = tmp_path / "update-manifest.json"
    entry = release(
        path,
        "v3.1.4-beta",
        "--migration-url",
        "https://example.invalid/m.tar.zst",
        "--migration-sha256-url",
        "https://example.invalid/m.tar.zst.sha256",
    )
    assert entry["migration_v3_url"] == "https://example.invalid/m.tar.zst"
    assert (
        entry["migration_v3_sha256_url"] == "https://example.invalid/m.tar.zst.sha256"
    )
    assert not set(entry) & set(update_manifest.DROPPABLE_KEYS)


@pytest.mark.unit
def test_release_reuses_the_newest_tarball(tmp_path):
    path = tmp_path / "update-manifest.json"
    release(
        path,
        "v3.1.4-beta",
        "--migration-url",
        "https://example.invalid/m.tar.zst",
        "--migration-sha256-url",
        "https://example.invalid/m.tar.zst.sha256",
    )
    entry = release(path, "v3.1.5-beta", "--migration-from-manifest")
    assert entry["migration_v3_url"] == "https://example.invalid/m.tar.zst"


@pytest.mark.unit
def test_release_without_a_tarball_in_the_manifest(tmp_path):
    """A manifest that lost its tarball keys still takes a release."""
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [])
    entry = release(path, "v3.1.5-beta", "--migration-from-manifest")
    assert entry["migration_v3_url"] is None
    assert entry["migration_v3_sha256_url"] is None


@pytest.mark.unit
def test_newest_migration_takes_the_newest_current_pair():
    manifest = {
        "channels": {
            "stable": [
                {
                    "built_at": "2026-12-01T00:00:00+00:00",
                    "migration_v3_url": "https://example.invalid/old.tar.zst",
                    "migration_v3_sha256_url": "https://example.invalid/old.sha256",
                }
            ],
            "beta": [
                {
                    "built_at": "2026-12-10T00:00:00+00:00",
                    "migration_v3_url": "https://example.invalid/new.tar.zst",
                    "migration_v3_sha256_url": "https://example.invalid/new.sha256",
                },
                {"built_at": "2026-12-12T00:00:00+00:00", "migration_v3_url": None},
                "text",
            ],
            "unstable": [],
        }
    }
    assert update_manifest.newest_migration(manifest) == (
        "https://example.invalid/new.tar.zst",
        "https://example.invalid/new.sha256",
    )


@pytest.mark.unit
def test_newest_migration_ignores_an_older_key_pair(capsys):
    manifest = {
        "channels": {
            "stable": [],
            "beta": [
                {
                    "built_at": "2026-12-10T00:00:00+00:00",
                    "migration_v2_url": "https://example.invalid/v2.tar.zst",
                    "migration_v2_sha256_url": "https://example.invalid/v2.sha256",
                    "migration_url": "https://example.invalid/v1.tar.zst",
                    "migration_sha256_url": "https://example.invalid/v1.sha256",
                }
            ],
            "unstable": [],
        }
    }
    assert update_manifest.newest_migration(manifest) == (None, None)
    assert "::warning::" in capsys.readouterr().out


@pytest.mark.unit
def test_drop_keys_removes_the_pair_of_an_older_release(tmp_path):
    path = tmp_path / "update-manifest.json"
    manifest = {
        "schema": 1,
        "generated_at": "2026-12-01T00:00:00+00:00",
        "channels": {
            "stable": [
                {
                    "label": "v3.1.3",
                    "migration_v2_url": "https://example.invalid/a.tar.zst",
                    "migration_v2_sha256_url": "https://example.invalid/a.sha256",
                    "migration_v3_url": "https://example.invalid/b.tar.zst",
                    "migration_v3_sha256_url": "https://example.invalid/b.sha256",
                }
            ],
            "beta": [
                {"label": "v3.1.3-beta", "migration_v2_url": None},
                {"label": "v3.1.2-beta"},
            ],
            "unstable": [{"label": "nixos-d1657e6", "migration_v2_url": "x"}],
        },
    }
    path.write_text(json.dumps(manifest))

    run(
        "drop-keys",
        "--manifest",
        str(path),
        "--key",
        "migration_v2_url",
        "--key",
        "migration_v2_sha256_url",
    )

    data = json.loads(path.read_text())
    assert data["channels"]["stable"] == [
        {
            "label": "v3.1.3",
            "migration_v3_url": "https://example.invalid/b.tar.zst",
            "migration_v3_sha256_url": "https://example.invalid/b.sha256",
        }
    ]
    assert data["channels"]["beta"] == [
        {"label": "v3.1.3-beta"},
        {"label": "v3.1.2-beta"},
    ]
    assert data["channels"]["unstable"] == [{"label": "nixos-d1657e6"}]


@pytest.mark.unit
def test_drop_keys_leaves_file_alone_when_no_entry_has_the_key(tmp_path):
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [{"kind": "trunk", "label": "nixos-d1657e6"}])
    before = path.read_text()

    run("drop-keys", "--manifest", str(path), "--key", "migration_v2_url")

    assert path.read_text() == before


@pytest.mark.unit
@pytest.mark.parametrize("key", ["migration_v3_url", "store_path", "version"])
def test_drop_keys_refuses_a_key_in_use(tmp_path, key):
    path = tmp_path / "update-manifest.json"
    write_manifest(path, [])

    with pytest.raises(SystemExit):
        run("drop-keys", "--manifest", str(path), "--key", key)
