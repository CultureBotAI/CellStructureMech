"""Offline contracts for exact PRIDE Archive dataset-reference ingestion (#177).

The fixture is a minimal PROXI payload carrying only the fields the adapter
pins. It deliberately omits the live response's contacts, file list and
description, which the adapter must never read or store.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from scripts import pride_archive as pride

TARGET = pride.TARGETS[0]


def proxi(target: pride.Target = TARGET) -> dict:
    return {
        "identifiers": [
            {"accession": "MS:1001919", "name": "ProteomeXchange accession number",
             "value": target.accession},
            {"accession": "MS:1001921", "name": "ProteomeXchange accession number version number",
             "value": "2"},
        ],
        "title": target.title,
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
        "datasetHistory": [
            {"revisionNumber": 0, "status": "ID requested", "submissionDate": None, "revisionDate": None},
            {"revisionNumber": 1, "status": "announced",
             "submissionDate": "2017-09-20T06:11:03Z", "revisionDate": None},
            {"revisionNumber": 2, "status": "announced",
             "submissionDate": None, "revisionDate": "2024-10-22T04:30:39Z"},
        ],
        "fullDatasetLinks": [
            {"accession": "MS:1002852", "name": "Dataset FTP location",
             "value": f"ftp://ftp.pride.ebi.ac.uk/pride/data/archive/2017/09/{target.accession}"},
            {"accession": "MS:1001930", "name": "PRIDE project URI",
             "value": f"http://www.ebi.ac.uk/pride/archive/projects/{target.accession}"},
        ],
    }


def fetcher(payload: dict):
    def fetch(accession: str) -> dict:
        assert accession == TARGET.accession
        return copy.deepcopy(payload)

    return fetch


def ncbi(name: str = "Bacillus subtilis subsp. subtilis", parent: int = 1423):
    def taxon(taxon_id: int) -> tuple[str, int]:
        assert taxon_id == TARGET.taxon_id
        return name, parent

    return taxon


def record() -> dict:
    return {
        "identifier": TARGET.record_id,
        "canonical_examples": [{"taxon_id": f"NCBITaxon:{TARGET.record_taxon_id}"}],
    }


def test_exact_canary_resolves_and_normalizes_to_an_identifier_only_reference():
    value = pride.normalize(TARGET, pride.resolve(TARGET, fetch=fetcher(proxi()), taxon=ncbi()))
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
    assert "announced" not in value["notes"]
    assert "MS:1002857" in value["notes"] and "partial submission" in value["notes"]
    assert "NCBI child of NCBITaxon:1423" in value["notes"]
    # PROXI's full record does carry contacts and file URIs; the notes must not
    # claim they were never requested, only that none is stored.
    assert "requested" not in value["notes"]
    assert "sample_count" not in value


def test_nothing_from_files_or_contacts_is_stored():
    value = pride.normalize(TARGET, pride.resolve(TARGET, fetch=fetcher(proxi()), taxon=ncbi()))
    flat = repr(value)
    assert "ftp://" not in flat
    assert "@" not in flat
    assert "components" not in value


def test_plan_requires_the_record_taxon_before_it_fetches():
    called = False

    def fetch(_accession):
        nonlocal called
        called = True

    records = [(Path("endospore_coat.yaml"), {"identifier": TARGET.record_id})]
    with pytest.raises(ValueError, match=f"NCBITaxon:{TARGET.record_taxon_id}"):
        pride.plan(records, fetch=fetch, taxon=ncbi())
    assert called is False


def test_plan_is_idempotent_by_landing_url():
    rec = record()
    first = pride.plan([(Path("coat.yaml"), rec)], fetch=fetcher(proxi()), taxon=ncbi())
    assert first[0][-1] == "added"
    rec["datasets"], _ = pride.upsert(rec.get("datasets"), "url", first[0][3])
    again = pride.plan([(Path("coat.yaml"), rec)], fetch=fetcher(proxi()), taxon=ncbi())
    assert again[0][-1] == "unchanged"
    assert len(rec["datasets"]) == 1


def _mutate(payload: dict, mutation: str) -> None:
    if mutation == "title":
        payload["title"] = "A different project."
    elif mutation == "host":
        payload["datasetSummary"]["hostingRepository"] = "MassIVE"
    elif mutation == "taxon":
        payload["species"][0]["terms"][1]["value"] = "224308"
    elif mutation == "pmid":
        payload["publications"][0]["terms"][0]["value"] = "1"
    elif mutation == "no_pmid":
        payload["publications"] = []
    elif mutation == "two_pmids":
        payload["publications"].append(copy.deepcopy(payload["publications"][0]))
    elif mutation == "accession":
        payload["identifiers"][0]["value"] = "PXD000001"
    elif mutation == "peer_review":
        payload["datasetSummary"]["terms"] = payload["datasetSummary"]["terms"][1:]
    elif mutation == "submission":
        payload["datasetSummary"]["terms"][1] = {
            "accession": "MS:1002856", "name": "Supported dataset by repository"}
    elif mutation == "landing":
        payload["fullDatasetLinks"][1]["value"] = "http://www.ebi.ac.uk/pride/archive/projects/PXD000001"
    else:
        raise AssertionError(mutation)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("title", "contract changed"),
        ("host", "contract changed"),
        ("taxon", "contract changed"),
        ("pmid", "contract changed"),
        ("no_pmid", "exactly one PubMed"),
        ("two_pmids", "exactly one PubMed"),
        ("accession", "accession mismatch"),
        ("peer_review", "MS:1002854"),
        ("submission", "MS:1002857"),
        ("landing", "project URI changed"),
    ],
)
def test_source_drift_fails_closed(mutation, message):
    payload = proxi()
    _mutate(payload, mutation)
    with pytest.raises(ValueError, match=message):
        pride.resolve(TARGET, fetch=fetcher(payload), taxon=ncbi())


def test_a_foreign_dataset_history_neither_breaks_nor_changes_the_reference():
    """Live PROXI sometimes attaches another deposit's history (seen 2026-12-01)."""
    expected = pride.normalize(TARGET, pride.resolve(TARGET, fetch=fetcher(proxi()), taxon=ncbi()))
    payload = proxi()
    payload["datasetHistory"] = [
        {"revisionNumber": 0, "status": "ID requested", "identifierDate": "2022-10-14T06:28:11Z"},
        {"revisionNumber": 1, "status": "announced", "submissionDate": "2025-03-17T05:43:36Z"},
    ]
    value = pride.normalize(TARGET, pride.resolve(TARGET, fetch=fetcher(payload), taxon=ncbi()))
    assert value == expected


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


def test_fetch_taxon_parses_ncbi_efetch(monkeypatch):
    xml = (
        b'<?xml version="1.0" ?><TaxaSet><Taxon><TaxId>135461</TaxId>'
        b"<ScientificName>Bacillus subtilis subsp. subtilis</ScientificName>"
        b"<ParentTaxId>1423</ParentTaxId><Rank>subspecies</Rank></Taxon></TaxaSet>"
    )
    monkeypatch.setattr(pride, "get_bytes", lambda _url: xml)
    assert pride.fetch_taxon(135461) == ("Bacillus subtilis subsp. subtilis", 1423)
    with pytest.raises(ValueError, match="exactly taxon"):
        pride.fetch_taxon(1423)


def test_the_adapter_never_uses_a_keyword_search_endpoint():
    source = Path(pride.__file__).read_text(encoding="utf-8")
    assert "search?" not in source
    assert "keyword=" not in source.casefold()
