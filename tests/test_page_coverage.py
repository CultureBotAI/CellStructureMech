"""Every claim-bearing section of a record must reach its published page.

`protein_examples` held 31 accessions, taxa, roles and PubMed citations that the
site never rendered (#157). Validation passed, `just render` passed, the
drift check passed — nothing compared what a record *holds* against what its
page *shows*, so the omission was invisible to every gate.

Most probes look for the content anywhere on the page. For a replacement,
a reader starting on the old page also needs a link to the new record.
"""

from __future__ import annotations

import html
import re
from functools import cache
from pathlib import Path

import pytest

from scripts.corpus import REPO_ROOT, load_records

PAGES = REPO_ROOT / "pages" / "structures"

# Section -> a probe that must appear on the page of any record carrying it.
# The probe is a value out of the record, not a template string, so a section
# rendered under any heading passes and a section not rendered at all fails.
PROBES = {
    "components": lambda r: [c["label"] for c in r["components"]],
    "protein_examples": lambda r: [p["uniprot_id"].split(":")[-1]
                                   for c in r.get("components") or []
                                   for p in c.get("protein_examples") or []],
    "functions": lambda r: [f.get("label") or f.get("function_id") for f in r["functions"]],
    "taxonomic_distribution": lambda r: [t["taxon_label"] for t in r["taxonomic_distribution"]],
    "canonical_examples": lambda r: [t["taxon_label"] for t in r["canonical_examples"]],
    "associated_traits": lambda r: [t["trait_id"] for t in r["associated_traits"]],
    "related_records": lambda r: [value for link in r["related_records"]
                                  for value in (link["identifier"], link["scope_note"],
                                                link["relation"], link["source_version"])],
    "physical_properties": lambda r: [p["value"] for p in r["physical_properties"]],
    # A quotation that never reaches the page is evidence no reader can weigh --
    # the same omission as #157, one level deeper, which the label probes miss
    # because the label renders while its evidence does not.
    "snippets": lambda r: [e["snippet"][:60] for e in _every_evidence(r) if e.get("snippet")],
    "images": lambda r: [i.get("caption") or i.get("image_id") for i in r["images"]],
    "complex_compositions": lambda r: [c["source_accession"] for c in r["complex_compositions"]]
    + [p["source_name"] for c in r["complex_compositions"] for p in c["participants"]
       if p.get("source_name")],
    "datasets": lambda r: [d.get("accession") or d.get("dataset_id") for d in r["datasets"]],
    # The page shows the prompt, not the id; the probe must name what a reader sees.
    "discussions": lambda r: [d["prompt"] for d in r["discussions"]],
}


@cache
def _records():
    """Parsed once; the parametrised tests would otherwise re-read the corpus
    eleven times and add five seconds to `just qc`."""
    return load_records()


def _every_evidence(node) -> list:
    """Every evidence entry at any depth, so a new parent cannot be forgotten."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "evidence" and isinstance(value, list):
                found += [e for e in value if isinstance(e, dict)]
            else:
                found += _every_evidence(value)
    elif isinstance(node, list):
        for item in node:
            found += _every_evidence(item)
    return found


@cache
def _page_text(path: Path) -> str:
    page = PAGES / path.parent.name / (path.stem + ".html")
    assert page.exists(), f"no rendered page for {path.name}"
    # Unescape first: a prompt containing an apostrophe reaches the page as
    # &#39; and would look absent to a naive substring test.
    markup = page.read_text(encoding="utf-8")
    # The text a reader sees as well: a reference token inside record prose is
    # rendered as a link, which splits the prose with markup.
    visible = re.sub(r"<[^>]+>", "", markup)
    return re.sub(r"\s+", " ", html.unescape(markup + "\n" + visible))


@pytest.mark.parametrize("section", sorted(PROBES))
def test_every_populated_section_reaches_the_page(section):
    missing = []
    for path, record in _records():
        if section in ("protein_examples", "snippets"):
            values = PROBES[section](record)
        elif not record.get(section):
            continue
        else:
            values = PROBES[section](record)
        if not values:
            continue
        text = _page_text(path)
        for value in values:
            if value and str(value) not in text:
                missing.append(f"{path.name}: {section} value {value!r} is absent from the page")
    assert not missing, "record content that no reader can see:\n  " + "\n  ".join(missing[:12])


def test_old_pages_link_to_their_successors():
    pages = {r["identifier"]: PAGES / p.parent.name / f"{p.stem}.html" for p, r in _records()}
    for _, record in _records():
        for old in record.get("replaces") or []:
            new = record["identifier"]
            assert pages[new].is_file()
            href = "../../" + pages[new].relative_to(PAGES.parent).as_posix()
            markup = pages[old].read_text(encoding="utf-8")
            xrefs = markup.partition("<strong>Xrefs:</strong>")[2].partition("</p>")[0]
            assert f'<a href="{href}"><code>{new}</code></a>' in xrefs, f"{old} → {new}"


def test_the_probe_set_covers_every_list_section_the_schema_defines():
    """A new section added to the schema must be added here too, or it could go
    unrendered exactly the way protein_examples did."""
    covered = set(PROBES) | {
        "replaces",  # Checked from the old page in test_old_pages_link_to_their_successors.
        # Rendered as prose or metadata rather than as a listed section.
        "identifier", "label", "definition", "definition_source", "structure_category",
        "structure_kind", "mapping_status", "synonyms", "xrefs", "parent_structures",
        "part_of", "has_part", "curation_history", "causal_graphs", "grounding_status", "notes",
        "evidence", "external_links", "size_range", "abbreviations",
    }
    seen = {key for _, record in _records() for key in record}
    assert not (seen - covered), (
        f"record fields with no page-coverage probe: {sorted(seen - covered)}"
    )
