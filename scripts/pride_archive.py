#!/usr/bin/env python3
"""Ingest fixed, curator-reviewed PRIDE Archive proteomics dataset references.

Each target names one exact ProteomeXchange accession. The adapter resolves it
through the ProteomeXchange PROXI dataset endpoint for that accession -- never a
keyword search -- and accepts it only when PRIDE is the hosting repository and
the pinned title, NCBI taxon, PubMed link, PRIDE project URI and
dataset-summary terms are unchanged. PROXI is used rather than the PRIDE v2/v3
project endpoints because both returned HTTP 500 for every request when this
adapter was written (2026-12-01); PROXI is the consortium's own per-accession
API and reports the hosting repository and the PRIDE project URI (#177).

PROXI's ``datasetHistory`` is deliberately not read. On 2026-12-01, about one
in ten identical requests for PXD004473 returned a history belonging to some
other deposit (identifier dates in 2022, announcement in 2025) beside this
deposit's own title and identifiers, so no date taken from it can be trusted.

Organism gate: the deposit's NCBI taxon must be named by the target record, or
be the direct NCBI Taxonomy child of a taxon the record names. The parent is
pinned per target and re-verified at NCBI, and the organism label is NCBI's
scientific name, not the repository's own string.

Identifier and link only (source queue ``use=REFERENCE``): the adapter stores
the accession, title, NCBI organism, repository, landing URL, publication and a
curator-chosen verbatim quotation from the open-access paper. It never requests
dataset files, and never stores file URIs, contact details, protocol prose or
the repository description. Protein identifications are not promoted to
``components``: which identified proteins are coat constituents is the paper's
analysis and a curator's decision. Dry-run is the default; pass ``--apply`` to
write validated records.
"""

from __future__ import annotations

import argparse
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
    submission_term: tuple[str, str]
    short_title: str
    description: str
    sample_types: tuple[str, ...]
    conditions: tuple[str, ...]
    platform: str
    findings: str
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
        submission_term=PARTIAL_SUBMISSION,
        short_title="Spore-coat proteomics under two sporulation conditions",
        description=(
            "Quantitative 14N/15N proteomics of coat isolates from Bacillus subtilis spores "
            "prepared on solid agar versus in liquid defined medium; identifier and "
            "landing-page reference only."
        ),
        sample_types=("endospore coat isolate",),
        conditions=(
            "sporulation on solid Schaeffer's-glucose agar (14N)",
            "sporulation in liquid MOPS-buffered defined medium (15N-labelled)",
        ),
        platform="LC-FT-MS/MS",
        findings=(
            "The associated paper reports that sporulation conditions change endospore coat "
            "protein composition: most identified inner-coat and crust proteins were more "
            "abundant, and most outer-coat proteins less abundant, in spores prepared on "
            "solid agar."
        ),
        # (verbatim quotation, where in the open-access paper, why it bears on the dataset)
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
            "The paper's Methods name wild-type strain PY79; the deposit records the "
            "subspecies. The deposit's identifications are not promoted to record "
            "components: which identified proteins are coat constituents rests on the "
            "paper's analysis and curator review (#177)."
        ),
    ),
)


def _terms(items) -> list[dict]:
    """Flatten PROXI ``[{terms: [...]}, ...]`` or ``[{accession, name, value}]`` lists."""
    flat: list[dict] = []
    for item in items or []:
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


def resolve(target: Target, fetch=fetch_dataset, taxon=fetch_taxon) -> dict:
    """Fetch one exact accession and refuse any drift from the curated contract."""
    dataset = fetch(target.accession)
    if not isinstance(dataset, dict):
        raise ValueError(f"{target.accession}: PROXI response is not an object")
    accession = _exactly_one(dataset.get("identifiers"), PX_ACCESSION, "ProteomeXchange accession")
    if accession != target.accession:
        raise ValueError(f"accession mismatch: asked for {target.accession}, got {accession}")

    summary = dataset.get("datasetSummary") or {}
    observed = {
        "title": dataset.get("title"),
        "hostingRepository": summary.get("hostingRepository"),
        "taxon": _exactly_one(dataset.get("species"), TAXON_ID, "NCBI taxon"),
        "pmid": _exactly_one(dataset.get("publications"), PUBMED_ID, "PubMed identifier"),
    }
    expected = {
        "title": target.title,
        "hostingRepository": "PRIDE",
        "taxon": str(target.taxon_id),
        "pmid": target.pmid,
    }
    changed = {key: (value, observed[key]) for key, value in expected.items() if observed[key] != value}
    if changed:
        raise ValueError(f"{target.accession} metadata contract changed: {changed!r}")

    summary_terms = {(term.get("accession"), term.get("name")) for term in _terms(summary.get("terms"))}
    for term in (PEER_REVIEWED, target.submission_term):
        if term not in summary_terms:
            raise ValueError(f"{target.accession} dataset summary lacks {term[0]} {term[1]!r}")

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


def normalize(target: Target, resolved: dict) -> dict:
    reference = f"PMID:{target.pmid}"
    relation = (
        "" if target.record_taxon_id == target.taxon_id
        else f", the NCBI child of NCBITaxon:{target.record_taxon_id} named by this record"
    )
    notes = (
        f"Resolved through the ProteomeXchange PROXI dataset endpoint ({PROXI}/{target.accession}): "
        f"hosting repository PRIDE; dataset-summary terms "
        f"{PEER_REVIEWED[0]} '{PEER_REVIEWED[1]}' and {target.submission_term[0]} "
        f"'{target.submission_term[1]}' (a partial submission). Organism NCBITaxon:{target.taxon_id}"
        f"{relation}; label from NCBI Taxonomy. {target.notes} Identifier and landing-page reference "
        "only: no raw spectra or search-engine output is downloaded, and no file URIs, protein "
        "tables, repository description or contact details are stored or redistributed."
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

    for path, record, target, value, _action in changed:
        record["datasets"], _ = upsert(record.get("datasets"), "url", value)
        record_curation_event(
            record,
            curator="pride_archive",
            action="ADD_PROTEOMICS_DATASET",
            llm_assisted=True,
            changes=(
                f"#177: added PRIDE dataset {target.accession} after exact ProteomeXchange PROXI "
                f"resolution (hosting repository PRIDE, title, PMID:{target.pmid}, project URI "
                f"and partial-submission term pinned); required the record's "
                f"pre-existing NCBITaxon:{target.record_taxon_id} and NCBI's parent link from "
                f"NCBITaxon:{target.taxon_id}; stored identifiers, links and verbatim paper "
                "quotations only, and promoted no identified protein to a component."
            ),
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
    except (OSError, KeyError, TypeError, ValueError, ET.ParseError) as exc:
        print(f"PRIDE Archive import refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
