#!/usr/bin/env python3
"""Explicit offline BGE refresh. Normal rendering never imports the model libraries."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

from cellstructuremech.text_map_inputs import REPO_ROOT, export_inputs
from cellstructuremech.text_map_site import REVISION, load_pipeline, require_bge

SNAPSHOT = {
    "model.safetensors": "45e1954914e29bd74080e6c1510165274ff5279421c89f76c418878732f64ae7",
    "config.json": "446712fac367857b4b1302762fe1cd7bfa8b3c4b77b4dc5d77c4025407660896",
    "config_sentence_transformers.json": "940d5f50db195fa6e5e6a4f122c095f77880de259d74b14a65779ed48bdd7c56",
    "modules.json": "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf",
    "sentence_bert_config.json": "84e39fda68ccbff05bfa723ae9c0e70e23e2ec373b76e0f8c6e71af72a693cbf",
    "1_Pooling/config.json": "e54c164a07274f2eb45bb724f54a79d1efcc90c41573887cd9a29aeee0597352",
    "special_tokens_map.json": "b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "tokenizer_config.json": "9261e7d79b44c8195c1cada2b453e55b00aeb81e907a6664974b4d7776172ab3",
    "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
}


def verify_snapshot(snapshot: Path) -> None:
    if snapshot.name != REVISION or snapshot.parent.name != "snapshots":
        raise ValueError("expected the BGE-large snapshot directory at the pinned revision")
    for name, expected in SNAPSHOT.items():
        source = snapshot / name
        if not source.is_file():
            raise ValueError(f"missing local model file {name}")
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024**2), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError(f"local model file differs from the reviewed snapshot: {name}")


def generate(pipeline, profile, encode, work: Path, *, canary: bool) -> None:
    inputs, cache = work / "inputs.jsonl", work / "vectors.sqlite"
    output = work / "bundle" if canary else REPO_ROOT / "data/text_map"
    receipt = export_inputs(REPO_ROOT, inputs, limit=64 if canary else None)
    if canary and receipt["records"] != 64:
        raise ValueError("canary requires 64 records")
    if not canary and receipt["scope"] != "full":
        raise ValueError("a subset cannot supply a published map")
    for run in range(2 if canary else 1):
        result = pipeline.populate_cache(inputs, cache, profile, encode)
        print(f"{work.name}: {result['encoded']} encoded, {result['reused']} reused", flush=True)
        if run and (result["encoded"] != 0 or result["reused"] != 64):
            raise ValueError("second pass must reuse all 64 vectors")
    pipeline.build_map(
        inputs,
        cache,
        output,
        profile,
        seed=42,
        neighbors=15,
        maximum=64 if canary else 50000,
        title="CellStructureMech · BGE-large / PaCMAP",
    )
    bundle = pipeline.current_bundle(output)
    pipeline.validate_bundle(bundle, input_path=inputs, cache_path=cache)
    print(f"Verified generation {bundle.name}")


def refresh(snapshot: Path, work: Path, device: str, *, full: bool) -> None:
    work = work.resolve()
    if work.is_relative_to(REPO_ROOT) and not work.is_relative_to(REPO_ROOT / ".temp"):
        raise ValueError("use a private workspace outside the repository or under .temp/")
    snapshot = snapshot.resolve()
    verify_snapshot(snapshot)
    pipeline = load_pipeline(REPO_ROOT)
    require_bge(pipeline)
    if snapshot.parents[1].name != "models--BAAI--bge-large-en-v1.5":
        raise ValueError("expected a local BGE-large Hugging Face cache snapshot")
    hub = str(snapshot.parents[2])
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_CACHE=hub,
        SENTENCE_TRANSFORMERS_HOME=hub,
        HF_HUB_DISABLE_TELEMETRY="1",
    )
    profile, encode = pipeline.local_encoder(device)
    generate(pipeline, profile, encode, work / "canary", canary=True)
    if full:
        generate(pipeline, profile, encode, work / "full", canary=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--device", choices=("mps", "cpu", "cuda"), default="cpu")
    parser.add_argument(
        "--full", action="store_true", help="build the full generation after the canary passes"
    )
    args = parser.parse_args()
    try:
        refresh(args.snapshot, args.work, args.device, full=args.full)
    except (ValueError, OSError, ImportError) as exc:
        print(f"BGE refresh refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
