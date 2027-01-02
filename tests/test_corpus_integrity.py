"""Corpus-wide invariants that per-record validation cannot see."""

from __future__ import annotations

import hashlib
from collections import Counter

from cellstructuremech.validation.validator import (
    validate_causal_graphs,
    validate_component_protein_examples,
    validate_curation_history,
    validate_discussion_issue_links,
    validate_hierarchy_relations,
    validate_top_level_pmid_parity,
)
from cellstructuremech.validation.write_validated import validate_structure
from scripts.corpus import record_path


def test_identifiers_are_unique(records):
    dupes = [k for k, v in Counter(d["identifier"] for _, d in records).items() if v > 1]
    assert not dupes, f"duplicate identifiers: {dupes}"


def test_nonprotein_source_participants_do_not_assert_gene_symbols(records):
    bad = []
    for path, doc in records:
        for composition in doc.get("complex_compositions") or []:
            for participant in composition["participants"]:
                if participant["participant_type"] != "protein" and "gene_symbol" in participant:
                    bad.append(f"{path.name}:{composition['composition_id']}:{participant['participant_id']}")
    assert not bad, f"nonprotein names belong in source_name, not gene_symbol: {bad}"


def test_every_record_validates_closed(records):
    bad = {str(p): [e.message[:120] for e in errs] for p, d in records if (errs := validate_structure(d))}
    assert not bad, bad


def test_file_location_matches_category_and_label(records, repo_root):
    """`data/structures/<category>/<slug>.yaml` is derived from the record, so a
    moved or renamed file and its content cannot disagree."""
    wrong = []
    for path, doc in records:
        expected = record_path(
            doc["structure_category"], doc["label"],
            identifier=doc["identifier"], replaces=doc.get("replaces", []),
        )
        if path.resolve() != expected.resolve():
            wrong.append((str(path.relative_to(repo_root)), str(expected.relative_to(repo_root))))
    assert not wrong, f"records not at their derived path: {wrong}"


def test_same_label_successor_preserves_the_original_path():
    old = record_path("MEMBRANE_ORGANELLE", "reservosome")
    new = record_path(
        "MEMBRANE_ORGANELLE", "reservosome",
        identifier="GO:0106123", replaces=["cellstructuremech:reservosome"],
    )
    assert old.name == "reservosome.yaml"
    assert new == old.with_name("reservosome_go_0106123.yaml")


def test_superseded_identifiers_stay_resolvable(records):
    by_id = {d["identifier"]: d for _, d in records}
    for successor in by_id.values():
        for previous in successor.get("replaces", []):
            old = by_id[previous]
            assert old["mapping_status"] == "DEPRECATED"
            assert successor["identifier"] in old["xrefs"]


def test_graph_edges_reference_declared_nodes(records):
    bad = []
    for path, doc in records:
        for g in doc.get("causal_graphs") or []:
            ids = {n["node_id"] for n in g["nodes"]}
            for e in g["edges"]:
                for end in (e["subject"], e["object"]):
                    if end not in ids:
                        bad.append(f"{path.name}:{g['graph_id']}:{end}")
    assert not bad, f"edges referencing undeclared nodes: {bad}"


def test_graph_node_component_refs_resolve(records):
    bad = []
    for path, doc in records:
        comp_ids = {c["component_id"] for c in doc.get("components") or []}
        for g in doc.get("causal_graphs") or []:
            for n in g["nodes"]:
                ref = n.get("component_ref")
                if ref and ref not in comp_ids:
                    bad.append(f"{path.name}:{g['graph_id']}:{n['node_id']}->{ref}")
    assert not bad, f"component_ref pointing at no component: {bad}"


def test_causal_graphs_have_no_isolated_nodes_or_undescribed_edges(records):
    """Every CausalNode participates in at least one directed edge, every
    CausalEdge carries a non-empty mechanistic description, and CausalNode
    grounding/aspect agrees with referenced components and functions (#2408, #2472)."""
    bad = []
    for path, doc in records:
        for err in validate_causal_graphs(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"causal graph completeness violations: {bad}"


def test_discussions_referencing_issues_carry_structured_issue_links(records):
    """Any `#NNN` issue mention in `discussions` prose (`prompt`, `rationale`,
    `resolution_note`) must be backed by a structured GitHub issue URL in
    `discussions[].evidence` (#2410)."""
    bad = []
    for path, doc in records:
        for err in validate_discussion_issue_links(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"discussion prose issue mentions missing structured issue links: {bad}"


def test_component_protein_examples_match_declared_gene_symbols(records):
    """Every `components[].protein_examples[].gene_symbol` must appear in its
    parent component's non-empty `gene_symbols` list or be disclosed as a
    synonym/locus tag in `protein_examples[].role` (#2417, #2472)."""
    bad = []
    for path, doc in records:
        for err in validate_component_protein_examples(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"component protein_examples gene_symbol drift: {bad}"


def test_curated_causal_graph_history_targets_match_record_graphs(records):
    """Every `curation_history` entry with `action: CURATED_CAUSAL_GRAPH` that
    names a target causal-graph slug must match a declared `graph_id` on the
    record (#2428)."""
    bad = []
    for path, doc in records:
        for err in validate_curation_history(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"CURATED_CAUSAL_GRAPH history target mismatch: {bad}"


def test_hierarchy_and_component_relations_are_disjoint(records):
    """`parent_structures` (is-a), `part_of` (parthood), and `has_part` /
    `CONSTITUENT` `components[].grounding` must not share CURIEs on the same
    record (#2457)."""
    bad = []
    for path, doc in records:
        for err in validate_hierarchy_relations(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"hierarchy/parthood/component relation collision: {bad}"


def test_top_level_pmid_evidence_parity(records):
    """When top-level `evidence` cites `PMID:` primary literature references,
    primary `PMID:` references cited in `components`, `taxonomic_distribution`,
    `functions`, or `causal_graphs` must also be present in top-level `evidence`
    or `protein_examples` (#2486)."""
    bad = []
    for path, doc in records:
        for err in validate_top_level_pmid_parity(doc):
            bad.append(f"{path.name}:{err}")
    assert not bad, f"top-level PMID evidence parity violations: {bad}"


def test_local_ids_are_unique_within_record(records):
    bad = []
    for path, doc in records:
        for key, idk in (("components", "component_id"), ("functions", "function_id"),
                         ("causal_graphs", "graph_id"), ("discussions", "discussion_id")):
            ids = [x[idk] for x in doc.get(key) or []]
            if len(ids) != len(set(ids)):
                bad.append(f"{path.name}:{key}")
    assert not bad, f"duplicate local ids: {bad}"


def test_internal_part_links_resolve_or_are_go(records):
    """parent_structures / part_of / has_part either point at another record here or at a GO term
    a future record could adopt. Anything else is a typo."""
    known = {d["identifier"] for _, d in records}
    bad = []
    for path, doc in records:
        for key in ("parent_structures", "part_of", "has_part"):
            for c in doc.get(key) or []:
                if c not in known and not c.startswith("GO:"):
                    bad.append(f"{path.name}:{key}:{c}")
    assert not bad, bad


def test_discussion_anchors_resolve(records):
    """`attaches_to` uses `<section>#<local id>`; the id must exist in that section."""
    bad = []
    for path, doc in records:
        anchors = {
            "components": {c["component_id"] for c in doc.get("components") or []},
            "functions": {f["function_id"] for f in doc.get("functions") or []},
            "causal_graphs": {g["graph_id"] for g in doc.get("causal_graphs") or []},
        }
        for disc in doc.get("discussions") or []:
            for a in disc.get("attaches_to") or []:
                section, _, local = a.partition("#")
                if section in anchors and local not in anchors[section]:
                    bad.append(f"{path.name}:{disc['discussion_id']}:{a}")
    assert not bad, bad


def test_reviewed_records_carry_evidence_and_history(records):
    bad = []
    for path, doc in records:
        if doc.get("mapping_status") == "REVIEWED":
            if not (doc.get("evidence") or doc.get("definition_source")):
                bad.append(f"{path.name}: no evidence")
            if not doc.get("curation_history"):
                bad.append(f"{path.name}: no curation_history")
    assert not bad, bad


HOSTABLE_LICENCES = {"CC0", "PUBLIC_DOMAIN", "CC_BY_3_0", "CC_BY_4_0"}


def test_hosted_images_have_hostable_licences_and_files(records, repo_root):
    """A `file` means we ship a copy, so the licence must allow that and the
    file must exist where the renderer looks for it."""
    bad = []
    for path, doc in records:
        img_dir = repo_root / "data" / "images" / path.parent.name / path.stem
        for im in doc.get("images") or []:
            f = im.get("file")
            if not f:
                continue
            if im["licence"] not in HOSTABLE_LICENCES:
                bad.append(f"{path.name}:{im['image_id']}: hosted under {im['licence']}")
            if not (img_dir / f).is_file():
                bad.append(f"{path.name}:{im['image_id']}: missing {img_dir / f}")
                continue
            digest = hashlib.sha256((img_dir / f).read_bytes()).hexdigest()
            if im.get("file_sha256") != digest:
                bad.append(f"{path.name}:{im['image_id']}: file_sha256 {im.get('file_sha256')} != {digest}")
    assert not bad, bad


def test_image_files_on_disk_are_all_referenced(records, repo_root):
    """No orphan images: every file under data/images/ belongs to a record."""
    referenced = set()
    for path, doc in records:
        for im in doc.get("images") or []:
            if im.get("file"):
                referenced.add(repo_root / "data" / "images" / path.parent.name / path.stem / im["file"])
    images_root = repo_root / "data" / "images"
    on_disk = (
        {p for p in images_root.rglob("*") if p.is_file() and not p.name.startswith(".")}
        if images_root.exists() else set()
    )
    orphans = sorted(str(p.relative_to(repo_root)) for p in on_disk - referenced)
    assert not orphans, f"image files not referenced by any record: {orphans}"


def test_an_imaged_organism_is_a_canonical_example(records):
    """The organism in the picture must be named in `canonical_examples`.

    An image of a taxon the record says nothing about is evidence for nothing,
    which is why the taxon has to appear somewhere. It has to appear *here*
    because the alternative went wrong in practice (#36): satisfying the rule
    from `taxonomic_distribution` produced rows like "E. coli O157:H7 —
    UNIVERSAL", a presence value that is meaningless for one strain and false
    as written. `canonical_examples` means "a reference organism for this
    structure", which is exactly what an imaged strain is, and it carries a
    note and a citation instead of a presence.
    """
    bad = []
    for path, doc in records:
        canonical = {t["taxon_id"] for t in doc.get("canonical_examples") or []}
        distribution = {t["taxon_id"] for t in doc.get("taxonomic_distribution") or []}
        for im in doc.get("images") or []:
            if im["taxon_id"] in canonical:
                continue
            where = " (it is in taxonomic_distribution; move it, with a note)" \
                if im["taxon_id"] in distribution else ""
            bad.append(f"{path.name}:{im['image_id']}:{im['taxon_id']}{where}")
    assert not bad, f"imaged organism not in canonical_examples: {bad}"


def test_associated_machinery_is_never_essential(records):
    """A component that acts on the assembled structure cannot be required for
    that structure to assemble; the two statements contradict each other (#77)."""
    bad = []
    for path, doc in records:
        for c in doc.get("components") or []:
            if c.get("component_role") == "ASSOCIATED_MACHINERY" and c.get("essentiality") == "ESSENTIAL":
                bad.append(f"{path.name}:{c['component_id']}")
    assert not bad, f"ASSOCIATED_MACHINERY components marked ESSENTIAL: {bad}"


# A hosted image is committed once and served from data/images/ (#31), so its
# bytes are the repository's bytes. The cap is deliberately generous — the
# largest today is 792 KB — and exists so a multi-megabyte upload is a decision
# rather than an accident (#26).
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGES_TOTAL_BYTES = 20 * 1024 * 1024


def test_no_hosted_image_exceeds_the_size_cap(records, repo_root):
    oversized = []
    for path, doc in records:
        img_dir = repo_root / "data" / "images" / path.parent.name / path.stem
        for im in doc.get("images") or []:
            if not im.get("file"):
                continue
            size = (img_dir / im["file"]).stat().st_size
            if size > MAX_IMAGE_BYTES:
                oversized.append(f"{path.name}:{im['image_id']} is {size // 1024} KiB")
    assert not oversized, (
        f"hosted image over {MAX_IMAGE_BYTES // 1024} KiB; downscale it or link instead: {oversized}"
    )


def test_the_hosted_image_set_stays_within_budget(repo_root):
    """Per-file caps do not bound the total; a hundred small images is also a
    problem for a repository that is cloned to be used."""
    images_root = repo_root / "data" / "images"
    total = sum(p.stat().st_size for p in images_root.rglob("*")
                if p.is_file() and not p.name.startswith("."))
    assert total <= MAX_IMAGES_TOTAL_BYTES, (
        f"data/images is {total // 1024} KiB, over the {MAX_IMAGES_TOTAL_BYTES // 1024} KiB budget"
    )


def test_no_image_is_stored_twice(repo_root):
    """The renderer used to copy every hosted image into pages/img/, so each was
    committed twice. Images are served from data/images/ now; a reappearing
    copy is the regression (#31)."""
    stray = sorted(str(p.relative_to(repo_root)) for p in (repo_root / "pages").rglob("*")
                   if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"})
    assert not stray, f"image files under pages/ duplicate data/images/: {stray}"
