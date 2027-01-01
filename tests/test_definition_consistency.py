"""Check the definitions against the corresponding record details."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / "data/structures"


def test_nitrate_reductase_direction_and_source_conflict():
    doc = yaml.safe_load((ROOT / "energy_complex/nitrate_reductase_complex.yaml").read_text())
    nodes = doc["causal_graphs"][0]["nodes"]
    node = next(n for n in nodes if n["node_id"] == "nitrate_reductase_complex")
    for text in (doc["definition"], node["description"]):
        assert "formation of nitrate from nitrite" not in text
        assert "nitrate to nitrite" in text.replace(" (NO3-)", "")
    assert doc["definition_source"] == "PMID:12910261"
    source = next(e for e in doc["evidence"] if e["reference"] == "GO:0009325")
    assert "formation of nitrate from nitrite" in source["notes"]
    assert "reverse" in source["notes"].lower()
