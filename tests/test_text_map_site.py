"""Publication requires an explicit switch, a validated projection and adequate current coverage."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

from cellstructuremech import text_map_site as site
from scripts import embedding_pipeline, render_pages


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
        render_html=embedding_pipeline.render_html,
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
    (generation / "manifest.json").write_text(json.dumps({"inputs": {"input_sha256": "fixture"}}))
    points = [{"page": "structures/example.html", "label": "A&B < C"}]
    (generation / "points.json").write_bytes(embedding_pipeline.canonical(points))
    html = pipeline.render_html("CellStructureMech · BGE-large / PaCMAP", points, 1)
    (generation / "index.html").write_bytes(html.encode("utf-8"))
    monkeypatch.setattr(site, "load_pipeline", lambda _root, **kwargs: pipeline)

    def export(actual_root, output, **kwargs):
        assert actual_root == root
        assert not kwargs, "publication cannot request a canary or limited input set"
        output.write_text(json.dumps({"page": "structures/example.html"}))
        return {"scope": "full", "records": 1, "jsonl_sha256": "fixture"}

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


@pytest.fixture(scope="module")
def full_inputs(repo_root, tmp_path_factory):
    # Export once. Every damaged generation is checked against the same fresh records.
    inputs = tmp_path_factory.mktemp("map") / "inputs.jsonl"
    receipt = site.export_inputs(repo_root, inputs)

    def export(_root, destination):
        destination.write_bytes(inputs.read_bytes())
        return receipt

    return export


@pytest.mark.parametrize("damage", [
    "template", "noscript", "nomodule", "late_block", "repeated_attribute", "wrong_link",
    "hidden_first_block", "missing", "duplicate", "missing_reader", "wrong_title", "crlf", "wrong_points",
    "malformed", "unclosed", "wrong_type", "repeated_type",
])
def test_rehashed_viewer_is_rejected_before_publication(
    tmp_path, repo_root, monkeypatch, full_inputs, damage,
):
    """Even a self-consistent manifest cannot authorize a different viewer or different records."""
    pipeline = site.load_pipeline(repo_root)
    original = pipeline.current_bundle(repo_root / "data/text_map")
    points = json.loads((original / "points.json").read_bytes())
    html = (original / "index.html").read_text(encoding="utf-8")
    start = html.index('<script id="points"')
    end = html.index("</script>", start) + len("</script>")
    block = html[start:end]
    wrong = block.replace(points[0]["page"], points[1]["page"], 1)
    if damage in ("template", "noscript"):
        changed = html.replace(block, f"<{damage}>{block}</{damage}>")
    elif damage == "nomodule":
        changed = html.replace("<script>", "<script nomodule>")
    elif damage == "late_block":
        changed = html.replace(block, "").replace("</html>", block + "</html>")
    elif damage == "repeated_attribute":
        changed = html.replace('id="points"', 'id="points" lang="en" LANG="de"')
    elif damage == "wrong_link":
        changed = html.replace(block, wrong)
    elif damage == "hidden_first_block":
        changed = html.replace(block, wrong.replace('id="points"', 'id="points" ID="ignored"') + block)
    elif damage == "missing":
        changed = html.replace(block, "")
    elif damage == "duplicate":
        changed = html.replace(block, block * 2)
    elif damage == "malformed":
        changed = html.replace(block, block.replace("[", "broken", 1))
    elif damage == "unclosed":
        changed = html.replace("</script>", "", 1)
    elif damage == "wrong_type":
        changed = html.replace("application/json", "text/plain", 1)
    elif damage == "repeated_type":
        changed = html.replace('id="points"', 'type="text/plain" id="points"')
    elif damage == "missing_reader":
        changed = html[:end] + "</html>"
    elif damage == "wrong_title":
        changed = pipeline.render_html("Different title", points, len(points))
    elif damage == "crlf":
        changed = html.replace("\n", "\r\n")
    else:
        assert damage == "wrong_points"
        points[0]["label"] += " changed"
        changed = pipeline.render_html("CellStructureMech · BGE-large / PaCMAP", points, len(points))
    assert changed != html
    files = {"points.json": pipeline.canonical(points) + b"\n", "index.html": changed.encode("utf-8")}
    manifest = json.loads((original / "manifest.json").read_bytes())
    manifest["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    source = tmp_path / "data/text_map"
    bundle = source / pipeline.manifest_identity(manifest)
    pipeline.atomic_json(bundle / "manifest.json", manifest)
    for name, data in files.items():
        (bundle / name).write_bytes(data)
    pipeline.atomic_json(
        source / "current.json",
        {"bundle": bundle.name, "manifest_sha256": pipeline.digest_file(bundle / "manifest.json")},
    )
    assert pipeline.current_bundle(source) == bundle
    assert pipeline.validate_bundle(bundle) == manifest
    configure(tmp_path, "true")
    monkeypatch.setattr(site, "export_inputs", full_inputs)
    monkeypatch.setattr(site, "load_pipeline", lambda root, **kwargs: pipeline)
    reason = "map records differ" if damage == "wrong_points" else "viewer"
    with pytest.raises(ValueError, match=reason), site.prepare_text_map(tmp_path):
        pass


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
    assert 'href="../../text-map/"' not in template.render(text_map_enabled=False, **context)
    assert 'href="../../text-map/"' in template.render(text_map_enabled=True, **context)


def test_invalid_map_preflight_preserves_existing_published_pages(tmp_path, monkeypatch):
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
    configure(tmp_path)
    monkeypatch.setattr(render_pages, "REPO_ROOT", tmp_path)
    published = tmp_path / "pages"
    published.mkdir()
    (published / "index.html").write_text("old index")
    (published / "old.css").write_text("old asset")

    def build(staged, *, text_map_enabled, root_dir=None):
        assert not text_map_enabled
        (staged / "index.html").write_text("new index")
        (staged / "new.css").write_text("new asset")
        if root_dir is not None:
            (root_dir / "404.html").write_text("new 404")

    def check_size(root, staged, *, root_file):
        if root_file is not None:
            assert root_file.read_text() == "new 404"
        else:
            assert (published / "index.html").read_text() == "old index"
            assert (published / "old.css").read_text() == "old asset"
        assert root == tmp_path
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


@contextmanager
def closed_output_pipe():
    reader, writer = os.pipe()
    os.close(reader)
    with (
        io.TextIOWrapper(os.fdopen(writer, "wb", buffering=0), write_through=True) as pipe,
        redirect_stdout(pipe),
    ):
        yield


def test_closed_output_pipe_after_swap_is_a_warning(existing_site, monkeypatch, capsys):
    renderer, published = existing_site
    monkeypatch.setattr(sys, "argv", ["render_pages.py", "--out", str(published)])
    with closed_output_pipe():
        assert renderer.main() == 0

    assert_new_site(published)
    assert {p.name for p in published.parent.iterdir()} == {"conf", "pages"}
    warning = capsys.readouterr().err
    assert "warning" in warning.lower() and str(published) in warning


@pytest.mark.parametrize("current", [True, False])
def test_check_with_closed_stdout_never_claims_installation(existing_site, monkeypatch, capsys, current):
    renderer, published = existing_site
    target = published.parent / "comparison"
    target.mkdir()
    if current:
        renderer._render(target, text_map_enabled=False)
    monkeypatch.setattr(sys, "argv", ["render_pages.py", "--check", "--out", str(target)])
    with closed_output_pipe():
        assert renderer.main() == (0 if current else 1)
    err = capsys.readouterr().err
    assert "installed" not in err
    assert ("pages/ is stale" in err) == (not current)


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

    def interrupted(staged, *, text_map_enabled, root_dir=None):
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


@pytest.mark.parametrize("has_old_page", [True, False])
def test_root_404_rolls_back_on_failed_pages_swap(existing_site, monkeypatch, has_old_page):
    renderer, published = existing_site
    page = published.parent / "404.html"
    if has_old_page:
        page.write_text("old 404")

    def refuse(staged, destination):
        assert page.read_text() == "new 404"
        raise OSError("swap denied")

    monkeypatch.setattr(renderer, "_exchange_directories", refuse)
    with pytest.raises(OSError, match="swap denied"):
        renderer.render(published, root_dir=published.parent, replace=True)
    assert (published / "index.html").read_text() == "old index"
    assert page.exists() == has_old_page
    if has_old_page:
        assert page.read_text() == "old 404"


def test_default_render_and_check_include_root_404(existing_site, monkeypatch, capsys):
    renderer, published = existing_site
    page = published.parent / "404.html"
    monkeypatch.setattr(renderer, "PAGES_DIR", published)
    monkeypatch.setattr(sys, "argv", ["render_pages.py"])
    assert renderer.main() == 0
    assert_new_site(published)
    assert page.read_text() == "new 404"
    monkeypatch.setattr(sys, "argv", ["render_pages.py", "--check"])
    assert renderer.main() == 0
    page.write_text("stale")
    assert renderer.main() == 1
    assert "../404.html" in capsys.readouterr().err
    assert page.read_text() == "stale"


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
    template = render_pages.template_environment({}).get_template("index.html")
    context = {
        "root": "", "categories": [], "total": 306, "grounded": 253, "seq_method": "pacmap",
        "curation": {"llm_assisted_records": 0, "statuses": []},
    }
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


def test_size_check_replaces_tracked_404_with_staged_bytes(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "404.html").write_bytes(b"original")
    subprocess.run(["git", "-C", str(tmp_path), "add", "404.html"], check=True)
    pages = tmp_path / "site"
    pages.mkdir()
    (pages / "index.html").write_bytes(b"hello")
    staged = tmp_path / "build/404.html"
    staged.parent.mkdir()
    staged.write_bytes(b"new")
    assert site.check_publication_size(tmp_path, pages, root_file=staged, limit=8) == 8
    with pytest.raises(ValueError, match="budget"):
        site.check_publication_size(tmp_path, pages, root_file=staged, limit=7)


def test_publication_uses_the_pinned_pipeline_even_with_a_refresh_override(monkeypatch, repo_root, tmp_path):
    other = tmp_path / "other.py"
    other.write_text("raise AssertionError('publication loaded the refresh override')")
    monkeypatch.setenv("CLAW_EMBEDDING_PIPELINE", str(other))
    with site.prepare_text_map(repo_root) as ready:
        assert ready is not None


def test_checkout_validates_published_map_without_external_runtime(monkeypatch, repo_root):
    monkeypatch.delenv("CLAW_EMBEDDING_PIPELINE", raising=False)
    with site.prepare_text_map(repo_root) as ready:
        assert ready.expected_bundle == json.loads((ready.source / "current.json").read_text())["bundle"]
    validator = repo_root / "scripts/embedding_pipeline.py"
    # Remove only the three local viewer changes documented in docs/TEXT_MAP.md.
    source = validator.read_bytes()
    local_changes = (
        b"#matches a, #detail a{{overflow-wrap:anywhere}}\n",
        b"const selectionPrompt=detail.textContent;\n"
        b"search.addEventListener('input',()=>{{detail.textContent=selectionPrompt;}});\n",
        b"window.addEventListener('pageshow',()=>requestAnimationFrame(()=>{{\n"
        b"  draw();\n"
        b"  if(search.value&&document.activeElement===document.body)search.focus({{preventScroll:true}});\n"
        b"}}));\n",
    )
    for change in local_changes:
        assert source.count(change) == 1
        source = source.replace(change, b"", 1)
    digest = hashlib.sha256(source).hexdigest()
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
    from cellstructuremech.text_map_inputs import iter_inputs

    live = {row["identifier"]: row for row in iter_inputs(repo_root)}
    stored = json.loads((generation / "points.json").read_bytes())
    saved = {row["identifier"]: row for row in stored}
    published = pages / "text-map"
    points = json.loads((published / "points.json").read_bytes())
    assert {row["identifier"] for row in points} == live.keys() & saved.keys()
    assert len(points) == len(live.keys() & saved.keys())
    assert 100 * len(points) >= 95 * len(live)
    manifest = json.loads((published / "manifest.json").read_bytes())
    original = json.loads((generation / "manifest.json").read_bytes())
    assert manifest.get("projection_manifest", manifest) == original
    assert manifest["coverage"]["displayed"] == len(points) > 0
    assert manifest["coverage"]["omitted"] == len(live) - len(points)
    assert (published / "index.html").read_bytes() == embedding_pipeline.render_html(
        site.MAP_TITLE, points, len(live)
    ).encode()
    for filename in ("points.json", "index.html"):
        assert embedding_pipeline.digest_file(published / filename) == manifest["files"][filename]
    for row in points:
        key = row["identifier"]
        for field in ("label", "category", "page", "source_path"):
            assert row[field] == live[key][field]
        for field in ("x", "y", "text_sha256"):
            assert row[field] == saved[key][field]
    if points == stored and len(points) == len(live):
        for filename in ("manifest.json", "points.json", "index.html"):
            assert (published / filename).read_bytes() == (generation / filename).read_bytes()
    home = (pages / "index.html").read_text()
    for route in ("embedding-map.html", "text-map/", "sequence-map.html"):
        assert home.count(f'href="{route}"') >= 2
        assert (pages / route).exists()
    for point in points:
        destination = pages / unquote(point["page"])
        link = Path(os.path.relpath(pages / "text-map", destination.parent)).as_posix()
        assert f'href="{link}/"' in destination.read_text()
