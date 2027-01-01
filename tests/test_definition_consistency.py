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


def test_arp_pairs_match_the_component_and_yeast_protein():
    doc = yaml.safe_load((ROOT / "cytoskeleton/arp2_3_protein_complex.yaml").read_text())
    for gene, subunit, accession in (("Arc19", 4, "P33204"), ("Arc18", 3, "Q05933")):
        pair = f"{gene}/ARPC{subunit}"
        assert pair in doc["definition"]
        assert doc["definition"].count(f"{gene}/ARPC") == 1
        component = next(c for c in doc["components"] if pair in c["label"])
        protein = next(p for p in component["protein_examples"] if p["gene_symbol"] == gene.upper())
        assert protein["uniprot_id"] == f"UniProtKB:{accession}"
        assert protein["protein_label"].endswith(f"subunit {subunit}")
