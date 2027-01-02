"""Keep the organism tied to the microscopy study that examined it."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / "data/structures/membrane_organelle"
CASELLA = "DOI:10.1016/j.molp.2017.09.019"
STRAIN = "Synechococcus elongatus PCC 7942"


def record(slug):
    return yaml.safe_load((ROOT / f"{slug}.yaml").read_text())


@pytest.mark.parametrize("slug", ["thylakoid", "thylakoid_membrane"])
def test_casella_example_identifies_the_imaged_strain(slug):
    examples = [e for e in record(slug)["canonical_examples"] if e["reference"] == CASELLA]
    assert [(e["taxon_id"], e["taxon_label"]) for e in examples] == [("NCBITaxon:1140", STRAIN)]


def test_casella_photosystem_notes_identify_the_same_strain():
    notes = [
        (component["component_id"], item["notes"])
        for component in record("thylakoid_membrane")["components"]
        for item in component["evidence"]
        if item["reference"] == CASELLA
    ]
    assert {"photosystem_i", "photosystem_ii"} <= {component for component, _ in notes}
    for _, note in notes:
        assert STRAIN in note
        assert "Synechocystis" not in note and "6803" not in note
