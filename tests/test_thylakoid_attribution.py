"""Keep the organism tied to the microscopy study that examined it."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / "data/structures/membrane_organelle"
CASELLA = "DOI:10.1016/j.molp.2017.09.019"
STRAIN = "Synechococcus elongatus PCC 7942"


def record(slug):
    return yaml.safe_load((ROOT / f"{slug}.yaml").read_text())


def test_casella_example_identifies_the_imaged_strain():
    examples = [e for e in record("thylakoid")["canonical_examples"] if e["reference"] == CASELLA]
    assert [(e["taxon_id"], e["taxon_label"]) for e in examples] == [("NCBITaxon:1140", STRAIN)]
