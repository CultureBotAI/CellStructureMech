"""The explicit BGE refresh must stay local, reuse the canary and keep it private."""

import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import build_bge_map as build


def test_invalid_snapshot_stops_before_inference(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshots" / build.REVISION
    snapshot.mkdir(parents=True)
    monkeypatch.setattr(build, "SNAPSHOT", {"weights": hashlib.sha256(b"known").hexdigest()})
    with pytest.raises(ValueError, match="weights"):
        build.verify_snapshot(snapshot)
    (snapshot / "weights").write_bytes(b"other")
    with pytest.raises(ValueError, match="weights"):
        build.verify_snapshot(snapshot)
    (snapshot / "weights").write_bytes(b"known")
    build.verify_snapshot(snapshot)
    with pytest.raises(ValueError, match="revision"):
        build.verify_snapshot(tmp_path)


@pytest.mark.parametrize("unexpected", [True, False])
def test_canary_requires_a_complete_cache_hit(tmp_path, monkeypatch, unexpected):
    pipeline = Mock()
    pipeline.populate_cache.side_effect = [
        {"encoded": 64, "reused": 0},
        {"encoded": int(unexpected), "reused": 64 - int(unexpected)},
    ]
    export = Mock(return_value={"scope": "subset", "records": 64})
    monkeypatch.setattr(build, "export_inputs", export)
    if unexpected:
        with pytest.raises(ValueError, match="reuse"):
            build.generate(pipeline, {}, Mock(), tmp_path, canary=True)
        pipeline.build_map.assert_not_called()
        return
    build.generate(pipeline, {}, Mock(), tmp_path, canary=True)
    export.assert_called_once_with(build.REPO_ROOT, tmp_path / "inputs.jsonl", limit=64)
    assert pipeline.populate_cache.call_args_list[0] == pipeline.populate_cache.call_args_list[1]
    assert pipeline.build_map.call_args.args[2] == tmp_path / "bundle"
    assert pipeline.build_map.call_args.kwargs["maximum"] == 64
    assert pipeline.validate_bundle.call_args.kwargs["cache_path"] == tmp_path / "vectors.sqlite"


def test_model_runtime_is_offline_and_pin_is_checked_before_open(monkeypatch, tmp_path):
    pipeline = Mock(MODEL_REVISION="0" * 40)
    monkeypatch.setattr(build, "load_pipeline", lambda root: pipeline)
    monkeypatch.setattr(build, "verify_snapshot", lambda snapshot: None)
    with pytest.raises(ValueError, match="pinned"):
        build.refresh(tmp_path, tmp_path / "work", "cpu", full=False)
    pipeline.local_encoder.assert_not_called()


def test_caches_must_stay_outside_the_published_tree(monkeypatch, tmp_path):
    monkeypatch.setattr(build, "REPO_ROOT", tmp_path)
    for folder in ("data", "pages", "conf"):
        with pytest.raises(ValueError, match="private"):
            build.refresh(Path("unused"), tmp_path / folder / "vectors", "cpu", full=False)


def test_incomplete_full_export_never_reaches_the_encoder(tmp_path, monkeypatch):
    pipeline = Mock()
    monkeypatch.setattr(build, "export_inputs", Mock(return_value={"scope": "subset", "records": 64}))
    with pytest.raises(ValueError, match="subset"):
        build.generate(pipeline, {}, Mock(), tmp_path, canary=False)
    pipeline.populate_cache.assert_not_called()
    pipeline.build_map.assert_not_called()


def test_offline_refresh_runs_canary_before_full(tmp_path, monkeypatch):
    snapshot = tmp_path / "models--BAAI--bge-large-en-v1.5" / "snapshots" / build.REVISION
    monkeypatch.setattr(build, "verify_snapshot", lambda path: None)
    pipeline = Mock(
        MODEL="BAAI/bge-large-en-v1.5",
        MODEL_REVISION=build.REVISION,
        MODEL_DIMENSION=1024,
        MAX_SEQ_LENGTH=512,
    )
    monkeypatch.setattr(build, "load_pipeline", lambda root: pipeline)
    import os

    def encoder(device):
        assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
        assert os.environ["HF_HUB_CACHE"] == str(tmp_path)
        return {}, Mock()

    for key in (
        "HF_HUB_OFFLINE",
        "TRANSFORMERS_OFFLINE",
        "HF_HUB_CACHE",
        "SENTENCE_TRANSFORMERS_HOME",
        "HF_HUB_DISABLE_TELEMETRY",
    ):
        monkeypatch.setenv(key, "original")
    pipeline.local_encoder.side_effect = encoder
    generate = Mock()
    monkeypatch.setattr(build, "generate", generate)
    build.refresh(snapshot, tmp_path / "work", "cpu", full=True)
    assert [c.kwargs["canary"] for c in generate.call_args_list] == [True, False]
    assert [c.args[-1].name for c in generate.call_args_list] == ["canary", "full"]
