"""Publication requires an explicit switch and current validated full inputs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

from cellstructuremech import text_map_site as site

READER = """<script>const rows = JSON.parse(document.getElementById('points').textContent)</script>"""


def configure(root: Path, value="false"):
    config = root / "conf" / "text_map.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"enabled: {value}\n")


def fake_pipeline():
    calls = []
    profile = {
        "model": "BAAI/bge-large-en-v1.5",
        "revision": "d4aa6901d3a41ba39fb536a557fa166f842b0e09",
        "dimension": 1024,
        "max_seq_length": 512,
    }
    manifest = {
        "encoder": profile,
        "projection": {
            "implementation": "pacmap.PaCMAP",
            "seed": 42,
            "requested_neighbors": 15,
            "library_versions": {"pacmap": "0.9.1"},
        },
        "coverage": {"displayed": 1, "omitted": 0, "maximum": 50000},
    }

    def validate(bundle, *, input_path):
        assert json.loads(input_path.read_text()) == {"page": "structures/example.html"}
        calls.append(("validate", bundle, input_path))
        return manifest

    def stage(output, published_dir, *, input_path, expected_bundle):
        assert json.loads(input_path.read_text()) == {"page": "structures/example.html"}
        calls.append(("stage", output, published_dir, expected_bundle))
        return manifest

    pipeline = SimpleNamespace(
        MODEL=profile["model"],
        MODEL_REVISION=profile["revision"],
        MODEL_DIMENSION=1024,
        MAX_SEQ_LENGTH=512,
        current_bundle=lambda output: output / ("a" * 64),
        validate_bundle=validate,
        stage_map=stage,
    )
    return pipeline, calls, manifest


def enable_fixture(root, monkeypatch):
    configure(root, "true")
    source = root / "data" / "text_map"
    source.mkdir(parents=True)
    (source / "current.json").write_text("{}")
    pipeline, calls, manifest = fake_pipeline()
    generation = pipeline.current_bundle(source)
    generation.mkdir()
    (generation / "points.json").write_text('[{"page":"structures/example.html"}]')
    (generation / "index.html").write_text(
        '<script id="points" type="application/json">[{"page":"structures/example.html"}]</script>' + READER
    )
    monkeypatch.setattr(site, "load_pipeline", lambda _root: pipeline)

    def export(actual_root, output, **kwargs):
        assert actual_root == root
        assert not kwargs, "publication cannot request a canary or limited input set"
        output.write_text(json.dumps({"page": "structures/example.html"}))
        return {"scope": "full", "records": 1}

    monkeypatch.setattr(site, "export_inputs", export)
    return pipeline, calls, manifest


def test_disabled_map_requires_no_runtime_or_artifact(tmp_path, monkeypatch):
    configure(tmp_path)
    monkeypatch.setattr(site, "load_pipeline", lambda _root: pytest.fail("disabled map loaded runtime"))
    with site.prepare_text_map(tmp_path) as ready:
        assert ready is None


def test_enabled_map_missing_bundle_fails(tmp_path):
    configure(tmp_path, "true")
    with pytest.raises(ValueError, match="current.json"), site.prepare_text_map(tmp_path):
        pass


def test_enabled_map_missing_shared_runtime_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAW_EMBEDDING_PIPELINE", raising=False)
    configure(tmp_path, "true")
    source = tmp_path / "data" / "text_map"
    source.mkdir(parents=True)
    (source / "current.json").write_text("{}")
    with pytest.raises(ValueError, match="CLAW-governed"), site.prepare_text_map(tmp_path):
        pass


@pytest.mark.parametrize("value", ["1", "'true'", "null", "[]"])
def test_enablement_requires_an_actual_boolean(tmp_path, value):
    configure(tmp_path, value)
    with pytest.raises(ValueError, match="enabled boolean"), site.prepare_text_map(tmp_path):
        pass


def test_enabled_map_uses_fresh_full_inputs_and_canonical_stage(tmp_path, monkeypatch):
    _, calls, _ = enable_fixture(tmp_path, monkeypatch)
    destination = tmp_path / "published/structures/example.html"
    destination.parent.mkdir(parents=True)
    destination.touch()
    with site.prepare_text_map(tmp_path) as ready:
        inputs = ready.inputs
        ready.stage(tmp_path / "published")
        assert calls[-1] == (
            "stage",
            tmp_path / "data" / "text_map",
            tmp_path / "published" / "text-map",
            "a" * 64,
        )
    assert not inputs.exists()
    assert calls[0][0] == "validate"


@pytest.mark.parametrize("damage", ["wrong_link", "hidden_first_block", "late_block"])
def test_rehashed_viewer_is_rejected_before_publication(tmp_path, repo_root, monkeypatch, damage):
    """Recompute the checksums and pointer so only the viewer check can catch the error."""
    pipeline = site.load_pipeline(repo_root)
    original = pipeline.current_bundle(repo_root / "data/text_map")
    points = json.loads((original / "points.json").read_text())
    html = (original / "index.html").read_text()
    start = html.index('<script id="points"')
    end = html.index("</script>", start) + len("</script>")
    block = html[start:end]
    wrong = block.replace(points[0]["page"], points[1]["page"], 1)
    if damage == "hidden_first_block":
        # Browsers keep the first id. Converting attributes to a dict keeps the last.
        hidden = wrong.replace('id="points"', 'id="points" ID="ignored"')
        changed = html[:start] + hidden + html[start:]
    elif damage == "late_block":
        changed = (html[:start] + html[end:]).replace("</html>", block + "</html>")
    else:
        changed = html[:start] + wrong + html[end:]
    assert changed != html
    manifest = json.loads((original / "manifest.json").read_text())
    manifest["files"]["index.html"] = hashlib.sha256(changed.encode()).hexdigest()
    source = tmp_path / "data/text_map"
    bundle = source / pipeline.manifest_identity(manifest)
    pipeline.atomic_json(bundle / "manifest.json", manifest)
    (bundle / "points.json").write_bytes((original / "points.json").read_bytes())
    (bundle / "index.html").write_text(changed)
    pipeline.atomic_json(
        source / "current.json",
        {"bundle": bundle.name, "manifest_sha256": pipeline.digest_file(bundle / "manifest.json")},
    )
    assert pipeline.current_bundle(source) == bundle
    assert pipeline.validate_bundle(bundle) == manifest
    configure(tmp_path, "true")
    export = site.export_inputs
    monkeypatch.setattr(site, "export_inputs", lambda root, output: export(repo_root, output))
    monkeypatch.setattr(site, "load_pipeline", lambda root: pipeline)
    with pytest.raises(ValueError, match="viewer"), site.prepare_text_map(tmp_path):
        pass


@pytest.mark.parametrize("damage", [
    "missing", "duplicate", "malformed", "unclosed", "wrong_type",
    "repeated_type", "repeated_other_attribute", "missing_reader",
])
def test_viewer_requires_one_complete_json_payload(tmp_path, monkeypatch, damage):
    pipeline, _, _ = enable_fixture(tmp_path, monkeypatch)
    viewer = pipeline.current_bundle(tmp_path / "data/text_map") / "index.html"
    html = viewer.read_text()
    viewer.write_text({
        "missing": html.replace('id="points"', 'id="other"'),
        "duplicate": html * 2,
        "malformed": html.replace("[", "broken"),
        "unclosed": html.replace("</script>", "", 1),
        "repeated_type": html.replace('id="points"', 'type="text/plain" id="points"'),
        "repeated_other_attribute": html.replace('id="points"', 'id="points" lang="en" LANG="de"'),
        "missing_reader": html.removesuffix(READER),
        "wrong_type": html.replace("application/json", "text/plain"),
    }[damage])
    with pytest.raises(ValueError, match="viewer"), site.prepare_text_map(tmp_path):
        pass


def test_viewer_compares_decoded_json_including_escaped_text(tmp_path, monkeypatch):
    pipeline, _, _ = enable_fixture(tmp_path, monkeypatch)
    bundle = pipeline.current_bundle(tmp_path / "data/text_map")
    (bundle / "points.json").write_text('[{"label":"A&B < C", "x":1}]')
    (bundle / "index.html").write_text(
        r'<script type="application/json" id="points">[{"x":1,"label":"A\u0026B \u003c C"}]</script>'
        + READER
    )
    with site.prepare_text_map(tmp_path) as ready:
        assert ready is not None


def test_legacy_encoder_cannot_be_published_as_the_common_space(tmp_path, monkeypatch):
    _, _, manifest = enable_fixture(tmp_path, monkeypatch)
    manifest["encoder"] = {"model": "MiniLM", "revision": "0" * 40, "dimension": 384}
    with pytest.raises(ValueError, match="pinned fleet BGE"), site.prepare_text_map(tmp_path):
        pass


def test_injected_projector_cannot_reach_the_site_build(tmp_path, monkeypatch):
    _, _, manifest = enable_fixture(tmp_path, monkeypatch)
    manifest["projection"]["implementation"] = "injected-projector"
    with pytest.raises(ValueError, match="actual PaCMAP"), site.prepare_text_map(tmp_path):
        pass


def test_subset_receipt_cannot_reach_publication(tmp_path, monkeypatch):
    enable_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(site, "export_inputs", lambda _root, _output: {"scope": "subset"})
    with pytest.raises(ValueError, match="full-corpus"), site.prepare_text_map(tmp_path):
        pass


def test_navigation_is_conditional_and_uses_relative_site_root():
    templates = Path(__file__).resolve().parents[1] / "src" / "cellstructuremech" / "templates"
    env = Environment(loader=FileSystemLoader(str(templates)))
    template = env.get_template("base.html")
    context = {"root": "../../", "stats": {"extracted_at": "fixture"}}
    assert "Semantic text map" not in template.render(text_map_enabled=False, **context)
    assert 'href="../../text-map/"' in template.render(text_map_enabled=True, **context)


def test_invalid_map_preflight_preserves_existing_published_pages(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from scripts import render_pages

    configure(tmp_path, "true")
    published = tmp_path / "published"
    published.mkdir()
    old = published / "index.html"
    old.write_text("existing published site")
    monkeypatch.setattr(render_pages, "REPO_ROOT", tmp_path)
    with pytest.raises(ValueError, match="current.json"):
        render_pages.render(published, replace=True)
    assert old.read_text() == "existing published site"


@pytest.fixture
def existing_site(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from scripts import render_pages

    configure(tmp_path)
    monkeypatch.setattr(render_pages, "REPO_ROOT", tmp_path)
    published = tmp_path / "pages"
    published.mkdir()
    (published / "index.html").write_text("old index")
    (published / "old.css").write_text("old asset")

    def build(staged, *, text_map_enabled):
        assert not text_map_enabled
        (staged / "index.html").write_text("new index")
        (staged / "new.css").write_text("new asset")

    def check_size(root, staged):
        assert root == tmp_path
        assert (published / "index.html").read_text() == "old index"
        assert (published / "old.css").read_text() == "old asset"
        assert (staged / "new.css").read_text() == "new asset"
        return 18

    monkeypatch.setattr(render_pages, "_render", build)
    monkeypatch.setattr(render_pages, "check_publication_size", check_size)
    return render_pages, published


def assert_old_site(published):
    assert (published / "index.html").read_text() == "old index"
    assert (published / "old.css").read_text() == "old asset"
    assert {entry.name for entry in published.iterdir()} == {"index.html", "old.css"}
    assert {entry.name for entry in published.parent.iterdir()} == {"conf", "pages"}


def assert_new_site(published):
    assert {entry.name for entry in published.iterdir()} == {"index.html", "new.css"}
    assert (published / "index.html").read_text() == "new index"
    assert (published / "new.css").read_text() == "new asset"


def test_closed_output_pipe_after_swap_is_a_warning(existing_site, monkeypatch, capsys):
    renderer, published = existing_site
    monkeypatch.setattr(sys, "argv", ["render_pages.py", "--out", str(published)])
    reader, writer = os.pipe()
    os.close(reader)
    with (
        io.TextIOWrapper(os.fdopen(writer, "wb", buffering=0), write_through=True) as pipe,
        redirect_stdout(pipe),
    ):
        assert renderer.main() == 0

    assert_new_site(published)
    assert {p.name for p in published.parent.iterdir()} == {"conf", "pages"}
    warning = capsys.readouterr().err
    assert "warning" in warning.lower() and str(published) in warning


def test_cleanup_failure_reports_the_leftover_folder_after_swap(existing_site, monkeypatch, capsys):
    renderer, published = existing_site
    monkeypatch.setattr(sys, "argv", ["render_pages.py", "--out", str(published)])
    remove = renderer.shutil.rmtree

    def fail_cleanup(path, *args, **kwargs):
        if Path(path).name.startswith(".pages-build-"):
            assert_new_site(published)
            raise PermissionError("cleanup denied")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(renderer.shutil, "rmtree", fail_cleanup)
    assert renderer.main() == 0
    assert_new_site(published)
    leftover, = published.parent.glob(".pages-build-*")
    assert (leftover / "site" / "index.html").read_text() == "old index"
    warning = capsys.readouterr().err
    assert "warning" in warning.lower() and str(leftover) in warning and "cleanup denied" in warning


def test_partial_copy_never_reaches_live_site(existing_site, monkeypatch):
    renderer, published = existing_site
    original = published.stat().st_ino

    def partial_copy(source, target, **kwargs):
        Path(target).mkdir(exist_ok=True)
        (Path(target) / "index.html").write_text("incomplete")
        raise OSError("disk full during final copy")

    monkeypatch.setattr(renderer.shutil, "copytree", partial_copy)
    try:
        renderer.render(published, replace=True)
    except OSError:
        assert_old_site(published)
        raise
    assert published.stat().st_ino != original
    assert_new_site(published)
    assert {entry.name for entry in published.parent.iterdir()} == {"conf", "pages"}


def test_failed_asset_copy_in_sibling_build_preserves_live_site(existing_site, monkeypatch):
    renderer, published = existing_site
    builds = []

    def interrupted(staged, *, text_map_enabled):
        builds.append(staged)
        (staged / "index.html").write_text("partial asset")
        raise OSError("disk full during asset copy")

    monkeypatch.setattr(renderer, "_render", interrupted)
    with pytest.raises(OSError, match="asset copy"):
        renderer.render(published, replace=True)
    assert_old_site(published)
    assert builds[0].is_relative_to(published.parent)
    assert not builds[0].is_relative_to(published)


def test_failed_directory_swap_preserves_live_site(existing_site, monkeypatch):
    renderer, published = existing_site

    def refuse(staged, destination):
        assert (staged / "index.html").read_text() == "new index"
        assert (destination / "old.css").read_text() == "old asset"
        raise OSError("swap denied")

    monkeypatch.setattr(renderer, "_exchange_directories", refuse)
    with pytest.raises(OSError, match="swap denied"):
        renderer.render(published, replace=True)
    assert_old_site(published)


def test_pointer_change_does_not_replace_the_preflight_generation(tmp_path, monkeypatch):
    pipeline, _, _ = enable_fixture(tmp_path, monkeypatch)
    published = tmp_path / "published" / "text-map"
    published.mkdir(parents=True)
    old = published / "index.html"
    old.write_text("previously published map")
    destination = published.parent / "structures/example.html"
    destination.parent.mkdir()
    destination.touch()
    seen = []

    def checked_stage(output, published_dir, *, input_path, expected_bundle):
        seen.append(expected_bundle)
        if pipeline.current_bundle(output).name != expected_bundle:
            raise ValueError("current map differs from preflight generation")
        (published_dir / "index.html").write_text("replacement map")

    monkeypatch.setattr(pipeline, "stage_map", checked_stage)
    with site.prepare_text_map(tmp_path) as ready:
        monkeypatch.setattr(pipeline, "current_bundle", lambda output: output / ("b" * 64))
        with pytest.raises(ValueError, match="preflight generation"):
            ready.stage(tmp_path / "published")
    assert seen == ["a" * 64]
    assert old.read_text() == "previously published map"


def test_alternate_window_cannot_be_published_as_the_common_space(tmp_path, monkeypatch):
    _, _, manifest = enable_fixture(tmp_path, monkeypatch)
    manifest["encoder"]["max_seq_length"] = 256
    with pytest.raises(ValueError, match="pinned fleet BGE"), site.prepare_text_map(tmp_path):
        pass


def test_landing_exposes_enabled_map_and_retains_legacy_view():
    templates = Path(__file__).resolve().parents[1] / "src" / "cellstructuremech" / "templates"
    env = Environment(loader=FileSystemLoader(str(templates)))
    template = env.get_template("index.html")
    context = {"root": "", "categories": [], "total": 306, "grounded": 253}
    disabled = template.render(text_map_enabled=False, **context)
    enabled = template.render(text_map_enabled=True, **context)
    assert 'href="text-map/"' not in disabled
    assert 'href="text-map/"' in enabled
    assert "BGE" in enabled and "PaCMAP" in enabled
    assert 'href="embedding-map.html"' in enabled
    assert "MiniLM" in enabled and "PCA" in enabled
    assert 'href="sequence-map.html"' in enabled and 'href="sequence-map.html"' in disabled


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("encoder", "revision", "0" * 40),
        ("coverage", "displayed", 0),
        ("coverage", "maximum", 64),
        ("projection", "seed", 81),
        ("projection", "requested_neighbors", 7),
        ("projection", "library_versions", {"pacmap": "0.8.0"}),
    ],
)
def test_publication_requires_the_complete_profile(tmp_path, monkeypatch, section, field, value):
    _, _, manifest = enable_fixture(tmp_path, monkeypatch)
    manifest[section][field] = value
    with pytest.raises(ValueError), site.prepare_text_map(tmp_path):
        pass


def test_missing_record_link_prevents_staging(tmp_path, monkeypatch):
    _, calls, _ = enable_fixture(tmp_path, monkeypatch)
    with site.prepare_text_map(tmp_path) as ready, pytest.raises(ValueError, match="destination"):
        ready.stage(tmp_path / "published")
    assert [call[0] for call in calls] == ["validate"]


def test_size_check_counts_the_assembled_site_and_the_source_bundle_once_each(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages/old").write_bytes(b"old" * 100)
    (tmp_path / "README.md").write_bytes(b"ab")
    subprocess.run(["git", "-C", str(tmp_path), "add", "README.md", "pages"], check=True)
    bundle = tmp_path / "data/text_map/current.json"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"123")
    pages = tmp_path / "built"
    pages.mkdir()
    (pages / "index.html").write_bytes(b"12345")
    assert site.check_publication_size(tmp_path, pages, limit=10) == 10
    with pytest.raises(ValueError, match="budget"):
        site.check_publication_size(tmp_path, pages, limit=9)
    with pytest.raises(ValueError, match="file limit"):
        site.check_publication_size(tmp_path, pages, file_limit=4)


def test_checkout_validates_published_map_without_external_runtime(monkeypatch, repo_root):
    monkeypatch.delenv("CLAW_EMBEDDING_PIPELINE", raising=False)
    with site.prepare_text_map(repo_root) as ready:
        assert ready.expected_bundle == json.loads((ready.source / "current.json").read_text())["bundle"]
    validator = repo_root / "scripts/embedding_pipeline.py"
    digest = hashlib.sha256(validator.read_bytes()).hexdigest()
    assert digest == "917f424f33b3c704355a10b6a74274e56adbc1bab5ac044538938202cc7696af"
    # A Python interpreter with no site-packages can check the immutable bundle.
    subprocess.run(
        [sys.executable, "-I", "-S", str(validator), "check", "--output", str(ready.source)],
        check=True,
        capture_output=True,
    )


def test_runtime_can_reuse_vectors_and_reject_stale_inputs(tmp_path, repo_root):
    """Exercise the optional shared runtime with an offline three-dimensional encoder."""
    import math

    from tests.test_text_map_inputs import write_record

    pipeline = site.load_pipeline(repo_root)
    profile = {
        **pipeline.encoder_profile(library_versions={"test-encoder": "1.0"}),
        "model": "tests/three-dimensional-encoder",
        "dimension": 3,
    }

    def encode(texts):
        vectors = []
        for text in texts:
            raw = [v + 1 for v in hashlib.sha256(text.encode()).digest()[:3]]
            vectors.append([v / math.hypot(*raw) for v in raw])
        return vectors

    for n in range(4):
        write_record(tmp_path, f"{n}.yaml", identifier=f"TEST:{n}", label=f"Test {n}")
    inputs, cache, output = tmp_path / "input.jsonl", tmp_path / "cache.sqlite", tmp_path / "bundle"
    site.export_inputs(tmp_path, inputs)
    assert pipeline.populate_cache(inputs, cache, profile, encode)["encoded"] == 4
    pipeline.build_map(
        inputs,
        cache,
        output,
        profile,
        projector=lambda m, **kwargs: m[:, :2],
        projection_versions={"test-projector": "1.0"},
    )
    bundle = pipeline.current_bundle(output)
    write_record(
        tmp_path, "1.yaml", identifier="TEST:1", label="Test 1", curation_history=[{"changes": "note"}]
    )
    site.export_inputs(tmp_path, inputs)
    result = pipeline.populate_cache(
        inputs, cache, profile, lambda texts: pytest.fail("re-encoded unchanged text")
    )
    assert (result["encoded"], result["reused"]) == (0, 4)
    pipeline.validate_bundle(bundle, input_path=inputs, cache_path=cache)
    write_record(tmp_path, "1.yaml", identifier="TEST:1", label="Changed")
    site.export_inputs(tmp_path, inputs)
    with pytest.raises(ValueError, match="stale"):
        pipeline.validate_bundle(bundle, input_path=inputs)
    result = pipeline.populate_cache(inputs, cache, profile, encode)
    assert (result["encoded"], result["reused"]) == (1, 3)


def test_newer_runtime_cannot_silently_switch_the_reviewed_model(tmp_path, monkeypatch):
    pipeline, _, manifest = enable_fixture(tmp_path, monkeypatch)
    pipeline.MODEL_REVISION = "a" * 40
    manifest["encoder"]["revision"] = pipeline.MODEL_REVISION
    with pytest.raises(ValueError, match="pinned"), site.prepare_text_map(tmp_path):
        pass


def test_published_maps_share_navigation_and_stage_the_current_generation(repo_root):
    from urllib.parse import unquote

    import yaml

    pages = repo_root / "pages"
    source = repo_root / "data" / "text_map"
    assert yaml.safe_load((repo_root / "conf/text_map.yaml").read_text()) == {"enabled": True}
    pointer = json.loads((source / "current.json").read_text())
    generation = source / pointer["bundle"]
    for filename in ("manifest.json", "points.json", "index.html"):
        assert (pages / "text-map" / filename).read_bytes() == (generation / filename).read_bytes()
    points = json.loads((generation / "points.json").read_text())
    manifest = json.loads((generation / "manifest.json").read_text())
    assert manifest["coverage"]["displayed"] == len(points) > 0
    assert manifest["coverage"]["omitted"] == 0
    assert {point["source_path"] for point in points} == {
        path.relative_to(repo_root).as_posix() for path in (repo_root / "data/structures").rglob("*.yaml")
    }
    home = (pages / "index.html").read_text()
    for route in ("embedding-map.html", "text-map/", "sequence-map.html"):
        assert home.count(f'href="{route}"') >= 2
        assert (pages / route).exists()
    for point in points:
        destination = pages / unquote(point["page"])
        link = Path(os.path.relpath(pages / "text-map", destination.parent)).as_posix()
        assert f'href="{link}/"' in destination.read_text()
