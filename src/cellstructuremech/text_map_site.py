"""Prepare a configured common text map before a site build can change files.

CLAW checks the generation and stages its files. This adapter checks the
site's inputs, publication policy and the data that the browser reads.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

import yaml

from cellstructuremech.text_map_inputs import export_inputs

REVISION = "d4aa6901d3a41ba39fb536a557fa166f842b0e09"
BGE = ("BAAI/bge-large-en-v1.5", REVISION, 1024, 512)


def require_bge(pipeline: ModuleType) -> None:
    if (pipeline.MODEL, pipeline.MODEL_REVISION, pipeline.MODEL_DIMENSION, pipeline.MAX_SEQ_LENGTH) != BGE:
        raise ValueError("expected the pinned BGE-large encoder profile")


# Match the inline lookup emitted by the pinned viewer, allowing either quote style.
_POINTS_READ = re.compile(
    r"""\bdocument\s*\.\s*getElementById\s*\(\s*(['"])points\1\s*\)\s*\.\s*textContent\b"""
)


class _ViewerPoints(HTMLParser):
    """Check the JSON block and its reader in document order."""

    def __init__(self) -> None:
        super().__init__()
        self.payload: list[str] | None = None
        self.reading = False
        self.inline_script = False
        self.saw_reader = False

    def handle_starttag(self, tag, attrs):
        # HTMLParser lowercases names but preserves duplicates. A browser keeps
        # the first occurrence, whereas dict(attrs) would keep the last.
        attributes = dict(attrs)
        if len(attributes) != len(attrs):
            raise ValueError("repeated attribute in the text map viewer")
        self.inline_script = (
            tag == "script"
            and "src" not in attributes
            and (attributes.get("type") or "").lower() in ("", "text/javascript", "application/javascript")
        )
        if attributes.get("id") != "points":
            return
        if self.payload is not None or tag != "script" or attributes.get("type") != "application/json":
            raise ValueError("expected one JSON script with id=points in the text map viewer")
        self.payload = []
        self.reading = True

    def handle_data(self, data):
        if self.reading:
            self.payload.append(data)
        elif self.inline_script and _POINTS_READ.search(data):
            if self.payload is None:
                raise ValueError("text map viewer reads points before the JSON block")
            self.saw_reader = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False
            self.inline_script = False


def _check_viewer(bundle: Path) -> None:
    # The manifest checksums cover each file separately. Compare their ordered data too.
    viewer = _ViewerPoints()
    viewer.feed((bundle / "index.html").read_text(encoding="utf-8"))
    viewer.close()
    if not viewer.payload or viewer.reading:
        raise ValueError("missing or incomplete points in the text map viewer")
    if not viewer.saw_reader:
        raise ValueError("missing points reader in the text map viewer")
    try:
        inline = json.loads("".join(viewer.payload))
        points = json.loads((bundle / "points.json").read_text(encoding="utf-8"))
        # Compare JSON types strictly (Python's equality treats true as 1).
        matches = json.dumps(inline, sort_keys=True, allow_nan=False) == json.dumps(
            points, sort_keys=True, allow_nan=False
        )
    except ValueError as exc:
        raise ValueError("invalid text map viewer data") from exc
    if not matches:
        raise ValueError("text map viewer data differs from points.json")


@dataclass
class PreparedTextMap:
    pipeline: ModuleType
    source: Path
    inputs: Path
    expected_bundle: str

    def stage(self, site: Path) -> None:
        with self.inputs.open(encoding="utf-8") as records:
            for line in records:
                page = unquote(json.loads(line)["page"])
                if not (site / page).is_file():
                    raise ValueError(f"missing text map destination: {page}")
        self.pipeline.stage_map(
            self.source,
            site / "text-map",
            input_path=self.inputs,
            expected_bundle=self.expected_bundle,
        )


def load_pipeline(root: Path) -> ModuleType:
    # The optional governed runtime can be supplied from a separate local checkout.
    path = Path(os.environ.get("CLAW_EMBEDDING_PIPELINE", root / "scripts" / "embedding_pipeline.py"))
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
    pipeline = load_pipeline(root)
    require_bge(pipeline)
    with tempfile.TemporaryDirectory(prefix="cellstructuremech-text-map-") as directory:
        inputs = Path(directory) / "inputs.jsonl"
        receipt = export_inputs(root, inputs)
        if receipt["scope"] != "full":
            raise ValueError("site publication requires fresh full-corpus inputs")
        bundle = pipeline.current_bundle(source)
        manifest = pipeline.validate_bundle(bundle, input_path=inputs)
        _check_viewer(bundle)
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
        if coverage["displayed"] != receipt["records"] or coverage["omitted"] or coverage["maximum"] != 50000:
            raise ValueError("expected a full generation covering every structure")
        yield PreparedTextMap(pipeline, source, inputs, bundle.name)


def check_publication_size(
    root: Path, pages: Path, *, limit: int = 1_000_000_000, file_limit: int = 100 * 1024**2
) -> int:
    """Budget the branch root, replacing the old site and counting newly built generations."""
    tracked = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z", "--", ".", ":!pages", ":!data/text_map"]
    )
    paths = [root / os.fsdecode(name) for name in tracked.split(b"\0") if name]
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
