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
