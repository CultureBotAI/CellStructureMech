"""Offline contracts for exact PRIDE Archive dataset-reference ingestion (#177).

The fixture is a minimal PROXI payload with the fields the adapter pins, plus
sentinel contact, description and file fields that the adapter must never
store. The sentinels are deliberately not email addresses or real URIs.
"""

from __future__ import annotations

import copy
import dataclasses
import http.client
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from scripts import pride_archive as pride
from tests.adapter_cli import run_cli

TAXON_XML = (
    b'<?xml version="1.0" ?><TaxaSet><Taxon><TaxId>135461</TaxId>'
    b"<ScientificName>Bacillus subtilis subsp. subtilis</ScientificName>"
    b"<ParentTaxId>1423</ParentTaxId><Rank>subspecies</Rank></Taxon></TaxaSet>"
)
TARGET = pride.TARGETS[0]
SENTINELS = ("SENTINEL-CONTACT-NAME", "SENTINEL-REPOSITORY-DESCRIPTION", "SENTINEL-FILE-URI")
PAGE = Path(__file__).resolve().parents[1] / "pages" / "structures" / "spore" / "endospore_coat.html"


def proxi(target: pride.Target = TARGET) -> dict:
    accession = target.accession
    return {
        "identifiers": [
            {"accession": "MS:1001919", "name": "ProteomeXchange accession number", "value": accession},
            {"accession": "MS:1001921", "name": "ProteomeXchange accession number version number",
             "value": "2"},
        ],
        "title": target.title,
        "description": SENTINELS[1],
        "contacts": [{"terms": [{"accession": "MS:1000586", "name": "contact name", "value": SENTINELS[0]}]}],
        "datasetFiles": [
            {"accession": "MS:1002846", "name": "Associated raw file URI", "value": SENTINELS[2]},
        ],
        "datasetSummary": {
            "announceDate": "2024-10-22",
            "hostingRepository": "PRIDE",
            "terms": [
                {"accession": "MS:1002854", "name": "Peer-reviewed dataset"},
                {"accession": "MS:1002857", "name": "Unsupported dataset by repository"},
            ],
        },
        "species": [{"terms": [
            {"accession": "MS:1001469", "name": "taxonomy: scientific name",
             "value": "Bacillus subtilis subsp. subtilis"},
            {"accession": "MS:1001467", "name": "taxonomy: NCBI TaxID", "value": str(target.taxon_id)},
        ]}],
        "publications": [{"terms": [
            {"accession": "MS:1000879", "name": "PubMed identifier", "value": target.pmid},
        ]}],
        # The live shape: every history row names its own deposit.
        "datasetHistory": [
            {"datasetIdentifier": accession, "revisionNumber": 0, "status": "ID requested",
             "identifierDate": "2016-06-30T04:02:57Z", "submissionDate": None, "revisionDate": None},
            {"datasetIdentifier": accession, "revisionNumber": 1, "status": "announced",
             "submissionDate": "2017-09-20T06:11:03Z", "revisionDate": None},
            {"datasetIdentifier": accession, "revisionNumber": 2, "status": "announced",
             "submissionDate": None, "revisionDate": "2024-10-22T04:30:39Z"},
        ],
        "fullDatasetLinks": [
            {"accession": "MS:1002852", "name": "Dataset FTP location", "value": SENTINELS[2]},
            {"accession": "MS:1001930", "name": "PRIDE project URI",
             "value": f"http://www.ebi.ac.uk/pride/archive/projects/{accession}"},
        ],
    }


def fetcher(payload: dict):
    def fetch(accession: str) -> dict:
        assert accession == TARGET.accession
        return copy.deepcopy(payload)

    return fetch


def ncbi(name: str = "Bacillus subtilis subsp. subtilis", parent: int = 1423,
         expected: int = TARGET.taxon_id):
    """NCBI stub that also checks the adapter asks about the deposit's taxon (#3104)."""
    def taxon(taxon_id: int) -> tuple[str, int]:
        assert taxon_id == expected
        return name, parent

    return taxon


def record() -> dict:
    return {
        "identifier": TARGET.record_id,
        "canonical_examples": [{"taxon_id": f"NCBITaxon:{TARGET.record_taxon_id}"}],
    }


def value_for(payload: dict | None = None, target: pride.Target = TARGET, taxon=None) -> dict:
    resolved = pride.resolve(target, fetch=fetcher(payload or proxi(target)), taxon=taxon or ncbi())
    return pride.normalize(target, resolved)


def test_exact_canary_resolves_and_normalizes_to_an_identifier_only_reference():
    value = value_for()
    assert value["accession"] == "PXD004473"
    assert value["repository"] == "PRIDE"
    assert value["dataset_type"] == "PROTEOMICS"
    assert value["url"] == "https://www.ebi.ac.uk/pride/archive/projects/PXD004473"
    assert value["publication"] == "PMID:27790212"
    assert value["organism"] == "NCBITaxon:135461 Bacillus subtilis subsp. subtilis"
    assert [item["reference"] for item in value["evidence"]] == ["PMID:27790212"] * 2
    assert [item["evidence_source"] for item in value["evidence"]] == ["full_text", "abstract"]
    assert all(item["snippet"] and item["explanation"] for item in value["evidence"])
    assert "PXD004473" in value["evidence"][0]["snippet"]
    assert "first announced 2017-09-20" in value["notes"]
    assert "MS:1002857" in value["notes"] and "partial submission" in value["notes"]
    assert "NCBI child of NCBITaxon:1423" in value["notes"]
    assert "NCBITaxon:1415167" in value["notes"]
    # PROXI's full record does carry contacts and file URIs; the notes must not
    # claim they were never requested, only that none is stored.
    assert "requested" not in value["notes"]
    assert "sample_count" not in value


def test_nothing_from_files_contacts_or_repository_description_is_stored():
    flat = repr(value_for())
    for sentinel in SENTINELS:
        assert sentinel not in flat
    assert "ftp://" not in flat
    assert "@" not in flat


def test_fetch_requests_exactly_one_accession_endpoint(monkeypatch):
    seen = []
    monkeypatch.setattr(pride, "get_json", lambda url: seen.append(url) or {})
    pride.fetch_dataset("PXD004473")
    assert seen == [f"{pride.PROXI}/PXD004473?resultType=full"]
    for bad in ("PXD4473", "PXD004473?search=spore", "pxd004473", "PXD004473/files"):
        with pytest.raises(ValueError, match="exact ProteomeXchange accession"):
            pride.fetch_dataset(bad)
    assert len(seen) == 1


def test_plan_requires_the_record_taxon_before_it_fetches():
    called = False

    def fetch(_accession):
        nonlocal called
        called = True

    records = [(Path("endospore_coat.yaml"), {"identifier": TARGET.record_id})]
    with pytest.raises(ValueError, match=f"NCBITaxon:{TARGET.record_taxon_id}"):
        pride.plan(records, fetch=fetch, taxon=ncbi())
    assert called is False


def test_plan_refuses_a_missing_target_record():
    with pytest.raises(ValueError, match="target record is missing"):
        pride.plan([(Path("other.yaml"), {"identifier": "GO:0000001"})], fetch=fetcher(proxi()), taxon=ncbi())


def test_plan_is_idempotent_by_landing_url():
    rec = record()
    first = pride.plan([(Path("coat.yaml"), rec)], fetch=fetcher(proxi()), taxon=ncbi())
    assert first[0][-1] == "added"
    rec["datasets"], _ = pride.upsert(rec.get("datasets"), "url", first[0][3])
    again = pride.plan([(Path("coat.yaml"), rec)], fetch=fetcher(proxi()), taxon=ncbi())
    assert again[0][-1] == "unchanged"
    assert len(rec["datasets"]) == 1


@pytest.mark.parametrize(
    ("identifier", "reason"),
    [("", "blank datasetIdentifier"), (" \t", "blank datasetIdentifier"),
     ("PXD000001", "foreign dataset history")],
)
def test_blank_and_foreign_history_identifiers_are_distinguished(identifier, reason):
    payload = proxi()
    payload["datasetHistory"][0]["datasetIdentifier"] = identifier
    with pytest.raises(ValueError, match=reason):
        pride.first_announcement(payload, TARGET.accession)


@pytest.mark.parametrize("foreign_first", [False, True])
def test_mixed_unidentified_and_foreign_history_advises_retry(foreign_first):
    rows = [{}, {"datasetIdentifier": "PXD000001"}]
    if foreign_first:
        rows.reverse()
    with pytest.raises(ValueError, match="retry"):
        pride.first_announcement({"datasetHistory": rows}, TARGET.accession)


def test_an_update_is_recorded_as_an_update():
    assert pride.curation_changes(TARGET, "added")[0] == "ADD_PROTEOMICS_DATASET"
    action, text = pride.curation_changes(TARGET, "updated")
    assert action == "UPDATE_PROTEOMICS_DATASET"
    assert text.startswith("#177: updated PRIDE dataset PXD004473")
    assert "curator-written summary fields" in text and "no PRIDE-authored text" in text


def _mutate(payload: dict, mutation: str) -> None:
    if mutation == "title":
        payload["title"] = "A different project."
    elif mutation == "host":
        payload["datasetSummary"]["hostingRepository"] = "MassIVE"
    elif mutation == "taxon":
        payload["species"][0]["terms"][1]["value"] = "224308"
    elif mutation == "no_taxon":
        payload["species"] = []
    elif mutation == "two_taxa":
        payload["species"].append(copy.deepcopy(payload["species"][0]))
    elif mutation == "pmid":
        payload["publications"][0]["terms"][0]["value"] = "1"
    elif mutation == "no_pmid":
        payload["publications"] = []
    elif mutation == "two_pmids":
        payload["publications"].append(copy.deepcopy(payload["publications"][0]))
    elif mutation == "accession":
        payload["identifiers"][0]["value"] = "PXD000001"
    elif mutation == "announced":
        payload["datasetHistory"][1]["submissionDate"] = "2018-01-01T00:00:00Z"
    elif mutation == "foreign_history":
        # The live defect: another deposit's rows beside this deposit's identity.
        payload["datasetHistory"] = [
            {"datasetIdentifier": "PXD012377", "revisionNumber": 0, "status": "ID requested",
             "identifierDate": "2022-10-14T06:28:11Z"},
            {"datasetIdentifier": "PXD012377", "revisionNumber": 1, "status": "announced",
             "submissionDate": "2017-09-20T06:11:03Z"},
        ]
    elif mutation == "unidentified_history":
        del payload["datasetHistory"][0]["datasetIdentifier"]
    elif mutation == "numeric_history_id":
        payload["datasetHistory"][0]["datasetIdentifier"] = 4473
    elif mutation == "null_history_id":
        payload["datasetHistory"][0]["datasetIdentifier"] = None
    elif mutation == "no_history":
        payload["datasetHistory"] = None
    elif mutation == "peer_review":
        payload["datasetSummary"]["terms"] = payload["datasetSummary"]["terms"][1:]
    elif mutation == "submission":
        payload["datasetSummary"]["terms"][1] = {
            "accession": "MS:1002856", "name": "Supported dataset by repository"}
    elif mutation == "extra_term":
        payload["datasetSummary"]["terms"].append(
            {"accession": "MS:1002856", "name": "Supported dataset by repository"})
    elif mutation == "summary_shape":
        payload["datasetSummary"] = [payload["datasetSummary"]]
    elif mutation == "landing":
        payload["fullDatasetLinks"][1]["value"] = "http://www.ebi.ac.uk/pride/archive/projects/PXD000001"
    elif mutation == "no_landing":
        payload["fullDatasetLinks"] = payload["fullDatasetLinks"][:1]
    else:
        raise AssertionError(mutation)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("title", "contract changed"),
        ("host", "contract changed"),
        ("taxon", "contract changed"),
        ("no_taxon", "exactly one NCBI taxon"),
        ("two_taxa", "exactly one NCBI taxon"),
        ("pmid", "contract changed"),
        ("no_pmid", "exactly one PubMed"),
        ("two_pmids", "exactly one PubMed"),
        ("accession", "accession mismatch"),
        ("announced", "contract changed"),
        ("foreign_history", "foreign dataset history"),
        ("unidentified_history", "row without datasetIdentifier"),
        ("numeric_history_id", "datasetIdentifier must be a string"),
        ("null_history_id", "datasetIdentifier must be a string"),
        ("no_history", "history is missing"),
        ("peer_review", "terms changed"),
        ("submission", "terms changed"),
        ("extra_term", "terms changed"),
        ("summary_shape", "summary is not an object"),
        ("landing", "project URI changed"),
        ("no_landing", "exactly one PRIDE project URI"),
    ],
)
def test_source_drift_fails_closed(mutation, message):
    payload = proxi()
    _mutate(payload, mutation)
    with pytest.raises(ValueError, match=message):
        pride.resolve(TARGET, fetch=fetcher(payload), taxon=ncbi())


@pytest.mark.parametrize(
    ("taxon", "message"),
    [
        (ncbi(parent=1386), "not the record taxon"),
        (ncbi(name="Bacillus subtilis"), "is now named"),
    ],
)
def test_ncbi_parent_and_label_are_reverified(taxon, message):
    with pytest.raises(ValueError, match=message):
        pride.resolve(TARGET, fetch=fetcher(proxi()), taxon=taxon)


def test_a_deposit_taxon_equal_to_the_record_taxon_needs_no_parent_link():
    same = dataclasses.replace(TARGET, taxon_id=1423, record_taxon_id=1423, taxon_name="Bacillus subtilis")
    value = value_for(
        proxi(same), target=same, taxon=ncbi(name="Bacillus subtilis", parent=653685, expected=1423)
    )
    assert value["organism"] == "NCBITaxon:1423 Bacillus subtilis"
    assert "NCBI child of" not in value["notes"]


def test_fetch_taxon_parses_ncbi_efetch(monkeypatch):
    monkeypatch.setattr(pride, "get_bytes", lambda _url: TAXON_XML)
    assert pride.fetch_taxon(135461) == ("Bacillus subtilis subsp. subtilis", 1423)
    with pytest.raises(ValueError, match="exactly taxon"):
        pride.fetch_taxon(1423)


@pytest.fixture
def cli_record(tmp_path, monkeypatch):
    path = tmp_path / "coat.yaml"
    doc = dict(
        record(), label="test coat", definition="Test structure.", definition_source=TARGET.record_id,
        structure_category="SPORE", structure_kind="ENVELOPE_LAYER", mapping_status="PROPOSED",
    )
    doc["canonical_examples"][0].update(taxon_label="test taxon", reference=TARGET.record_id)
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")

    monkeypatch.setattr(pride, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(pride, "load_records", partial(pride.load_records, tmp_path))
    provider = Mock(return_value=proxi())
    monkeypatch.setattr(pride, "get_json", provider)
    monkeypatch.setattr(pride, "get_bytes", Mock(return_value=TAXON_XML))
    return path, provider


def test_cli_default_dry_run_then_apply(cli_record, capsys):
    path, _provider = cli_record
    original = path.read_bytes()
    status, out, err = run_cli(pride, capsys)
    assert status == 0 and not err
    assert "dry run" in out and TARGET.accession in out
    assert path.read_bytes() == original

    status, out, err = run_cli(pride, capsys, "--apply")
    assert status == 0 and not err
    assert "wrote 1 dataset reference" in out
    written = path.read_bytes()
    assert written != original
    doc = yaml.safe_load(written)
    assert [ds["accession"] for ds in doc.pop("datasets")] == [TARGET.accession]
    assert [event["action"] for event in doc.pop("curation_history")] == ["ADD_PROTEOMICS_DATASET"]
    assert doc == yaml.safe_load(original)


@pytest.mark.parametrize(("failure", "expected_status", "diagnostic"), [
    ("provider", 2, "PRIDE Archive import refused"),
    ("validation", 1, "validation failed"),
])
def test_cli_apply_refusals_leave_bytes_untouched(cli_record, capsys, failure, expected_status, diagnostic):
    path, provider = cli_record
    if failure == "provider":
        provider.side_effect = http.client.IncompleteRead(b"")
    else:
        invalid = yaml.safe_load(path.read_bytes())
        del invalid["definition"]
        path.write_text(yaml.safe_dump(invalid), encoding="utf-8")
    original = path.read_bytes()
    status, out, err = run_cli(pride, capsys, "--apply")
    assert status == expected_status
    assert diagnostic in err and "Traceback" not in err
    assert "wrote" not in out
    assert path.read_bytes() == original


def test_committed_page_shows_the_reference_and_its_boundaries():
    """`render_pages.py --check` keeps the page current; this pins what it must say."""
    page = PAGE.read_text(encoding="utf-8")
    assert "<h2>Datasets</h2>" in page
    assert 'href="https://www.ebi.ac.uk/pride/archive/projects/PXD004473"' in page
    assert "<code>PXD004473</code>" in page
    assert "PRIDE · PROTEOMICS" in page
    assert "with the dataset identifier PXD004473." in page
    assert "no file URIs, protein tables, repository description or contact details are stored" in page
