#!/usr/bin/env python3
"""Ingest fixed, curator-reviewed PRIDE Archive proteomics dataset references.

Each target names one exact ProteomeXchange accession. The adapter resolves it
through the ProteomeXchange PROXI dataset endpoint for that accession -- never a
keyword search -- and accepts it only when PRIDE is the hosting repository and
the pinned title, NCBI taxon, PubMed link, PRIDE project URI, first
announcement date and exact dataset-summary terms are unchanged. PROXI was
chosen rather than the PRIDE v2/v3 project endpoints because both returned HTTP
500 for every request during the session that wrote this adapter (2026-12-01);
PROXI is the consortium's own per-accession API and reports the hosting
repository and the PRIDE project URI (#177). On 2026-12-02 the PRIDE v2 and v3
project endpoints answered again (HTTP 200) and agreed with the pinned first
announcement date and partial submission; the owner kept PROXI (#3094, #3114).

PROXI's ``datasetHistory`` is read defensively. On 2026-12-01, about one in ten
identical requests for PXD004473 returned another deposit's history rows (each
row naming that other deposit in ``datasetIdentifier``) beside this deposit's
own title and identifiers. A response whose history names any other deposit is
refused as a whole, so a retried run is needed rather than a guessed date.

Organism gate: the deposit's NCBI taxon must be named by the target record, or
be the direct NCBI Taxonomy child of a taxon the record names. The parent is
pinned per target and re-verified at NCBI, and the organism label is NCBI's
scientific name, not the repository's own string.

Identifier and link only (source queue ``use=REFERENCE``): the adapter stores
the accession, NCBI organism, repository, landing URL and publication, plus
curator-written summary fields and curator-chosen verbatim quotations from the
open-access paper. No PRIDE- or ProteomeXchange-authored text is stored: never
dataset files or their URIs, contact details, protocol prose or the repository
description. Protein identifications are not promoted to ``components``: which
identified proteins are coat constituents is the paper's analysis and a
curator's decision. Dry-run is the default; pass ``--apply`` to write validated
records.
"""

from __future__ import annotations

import argparse
import http.client
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from cellstructuremech.curate.curation_event import record_curation_event
from cellstructuremech.ingest import get_bytes, get_json, require_record_taxon, upsert
from cellstructuremech.validation.write_validated import (
    ValidationFailedError,
    write_validated_structure,
)

try:
    from corpus import REPO_ROOT, load_records
except ImportError:
    from scripts.corpus import REPO_ROOT, load_records


PROXI = "https://proteomecentral.proteomexchange.org/api/proxi/v0.1/datasets"
PRIDE_PROJECT = "https://www.ebi.ac.uk/pride/archive/projects"
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
ACCESSION = re.compile(r"PXD[0-9]{6}\Z")

# PSI-MS controlled-vocabulary accessions read from the PROXI payload.
PX_ACCESSION = "MS:1001919"
TAXON_ID = "MS:1001467"
PUBMED_ID = "MS:1000879"
PRIDE_PROJECT_URI = "MS:1001930"
PEER_REVIEWED = ("MS:1002854", "Peer-reviewed dataset")
# "Unsupported dataset by repository": PSI-MS defines it as what "is usually
# called a partial submission" -- PRIDE's submission type PARTIAL.
PARTIAL_SUBMISSION = ("MS:1002857", "Unsupported dataset by repository")


@dataclass(frozen=True)
class Target:
    record_id: str
    accession: str
    title: str
    taxon_id: int
    taxon_name: str
    record_taxon_id: int
    pmid: str
    first_announced: str
    summary_terms: frozenset[tuple[str, str]]
    short_title: str
    description: str
    sample_types: tuple[str, ...]
    conditions: tuple[str, ...]
    platform: str
    findings: str
    # (verbatim quotation, where in the open-access paper, why it bears on the dataset)
    snippets: tuple[tuple[str, str, str], ...]
    notes: str


TARGETS = (
    Target(
        record_id="GO:0043593",
        accession="PXD004473",
        title=(
            "The influence of sporulation medium on the spore coat protein composition "
            "of Bacillus subtilis spores."
        ),
        taxon_id=135461,
        taxon_name="Bacillus subtilis subsp. subtilis",
        record_taxon_id=1423,
        pmid="27790212",
        first_announced="2017-09-20",
        summary_terms=frozenset({PEER_REVIEWED, PARTIAL_SUBMISSION}),
        short_title="Spore-coat proteomics under two sporulation conditions",
        description=(
            "Quantitative 14N/15N proteomics of SDS-treated coat material isolated from 1:1 "
            "mixtures of Bacillus subtilis spores sporulated on solid 2x SG agar (14N) and in "
            "liquid MOPS-buffered defined medium (15N)."
        ),
        sample_types=("SDS-treated endospore coat isolate from a 1:1 14N/15N spore mixture",),
        conditions=(
            "sporulation on solid 2x Schaeffer's-glucose (2x SG) agar, 14N",
            "sporulation in liquid MOPS-buffered defined medium, 15N-labelled",
        ),
        platform="LC-FT-ICR MS/MS (Bruker ApexUltra, 7 T)",
        findings=(
            "The associated paper reports that sporulation conditions change endospore coat "
            "protein composition: most identified inner-coat and crust proteins were more "
            "abundant, and most outer-coat proteins less abundant, in spores prepared on solid "
            "2x SG agar relative to spores prepared in liquid MOPS-buffered defined medium. "
            "Each condition carries one isotope label (14N solid, 15N liquid)."
        ),
        snippets=(
            (
                "The proteomics data has been deposited to the ProteomeXchange Consortium "
                "(Vizcaíno et al., 2014) via the PRIDE partner repository with the dataset "
                "identifier PXD004473.",
                "full_text",
                "The open-access paper's Methods name this accession as its PRIDE deposit.",
            ),
            (
                "most of the identified inner coat and crust proteins are significantly more "
                "abundant while most of the outer coat proteins are significantly less abundant "
                "for the spores prepared on solid SG agar plates relative to the spores prepared "
                "in the liquid MOPS buffered defined medium.",
                "abstract",
                "The paper's abstract states the coat-layer abundance differences this "
                "dataset quantifies.",
            ),
        ),
        notes=(
            "The paper's Methods name wild-type strain PY79 (NCBITaxon:1415167, Bacillus "
            "subtilis PY79); the deposit records only the subspecies. The title, description, "
            "conditions, platform and findings are curator-written from the CC BY paper, not "
            "repository text. The deposit's identifications are not promoted to record "
            "components: which identified proteins are coat constituents rests on the paper's "
            "analysis and curator review (#177)."
        ),
    ),
)


def _terms(items) -> list[dict]:
    """Flatten PROXI ``[{terms: [...]}, ...]`` or ``[{accession, name, value}]`` lists."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError(f"expected a PROXI term list, got {type(items).__name__}")
    flat: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("terms"), list):
            flat.extend(term for term in item["terms"] if isinstance(term, dict))
        else:
            flat.append(item)
    return flat


def _values(items, accession: str) -> list[str]:
    return [str(term.get("value")) for term in _terms(items) if term.get("accession") == accession]


def _exactly_one(items, accession: str, what: str) -> str:
    values = _values(items, accession)
    if len(values) != 1:
        raise ValueError(f"expected exactly one {what} ({accession}); got {values!r}")
    return values[0]


def fetch_dataset(accession: str) -> dict:
    if not ACCESSION.fullmatch(accession):
        raise ValueError(f"not an exact ProteomeXchange accession: {accession!r}")
    return get_json(f"{PROXI}/{accession}?resultType=full")


def fetch_taxon(taxon_id: int) -> tuple[str, int]:
    """NCBI's scientific name and parent taxon id for one taxon."""
    root = ET.fromstring(get_bytes(f"{EFETCH}?db=taxonomy&id={taxon_id}&retmode=xml"))
    taxa = root.findall("Taxon")
    if len(taxa) != 1 or taxa[0].findtext("TaxId") != str(taxon_id):
        raise ValueError(f"NCBI taxonomy did not return exactly taxon {taxon_id}")
    name = (taxa[0].findtext("ScientificName") or "").strip()
    parent = (taxa[0].findtext("ParentTaxId") or "").strip()
    if not name or not parent.isdigit():
        raise ValueError(f"NCBI taxonomy record for {taxon_id} lacks a name or parent")
    return name, int(parent)


def first_announcement(dataset: dict, accession: str) -> str:
    """Date of the earliest announced revision, refusing a history from another deposit."""
    history = dataset.get("datasetHistory")
    if not isinstance(history, list) or not all(isinstance(item, dict) for item in history):
        raise ValueError(f"{accession} dataset history is missing or malformed")
    for item in history:
        if "datasetIdentifier" not in item:
            reason = "has a row without datasetIdentifier"
        elif not isinstance(item["datasetIdentifier"], str):
            reason = "row's datasetIdentifier must be a string"
        elif not item["datasetIdentifier"].strip():
            reason = "has a blank datasetIdentifier"
        else:
            continue
        raise ValueError(f"{accession} dataset history {reason}; retry the request")
    foreign = sorted({item["datasetIdentifier"] for item in history} - {accession})
    if foreign:
        raise ValueError(
            f"{accession} response carries a foreign dataset history ({', '.join(foreign)}); "
            "retry rather than trust any field of it"
        )
    dated = sorted(
        (item["revisionNumber"], str(item.get("submissionDate") or item.get("revisionDate") or ""))
        for item in history
        if item.get("status") == "announced" and isinstance(item.get("revisionNumber"), int)
    )
    if not dated or not dated[0][1]:
        raise ValueError(f"{accession} dataset history has no dated announced revision")
    return dated[0][1][:10]


def resolve(target: Target, fetch=fetch_dataset, taxon=fetch_taxon) -> dict:
    """Fetch one exact accession and refuse any drift from the curated contract."""
    dataset = fetch(target.accession)
    if not isinstance(dataset, dict):
        raise ValueError(f"{target.accession}: PROXI response is not an object")
    accession = _exactly_one(dataset.get("identifiers"), PX_ACCESSION, "ProteomeXchange accession")
    if accession != target.accession:
        raise ValueError(f"accession mismatch: asked for {target.accession}, got {accession}")
    first = first_announcement(dataset, target.accession)

    summary = dataset.get("datasetSummary")
    if not isinstance(summary, dict):
        raise ValueError(f"{target.accession} dataset summary is not an object")
    observed = {
        "title": dataset.get("title"),
        "hostingRepository": summary.get("hostingRepository"),
        "taxon": _exactly_one(dataset.get("species"), TAXON_ID, "NCBI taxon"),
        "pmid": _exactly_one(dataset.get("publications"), PUBMED_ID, "PubMed identifier"),
        "first_announced": first,
    }
    expected = {
        "title": target.title,
        "hostingRepository": "PRIDE",
        "taxon": str(target.taxon_id),
        "pmid": target.pmid,
        "first_announced": target.first_announced,
    }
    changed = {key: (value, observed[key]) for key, value in expected.items() if observed[key] != value}
    if changed:
        raise ValueError(f"{target.accession} metadata contract changed: {changed!r}")

    # Exact set, not presence: an added "Supported" or "Non peer-reviewed" term
    # would contradict what the stored notes say about this deposit.
    summary_terms = {(term.get("accession"), term.get("name")) for term in _terms(summary.get("terms"))}
    if summary_terms != set(target.summary_terms):
        raise ValueError(
            f"{target.accession} dataset-summary terms changed: expected "
            f"{sorted(target.summary_terms)}, got {sorted(summary_terms, key=str)}"
        )

    project_uri = _exactly_one(dataset.get("fullDatasetLinks"), PRIDE_PROJECT_URI, "PRIDE project URI")
    landing = f"{PRIDE_PROJECT}/{target.accession}"
    if project_uri.replace("http://", "https://", 1) != landing:
        raise ValueError(f"{target.accession} PRIDE project URI changed: {project_uri}")

    name, parent = taxon(target.taxon_id)
    if name != target.taxon_name:
        raise ValueError(f"NCBITaxon:{target.taxon_id} is now named {name!r}, not {target.taxon_name!r}")
    if target.record_taxon_id not in {target.taxon_id, parent}:
        raise ValueError(
            f"NCBITaxon:{target.taxon_id} has NCBI parent {parent}, "
            f"not the record taxon {target.record_taxon_id}"
        )
    return {"landing": landing, "taxon_name": name, "parent": parent}


def _term_text(term: tuple[str, str]) -> str:
    return f"{term[0]} '{term[1]}'"


def normalize(target: Target, resolved: dict) -> dict:
    reference = f"PMID:{target.pmid}"
    relation = (
        "" if target.record_taxon_id == target.taxon_id
        else f", the NCBI child of NCBITaxon:{target.record_taxon_id} named by this record"
    )
    terms = " and ".join(_term_text(term) for term in sorted(target.summary_terms))
    partial = " (a partial submission)" if PARTIAL_SUBMISSION in target.summary_terms else ""
    notes = (
        f"Resolved through the ProteomeXchange PROXI dataset endpoint ({PROXI}/{target.accession}): "
        f"hosting repository PRIDE; first announced {target.first_announced}; dataset-summary terms "
        f"{terms}{partial}. Organism NCBITaxon:{target.taxon_id}{relation}; label from NCBI Taxonomy. "
        f"{target.notes} Identifier and landing-page reference only: no raw spectra or search-engine "
        "output is downloaded, and no file URIs, protein tables, repository description or contact "
        "details are stored or redistributed."
    )
    return {
        "accession": target.accession,
        "title": target.short_title,
        "description": target.description,
        "organism": f"NCBITaxon:{target.taxon_id} {resolved['taxon_name']}",
        "dataset_type": "PROTEOMICS",
        "repository": "PRIDE",
        "sample_types": list(target.sample_types),
        "conditions": list(target.conditions),
        "platform": target.platform,
        "url": resolved["landing"],
        "publication": reference,
        "findings": target.findings,
        "evidence": [
            {
                "reference": reference,
                "supports": "SUPPORT",
                "evidence_source": source,
                "snippet": snippet,
                "explanation": explanation,
            }
            for snippet, source, explanation in target.snippets
        ],
        "notes": notes,
    }


def plan(records, targets=TARGETS, fetch=fetch_dataset, taxon=fetch_taxon):
    records_by_id = {record.get("identifier"): (path, record) for path, record in records}
    planned = []
    for target in targets:
        if target.record_id not in records_by_id:
            raise ValueError(f"target record is missing: {target.record_id}")
        path, record = records_by_id[target.record_id]
        # The record must already claim the organism before anything is fetched.
        require_record_taxon(record, f"NCBITaxon:{target.record_taxon_id}")
        value = normalize(target, resolve(target, fetch=fetch, taxon=taxon))
        existing = next(
            (item for item in record.get("datasets") or [] if item.get("url") == value["url"]),
            None,
        )
        action = "unchanged" if existing == value else ("updated" if existing else "added")
        planned.append((path, record, target, value, action))
    return planned


def curation_changes(target: Target, action: str) -> tuple[str, str]:
    """The curation-event action and text for one written dataset reference."""
    verb = "updated" if action == "updated" else "added"
    return (
        "UPDATE_PROTEOMICS_DATASET" if action == "updated" else "ADD_PROTEOMICS_DATASET",
        f"#177: {verb} PRIDE dataset {target.accession} after exact ProteomeXchange PROXI "
        f"resolution (hosting repository PRIDE, title, PMID:{target.pmid}, project URI, first "
        f"announcement {target.first_announced} and exact dataset-summary terms pinned); required "
        f"the record's pre-existing NCBITaxon:{target.record_taxon_id} and NCBI's parent link from "
        f"NCBITaxon:{target.taxon_id}; stored identifiers, links, curator-written summary fields "
        "and verbatim quotations from the CC BY paper, no PRIDE-authored text, and promoted no "
        "identified protein to a component.",
    )


def run(*, apply: bool) -> int:
    planned = plan(load_records())
    changed = [item for item in planned if item[-1] != "unchanged"]
    for path, _record, target, _value, action in planned:
        print(f"{path.relative_to(REPO_ROOT)}\t{target.accession}\t{action}")
    if not changed:
        print("nothing to write")
        return 0
    if not apply:
        print(f"\ndry run: {len(changed)} dataset reference(s) would be written; pass --apply")
        return 0

    for path, record, target, value, action in changed:
        record["datasets"], _ = upsert(record.get("datasets"), "url", value)
        event, changes = curation_changes(target, action)
        record_curation_event(
            record, curator="pride_archive", action=event, llm_assisted=True, changes=changes
        )
        try:
            write_validated_structure(record, path)
        except ValidationFailedError as exc:
            print(exc.summary(), file=sys.stderr)
            return 1
    print(f"wrote {len(changed)} dataset reference(s)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write records (default: dry run).")
    args = parser.parse_args()
    try:
        return run(apply=args.apply)
    except (
        # No AttributeError: payload shapes are type-checked into ValueError, so
        # an AttributeError here is a coding bug and should surface as one (#3106).
        OSError, KeyError, TypeError, ValueError, ET.ParseError, http.client.HTTPException,
    ) as exc:
        print(f"PRIDE Archive import refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
