"""Keep the saved projection verifiable while the catalogue changes."""

import hashlib
import json

import pytest

from cellstructuremech import text_map_site as site
from scripts import embedding_pipeline as pipeline
from tests.test_text_map_inputs import write_record


@pytest.fixture
def snapshot(tmp_path, monkeypatch, repo_root):
    """Use the real validator with forty synthetic points and the site's projection settings."""
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf/text_map.yaml").write_text("enabled: true\n")
    monkeypatch.setattr(site, "load_pipeline", lambda *args, **kwargs: pipeline)
    for i in range(40):
        write_record(tmp_path, f"{i}.yaml", identifier=f"TEST:{i}", label=f"Test {i}")
    inputs = tmp_path / "saved.jsonl"
    site.export_inputs(tmp_path, inputs)
    source = tmp_path / "data/text_map"
    original = pipeline.current_bundle(repo_root / "data/text_map")
    manifest = json.loads((original / "manifest.json").read_bytes())
    manifest["inputs"] = pipeline.inspect_inputs(inputs)
    manifest["coverage"].update(total=40, eligible=40, displayed=40)
    manifest["source_vectors"]["shape"][0] = 40
    points = []
    for i, row in enumerate(pipeline.select_records(inputs, 50000, 42)):
        row.pop("text")
        points.append(dict(row, x=i, y=-i))
    files = {
        "points.json": pipeline.canonical(points) + b"\n",
        "index.html": pipeline.render_html(site.MAP_TITLE, points, 40).encode(),
    }
    manifest["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    generation = source / pipeline.manifest_identity(manifest)
    pipeline.atomic_json(generation / "manifest.json", manifest)
    for name, data in files.items():
        (generation / name).write_bytes(data)
    pipeline.atomic_json(source / "current.json", {
        "bundle": generation.name, "manifest_sha256": pipeline.digest_file(generation / "manifest.json"),
    })
    pipeline.validate_bundle(generation, input_path=inputs)
    return generation, points


@pytest.mark.parametrize(("edit", "summary"), [
    ("description", "1 changed, 0 added, 0 removed"),
    ("rename", "1 changed, 0 added, 0 removed"),
    ("add", "0 changed, 1 added, 0 removed"),
    ("remove", "0 changed, 0 added, 1 removed"),
    ("replace_two", "0 changed, 2 added, 2 removed"),
])
def test_ordinary_edits_keep_saved_positions_and_current_destinations(
    tmp_path, snapshot, edit, summary, capsys,
):
    generation, points = snapshot
    records = tmp_path / "data/structures/example"
    if edit == "description":
        write_record(tmp_path, "0.yaml", identifier="TEST:0", label="Test 0", definition="Revised.")
    elif edit == "rename":
        (records / "0.yaml").unlink()
        write_record(tmp_path, "new.yaml", identifier="TEST:0", label="Current name")
    elif edit == "add":
        write_record(tmp_path, "extra.yaml", identifier="TEST:40", label="Added")
    elif edit == "remove":
        (records / "0.yaml").unlink()
    else:
        for i in range(2):
            write_record(tmp_path, f"{i}.yaml", identifier=f"NEW:{i}", label="Replacement")
    published = tmp_path / "public"
    (published / "structures/example").mkdir(parents=True)
    for path in records.glob("*.yaml"):
        (published / "structures/example" / path.with_suffix(".html").name).touch()
    with site.prepare_text_map(tmp_path) as prepared:
        prepared.stage(published)
    assert summary in capsys.readouterr().out
    target = published / "text-map"
    shown = json.loads((target / "points.json").read_bytes())
    html = (target / "index.html").read_text()
    assert html == pipeline.render_html(site.MAP_TITLE, shown, len(list(records.glob("*.yaml"))))
    assert json.loads((generation / "points.json").read_bytes()) == points
    by_id = {row["identifier"]: row for row in shown}
    assert len(by_id) == {"remove": 39, "replace_two": 38}.get(edit, 40)
    for old in points:
        if old["identifier"] in by_id:
            new = by_id[old["identifier"]]
            assert (new["x"], new["y"], new["text_sha256"]) == (old["x"], old["y"], old["text_sha256"])
    if edit == "rename":
        assert by_id["TEST:0"]["label"] == "Current name"
        assert by_id["TEST:0"]["page"] == "structures/example/new.html"
    if edit in ("remove", "replace_two"):
        assert "TEST:0" not in by_id
    manifest = json.loads((target / "manifest.json").read_bytes())
    for name in ("points.json", "index.html"):
        assert manifest["files"][name] == pipeline.digest_file(target / name)


def test_retired_points_do_not_count_towards_coverage(tmp_path, snapshot):
    for i in range(4):
        write_record(tmp_path, f"{i}.yaml", identifier=f"NEW:{i}")
    with pytest.raises(ValueError, match="95%.*36/40"), site.prepare_text_map(tmp_path):
        pass


def test_stale_inputs_do_not_excuse_a_damaged_map(tmp_path, snapshot):
    generation, _ = snapshot
    write_record(tmp_path, "0.yaml", identifier="TEST:0", label="Current")
    (generation / "points.json").write_text("[]")
    with pytest.raises(ValueError, match="checksum"), site.prepare_text_map(tmp_path):
        pass
