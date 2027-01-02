"""Prepare a configured common text map before a site build can change files.

CLAW verifies the saved projection. The site joins its coordinates to current
structures by identifier and reports how far the catalogue has moved on.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

import yaml

from cellstructuremech.text_map_inputs import export_inputs

REVISION = "d4aa6901d3a41ba39fb536a557fa166f842b0e09"
BGE = ("BAAI/bge-large-en-v1.5", REVISION, 1024, 512)
MAP_TITLE = "CellStructureMech · BGE-large / PaCMAP"


def require_bge(pipeline: ModuleType) -> None:
    if (pipeline.MODEL, pipeline.MODEL_REVISION, pipeline.MODEL_DIMENSION, pipeline.MAX_SEQ_LENGTH) != BGE:
        raise ValueError("expected the pinned BGE-large encoder profile")


@dataclass
class PreparedTextMap:
    pipeline: ModuleType
    source: Path
    inputs: Path
    expected_bundle: str
    total: int
    display: list[dict] | None

    def stage(self, site: Path) -> None:
        with self.inputs.open(encoding="utf-8") as records:
            for line in records:
                page = unquote(json.loads(line)["page"])
                if not (site / page).is_file():
                    raise ValueError(f"missing text map destination: {page}")
        target = site / "text-map"
        if self.display is None:
            self.pipeline.stage_map(
                self.source, target, input_path=self.inputs, expected_bundle=self.expected_bundle
            )
            return

        # This is a view of an earlier projection. Keep its vector receipt and
        # input hashes separate from the checksums of the files readers see.
        bundle = self.pipeline.current_bundle(self.source)
        if bundle.name != self.expected_bundle:
            raise ValueError("text map generation changed after preflight")
        original = self.pipeline.validate_bundle(bundle)
        target.mkdir()
        self.pipeline.atomic_json(target / "points.json", self.display)
        html = self.pipeline.render_html(MAP_TITLE, self.display, self.total)
        (target / "index.html").write_bytes(html.encode("utf-8"))
        files = {name: self.pipeline.digest_file(target / name) for name in ("points.json", "index.html")}
        if files == original["files"]:
            manifest = original
        else:
            manifest = {
                "projection_manifest": original,
                "generated_at_utc": original["generated_at_utc"],
                "coverage": {"total": self.total, "displayed": len(self.display),
                             "omitted": self.total - len(self.display)},
                "files": files,
            }
        self.pipeline.atomic_json(target / "manifest.json", manifest)


def current_points(points: list[dict], inputs: Path, pipeline: ModuleType) -> list[dict]:
    """Keep the saved geometry and text hashes, with current display fields and links."""
    live = {row["identifier"]: row for row in pipeline.records(inputs)}
    shown = []
    changed = 0
    for point in points:
        row = live.get(point["identifier"])
        if row is None:
            continue
        if row["text_sha256"] != point["text_sha256"]:
            changed += 1
        elif row["label"] != point["label"]:
            # The name is part of the hashed description.
            raise ValueError("map records differ from their declared text")
        shown.append({**point, **{k: row[k] for k in ("label", "category", "source_path", "page")}})
    summary = (f"{len(shown)}/{len(live)} plotted, {changed} changed, "
               f"{len(live) - len(shown)} added, {len(points) - len(shown)} removed")
    if 100 * len(shown) < 95 * len(live):
        raise ValueError(f"BGE map coverage below 95%: {summary}. Refresh the map.")
    print(f"BGE map: {summary}")
    return shown


def load_pipeline(root: Path, *, pinned: bool = False) -> ModuleType:
    path = root / "scripts" / "embedding_pipeline.py"
    if not pinned:
        path = Path(os.environ.get("CLAW_EMBEDDING_PIPELINE", path))
    if not path.is_file() or path.is_symlink():
        raise ValueError("enabled text map requires the CLAW-governed scripts/embedding_pipeline.py")
    spec = importlib.util.spec_from_file_location("cellstructuremech_embedding_pipeline", path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load the CLAW embedding pipeline")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not callable(getattr(module, "stage_map", None)):
        raise ValueError("CLAW embedding pipeline does not provide validated map staging")
    return module


@contextmanager
def prepare_text_map(root: Path) -> Iterator[PreparedTextMap | None]:
    config = root / "conf" / "text_map.yaml"
    if config.is_symlink():
        raise ValueError("text map configuration must not be a symlink")
    if not config.is_file():
        raise ValueError("text map enablement requires conf/text_map.yaml")
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    if (
        not isinstance(settings, dict)
        or set(settings) != {"enabled"}
        or type(settings["enabled"]) is not bool
    ):
        raise ValueError("text map configuration must contain only an explicit enabled boolean")
    if not settings["enabled"]:
        yield None
        return
    source = root / "data" / "text_map"
    if source.is_symlink() or not (source / "current.json").is_file():
        raise ValueError("enabled text map requires data/text_map/current.json")
    pipeline = load_pipeline(root, pinned=True)
    require_bge(pipeline)
    with tempfile.TemporaryDirectory(prefix="cellstructuremech-text-map-") as directory:
        inputs = Path(directory) / "inputs.jsonl"
        receipt = export_inputs(root, inputs)
        if receipt["scope"] != "full":
            raise ValueError("site publication requires fresh full-corpus inputs")
        bundle = pipeline.current_bundle(source)
        saved = json.loads((bundle / "manifest.json").read_bytes())
        current = saved["inputs"]["input_sha256"] == receipt["jsonl_sha256"]
        manifest = pipeline.validate_bundle(bundle, input_path=inputs if current else None)
        if manifest["projection"]["implementation"] != "pacmap.PaCMAP":
            raise ValueError("site publication requires the actual PaCMAP implementation")
        profile = manifest["encoder"]
        if (
            profile["model"] != pipeline.MODEL
            or profile["revision"] != pipeline.MODEL_REVISION
            or profile["dimension"] != pipeline.MODEL_DIMENSION
            or profile["max_seq_length"] != pipeline.MAX_SEQ_LENGTH
        ):
            raise ValueError("common semantic map requires the pinned fleet BGE encoder profile")
        projection = manifest["projection"]
        if (
            projection["seed"] != 42
            or projection["requested_neighbors"] != 15
            or projection["library_versions"].get("pacmap") != "0.9.1"
        ):
            raise ValueError("expected PaCMAP 0.9.1 with seed 42 and 15 neighbors")
        coverage = manifest["coverage"]
        points = json.loads((bundle / "points.json").read_bytes())
        if coverage["displayed"] != len(points) or coverage["omitted"] or coverage["maximum"] != 50000:
            raise ValueError("expected a full generation covering every structure")
        expected = pipeline.render_html(MAP_TITLE, points, len(points)).encode("utf-8")
        if (bundle / "index.html").read_bytes() != expected:
            raise ValueError("text map viewer differs from the pinned rendering of points.json")
        total = receipt["records"]
        if current:
            print(f"BGE map: {total}/{total} plotted, 0 changed, 0 added, 0 removed")
            display = None
        else:
            display = current_points(points, inputs, pipeline)
        yield PreparedTextMap(pipeline, source, inputs, bundle.name, total, display)


def check_publication_size(
    root: Path, pages: Path, *, root_file: Path | None = None,
    limit: int = 1_000_000_000, file_limit: int = 100 * 1024**2,
) -> int:
    """Budget the branch root, replacing the old site and counting newly built generations."""
    tracked = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z", "--", ".", ":!pages", ":!data/text_map"]
    )
    paths = [root / os.fsdecode(name) for name in tracked.split(b"\0") if name]
    if root_file is not None:
        paths = [path for path in paths if path != root / root_file.name]
        paths.append(root_file)
    paths.extend((root / "data/text_map").rglob("*"))
    paths.extend(pages.rglob("*"))
    total = 0
    for path in paths:
        if path.is_symlink() or path.is_file():
            size = path.lstat().st_size
            if size > file_limit:
                raise ValueError(f"publication file limit exceeded by {path.name}")
            total += size
    if total > limit:
        raise ValueError(f"publication budget exceeded: {total} bytes (limit {limit})")
    return total
