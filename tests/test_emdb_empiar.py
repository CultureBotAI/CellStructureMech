"""Offline contract tests for the linked EMPIAR/EMDB adapter."""

from __future__ import annotations

import http.client
from unittest.mock import Mock

import pytest

from scripts import emdb_empiar as ee
from tests.adapter_cli import run_cli

EMPIAR = {
    "title": "ATP synthase raw micrographs",
    "status": "REL",
    "cross_references": ["EMD-1234"],
    "entry_doi": "10.6019/EMPIAR-10000",
    "imagesets": [{"category": "micrographs - multiframe", "num_images_or_tilt_series": 12}],
    "citation": [{"doi": "10.1000/example"}],
}
EMDB = {
    "emdb_id": "EMD-1234",
    "admin": {
        "title": "E. coli ATP synthase",
        "authors_list": {"author": [{"valueOf_": "Curator A"}, {"valueOf_": "Curator B"}]},
    },
    "sample": {
        "natural_source": {
            "organism": {"ncbi": 83333, "valueOf_": "Escherichia coli K-12"}
        }
    },
    "final_reconstruction": {"resolution": {"valueOf_": "3.2", "units": "Å"}},
}


def test_taxon_is_resolved_from_emdb_not_empiar():
    assert ee.emdb_taxa(EMDB) == {"NCBITaxon:83333": "Escherichia coli K-12"}
    assert ee.empiar_xrefs(EMPIAR) == {"EMD-1234"}


def test_only_exact_emdb_cross_references_count_as_taxon_bridges():
    mixed = {
        "cross_references": [
            "PDB:1ABC",
            {"name": "EMD-4321"},
            {"name": "EMD-not-a-number"},
            {"name": "PDB:2DEF"},
        ]
    }
    assert ee.empiar_xrefs(mixed) == {"EMD-4321"}
    assert ee.empiar_xrefs({"cross_references": ["PDB:1ABC"]}) == set()


def test_entries_preserve_raw_dataset_and_representative_image_separately():
    dataset, image = ee.build_entries(
        "EMPIAR-10000",
        EMPIAR,
        "EMD-1234",
        EMDB,
        taxon_id="NCBITaxon:83333",
        modality="CRYO_EM",
        caption=None,
        image_bytes=b"png",
        filename="emdb_emd_1234.png",
        retrieved_on="2026-08-30",
    )

    assert dataset["accession"] == "EMPIAR:10000"
    assert dataset["sample_count"] == 12
    assert dataset["repository"] == "OTHER"
    assert image["source"] == "EMDB"
    assert image["licence"] == "PUBLIC_DOMAIN"
    assert image["reference"] == "DOI:10.1000/example"
    assert "resolution: 3.2 Å" in image["notes"]
    assert "physical_properties" not in dataset and "physical_properties" not in image


def test_requested_taxon_must_be_asserted_by_emdb():
    with pytest.raises(ValueError, match="does not assert"):
        ee.build_entries(
            "EMPIAR-10000",
            EMPIAR,
            "EMD-1234",
            EMDB,
            taxon_id="NCBITaxon:2",
            modality="CRYO_EM",
            caption=None,
            image_bytes=b"png",
            filename="x.png",
            retrieved_on="2026-08-30",
        )


@pytest.mark.parametrize(("mode", "responses", "message"), [
    ("coverage", [[]], "EMPIAR search response"),
    ("coverage", [{"EMPIAR-10000": []}], "EMPIAR search entry"),
    ("coverage", [http.client.IncompleteRead(b"partial")], "IncompleteRead"),
    ("image", [[]], "EMPIAR entry response"),
    ("image", [{"EMPIAR-10000": EMPIAR}, []], "EMDB entry response"),
    ("image", [{"EMPIAR-10000": EMPIAR}, http.client.IncompleteRead(b"partial")], "IncompleteRead"),
    ("image", [{"EMPIAR-10000": EMPIAR}, {**EMDB, "admin": []}], "EMDB admin"),
    ("image", [{"EMPIAR-10000": {**EMPIAR, "imagesets": [5]}}, EMDB], "EMPIAR imagesets"),
    ("image", [{"EMPIAR-10000": EMPIAR}, {**EMDB, "sample": {"natural_source": {"organism": [1]}}}],
     "EMDB organism"),
    ("image", [AttributeError("unexpected adapter bug")], None),
])
def test_cli_refuses_malformed_or_interrupted_answers(
    mode, responses, message, monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(ee, "get_json", Mock(side_effect=responses))
    monkeypatch.setattr(ee, "get_bytes", Mock(return_value=b"\x89PNG\r\n\x1a\n"))
    writer = Mock()
    monkeypatch.setattr(ee, "write_image_with_validated_record", writer)
    monkeypatch.setattr(ee, "REPO_ROOT", tmp_path)
    record = tmp_path / "record.yaml"
    original = b"canonical_examples:\n- taxon_id: NCBITaxon:83333\n"
    record.write_bytes(original)
    args = [mode]
    if mode == "image":
        args.extend(["--empiar", "EMPIAR-10000", "--emdb", "EMD-1234", "--record", str(record),
                     "--taxon", "NCBITaxon:83333", "--modality", "CRYO_EM", "--apply"])

    if message is None:
        with pytest.raises(AttributeError, match="unexpected adapter bug"):
            run_cli(ee, capsys, *args)
    else:
        status, out, err = run_cli(ee, capsys, *args)
        assert status == 2 and not out
        assert "EMDB/EMPIAR import refused:" in err and message in err and "Traceback" not in err
    writer.assert_not_called()
    assert record.read_bytes() == original
    assert list(tmp_path.iterdir()) == [record]


def _entries_with(empiar):
    return ee.build_entries(
        "EMPIAR-10000",
        empiar,
        "EMD-1234",
        EMDB,
        taxon_id="NCBITaxon:83333",
        modality="CRYO_EM",
        caption=None,
        image_bytes=b"png",
        filename="x.png",
        retrieved_on="2026-08-30",
    )


@pytest.mark.parametrize(
    "field,label",
    [
        ("citation", "EMPIAR citations"),
        ("imagesets", "EMPIAR imagesets"),
        ("cross_references", "EMPIAR cross_references"),
    ],
)
@pytest.mark.parametrize("value", [{}, False, 0, ""])
def test_optional_empiar_arrays_refuse_falsey_non_lists(field, label, value):
    payload = {**EMPIAR, field: value}
    with pytest.raises(ValueError, match=f"{label} must be a JSON array"):
        if field == "cross_references":
            ee.empiar_xrefs(payload)
        else:
            _entries_with(payload)


@pytest.mark.parametrize("field", ["citation", "imagesets", "cross_references"])
@pytest.mark.parametrize("state", ["missing", "null", "empty"])
def test_optional_empiar_arrays_accept_absent_or_empty(field, state):
    payload = EMPIAR.copy()
    if state == "missing":
        del payload[field]
    else:
        payload[field] = None if state == "null" else []
    if field == "cross_references":
        assert ee.empiar_xrefs(payload) == set()
        return
    dataset, image = _entries_with(payload)
    expected_doi = EMPIAR["entry_doi"] if field == "citation" else EMPIAR["citation"][0]["doi"]
    assert dataset["publication"] == image["reference"] == f"DOI:{expected_doi}"
    assert dataset["sample_count"] == (0 if field == "imagesets" else 12)
