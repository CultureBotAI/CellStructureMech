"""Offline tests for the gene-symbol accession route (#183) — no network.

The value of this adapter is entirely in what it refuses to write, so most of
these tests are about declining.
"""

from __future__ import annotations

import json
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import uniprot_genes as G
from tests.adapter_cli import run_cli


def entry(acc, names, taxon, organism="Escherichia coli (strain K12)", locations=(), label="A protein"):
    """A UniProt search result, trimmed to the fields the adapter reads."""
    gene = {"geneName": {"value": names[0]},
            "synonyms": [{"value": n} for n in names[1:]]}
    comments = [{
        "commentType": "SUBCELLULAR LOCATION",
        "subcellularLocations": [
            {"location": {"value": name,
                          "evidences": [{"evidenceCode": "ECO:0000269", "source": "PubMed", "id": p}
                                        for p in pmids]}}
            for name, pmids in locations
        ],
    }] if locations else []
    return {
        "primaryAccession": acc,
        "entryType": "UniProtKB reviewed (Swiss-Prot)",
        "genes": [gene],
        "organism": {"taxonId": taxon, "scientificName": organism},
        "proteinDescription": {"recommendedName": {"fullName": {"value": label}}},
        "comments": comments,
    }


@pytest.fixture
def fake_search(monkeypatch):
    """Route search_gene to a dict keyed by (symbol, taxon)."""
    table: dict[tuple[str, int], list[dict]] = {}
    monkeypatch.setattr(G, "search_gene", lambda s, t: table.get((s, t), []))
    return table


# ------------------------------------------------------------------ reading


def test_gene_names_includes_synonyms():
    """rodA is a synonym of mrdB; a route that only read primary names would
    never match the symbol the record actually declares."""
    assert G.gene_names(entry("P0ABG7", ["mrdB", "rodA"], 83333)) == ["mrdB", "rodA"]


def test_localisations_keeps_only_experimental_pubmed_evidence():
    e = entry("P0A9X4", ["mreB"], 83333, locations=[("Cytoplasm", ["15612918"])])
    e["comments"][0]["subcellularLocations"][0]["location"]["evidences"] += [
        {"evidenceCode": "ECO:0000255", "source": "PubMed", "id": "99999999"},
        {"evidenceCode": "ECO:0000269", "source": "Ensembl", "id": "88888888"},
    ]
    assert G.localisations(e) == [("Cytoplasm", ["15612918"])]


# ------------------------------------------------------------- what it takes


def test_one_exact_reviewed_entry_is_accepted(fake_search):
    fake_search[("mreB", 83333)] = [entry("P0A9X4", ["mreB"], 83333)]
    hit, why = G.resolve_symbol("mreB", [(83333, "E. coli K-12")])
    assert why == "ok"
    assert hit["entry"]["primaryAccession"] == "P0A9X4"
    assert hit["narrowed"] is False


def test_every_declared_symbol_is_resolved_not_only_the_first(fake_search):
    """A component labelled "MreC and MreD" is two proteins; one accession would
    present half of it as the whole (#261)."""
    fake_search[("mreC", 83333)] = [entry("P16926", ["mreC"], 83333)]
    fake_search[("mreD", 83333)] = [entry("P0ABH3", ["mreD"], 83333)]
    hits, _ = G.resolve({"gene_symbols": ["mreC", "mreD"]}, [(83333, "E. coli K-12")])
    assert [h["entry"]["primaryAccession"] for h in hits] == ["P16926", "P0ABH3"]


def test_symbols_are_kept_in_the_order_the_record_lists_them(fake_search):
    """The curator's ordering is the ranking; the adapter does not re-rank it."""
    fake_search[("hdh", 174633)] = [entry("Q1", ["hdh"], 174633)]
    fake_search[("hao", 174633)] = [entry("Q2", ["hao"], 174633)]
    hits, _ = G.resolve({"gene_symbols": ["hdh", "hao"]}, [(174633, "Kuenenia")])
    assert [h["entry"]["primaryAccession"] for h in hits] == ["Q1", "Q2"]


def test_synonyms_of_one_gene_yield_one_example(fake_search):
    """secY and prlA are the same entry, not two examples of it."""
    both = [entry("P0AGA2", ["secY", "prlA"], 83333)]
    fake_search[("secY", 83333)] = both
    fake_search[("prlA", 83333)] = both
    hits, _ = G.resolve({"gene_symbols": ["secY", "prlA"]}, [(83333, "E. coli K-12")])
    assert [h["entry"]["primaryAccession"] for h in hits] == ["P0AGA2"]


def test_an_accession_already_on_the_component_is_not_added_again(fake_search):
    fake_search[("rodA", 83333)] = [entry("P0ABG7", ["mrdB", "rodA"], 83333)]
    component = {"gene_symbols": ["rodA"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:P0ABG7", "gene_symbol": "mrdB"}]}
    hits, _ = G.resolve(component, [(83333, "E. coli K-12")])
    assert hits == []


def test_a_symbol_with_no_example_yet_is_filled_in_beside_an_existing_one(fake_search):
    """magnetosome#mamk_filament carried only MamJ, seeded by the SL route, on a
    component named for MamK. A re-run fills the gap rather than skipping it."""
    fake_search[("mamK", 431944)] = [entry("Q6NE57", ["mamK"], 431944, organism="M. gryphiswaldense")]
    component = {"gene_symbols": ["mamK", "mamJ"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:Q2W8Q7", "gene_symbol": "mamJ"}]}
    hits, _ = G.resolve(component, [(431944, "M. gryphiswaldense")])
    assert [h["entry"]["primaryAccession"] for h in hits] == ["Q6NE57"]


def test_a_taxon_that_is_ambiguous_does_not_disqualify_the_next(fake_search):
    fake_search[("pilA", 287)] = [entry(f"P{i}", ["pilA"], 287) for i in range(5)]
    fake_search[("pilA", 264462)] = [entry("Q9", ["pilA"], 264462, organism="Bdellovibrio")]
    hit, why = G.resolve_symbol("pilA", [(287, "P. aeruginosa"), (264462, "B. bacteriovorus")])
    assert why == "ok"
    assert hit["entry"]["primaryAccession"] == "Q9"


# ------------------------------------------------------------ what it refuses


def test_several_reviewed_entries_for_one_symbol_are_never_chosen_between(fake_search):
    """gene_exact:pilA returns five reviewed pilin alleles in P. aeruginosa. There
    is no honest way to pick one, so the component gets nothing."""
    fake_search[("pilA", 287)] = [entry(f"P{i}", ["pilA"], 287) for i in range(5)]
    hit, why = G.resolve_symbol("pilA", [(287, "P. aeruginosa")])
    assert hit is None
    assert "5 reviewed entries" in why


def test_a_hit_whose_gene_names_do_not_contain_the_symbol_is_rejected(fake_search):
    """The search is trusted to find candidates, never to have understood the
    question: UniProt's matching is looser than an equality test."""
    fake_search[("flgE", 90371)] = [entry("P1", ["flgD"], 90371)]
    hit, why = G.resolve_symbol("flgE", [(90371, "S. Typhimurium")])
    assert hit is None
    assert "none an exact gene match" in why


def test_no_reviewed_entry_is_reported_as_such(fake_search):
    assert G.resolve_symbol("nosuchgene", [(83333, "E. coli K-12")]) == (None, "no reviewed entry")


# -------------------------------------------------------- the taxon tie-break


def test_the_entry_at_the_named_node_wins_over_sub_strain_duplicates(fake_search):
    """rodZ in E. coli K-12 returns the same protein three times, once per
    sequenced sub-strain. The node the record names is the record's own choice."""
    fake_search[("rodZ", 83333)] = [
        entry("P27434", ["rodZ", "yfgA"], 83333),
        entry("C4ZX91", ["rodZ"], 595496),
        entry("B1XAZ1", ["rodZ"], 316385),
    ]
    hit, why = G.resolve_symbol("rodZ", [(83333, "E. coli K-12")])
    assert why == "ok"
    assert hit["entry"]["primaryAccession"] == "P27434"
    assert hit["narrowed"] is True


def test_two_entries_at_the_named_node_are_still_ambiguous(fake_search):
    """The tie-break is 'exactly one at the node', not 'prefer the node'."""
    fake_search[("dupe", 83333)] = [entry("A1", ["dupe"], 83333), entry("A2", ["dupe"], 83333)]
    hit, why = G.resolve_symbol("dupe", [(83333, "E. coli K-12")])
    assert hit is None
    assert "2 reviewed entries" in why


def test_no_entry_at_the_named_node_still_accepts_a_lone_descendant(fake_search):
    fake_search[("pilA", 287)] = [entry("P04739", ["pilA"], 208964, organism="P. aeruginosa PAO1")]
    hit, why = G.resolve_symbol("pilA", [(287, "P. aeruginosa")])
    assert why == "ok"
    assert hit["entry"]["primaryAccession"] == "P04739"


# ------------------------------------------------------------ what it records


def test_the_example_records_the_entrys_own_taxon_not_the_records_node():
    """The record names the species; the reviewed entry often sits on a strain
    below it. Writing the record's node would misstate where the entry is."""
    hit = {"entry": entry("P04739", ["pilA"], 208964,
                          organism="Pseudomonas aeruginosa (strain ATCC 15692 / PAO1)"),
           "symbol": "pilA", "taxon_label": "Pseudomonas aeruginosa", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {}, {"208964": "Pseudomonas aeruginosa PAO1"})
    assert ex["taxon_id"] == "NCBITaxon:208964"


def test_the_taxon_label_is_ncbis_name_not_uniprots_organism_string():
    """The id is an NCBITaxon CURIE, so the label has to be NCBI's. UniProt's
    house string beside it is a pair that does not correspond, and the id/label
    gate skips the prefix so nothing would catch it (#270)."""
    hit = {"entry": entry("P0A9X4", ["mreB"], 83333, organism="Escherichia coli (strain K12)"),
           "symbol": "mreB", "taxon_label": "Escherichia coli K-12", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"})
    assert ex["taxon_label"] == "Escherichia coli K-12"
    assert "Escherichia coli (strain K12)" not in ex["role"]


def test_a_taxon_the_record_names_keeps_the_records_own_label():
    """uniprot_sl.py writes the record's label for a taxon the record names. If
    this route wrote NCBI's current name instead, one id would carry two labels
    in one corpus -- NCBITaxon:1140 as both 'Synechococcus elongatus PCC 7942'
    and 'Synechococcus elongatus PCC 7942 = FACHB-805'."""
    hit = {"entry": entry("Q03511", ["ccmK2"], 1140, organism="Synechococcus elongatus (strain PCC 7942)"),
           "symbol": "ccmK2", "taxon_label": "Synechococcus elongatus PCC 7942", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {},
                         {"1140": "Synechococcus elongatus PCC 7942 = FACHB-805"},
                         {"1140": "Synechococcus elongatus PCC 7942"})
    assert ex["taxon_label"] == "Synechococcus elongatus PCC 7942"


def test_a_strain_node_the_record_does_not_name_takes_ncbis_name():
    hit = {"entry": entry("P04739", ["pilA"], 208964, organism="P. aeruginosa (strain PAO1)"),
           "symbol": "pilA", "taxon_label": "Pseudomonas aeruginosa", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {}, {"208964": "Pseudomonas aeruginosa PAO1"},
                         {"287": "Pseudomonas aeruginosa"})
    assert ex["taxon_label"] == "Pseudomonas aeruginosa PAO1"


def test_a_taxon_ncbi_will_not_name_is_declined():
    """Half a pair is worse than none: without NCBI's name there is nothing
    honest to put beside the id."""
    hit = {"entry": entry("P0A9X4", ["mreB"], 83333), "symbol": "mreB",
           "taxon_label": "Escherichia coli K-12", "narrowed": False}
    assert G.build_example(hit, "2026-09-07", {}, {}) is None


def test_the_note_names_the_location_uniprot_states_not_this_structure():
    """The entry says nothing about the record's structure; a note implying it
    did would be the fabrication this route exists to avoid."""
    hit = {"entry": entry("P0A9X4", ["mreB"], 83333, locations=[("Cytoplasm", ["15612918"])]),
           "symbol": "mreB", "taxon_label": "E. coli K-12", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {"15612918": "Kruse T et al. 2005, ‘T’, Mol Microbiol."},
                         {"83333": "Escherichia coli K-12"})
    note = ex["evidence"][0]["notes"]
    assert ex["evidence"][0]["reference"] == "PMID:15612918"
    assert "'Cytoplasm' localisation of P0A9X4" in note
    assert note.startswith("Kruse T et al. 2005,")


def test_an_entry_with_no_experimental_localisation_cites_only_itself():
    hit = {"entry": entry("I6WZG6", ["enc"], 1773, organism="M. tuberculosis"),
           "symbol": "enc", "taxon_label": "M. tuberculosis", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {}, {"1773": "Mycobacterium tuberculosis"})
    assert ex["evidence"] == [{
        "reference": "https://www.uniprot.org/uniprotkb/I6WZG6",
        "notes": G.entry_note("I6WZG6", "enc", "Mycobacterium tuberculosis"),
    }]
    assert "gene identity only" in ex["evidence"][0]["notes"]
    # the prose names the taxon the same way the label does, not UniProt's string
    assert "M. tuberculosis" not in ex["evidence"][0]["notes"]


def test_the_role_disclaims_membership_in_the_structure():
    hit = {"entry": entry("P0A9X4", ["mreB"], 83333), "symbol": "mreB",
           "taxon_label": "E. coli K-12", "narrowed": False}
    role = G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"})["role"]
    assert "not itself evidence that the protein is part of this structure" in role


def test_the_role_names_both_symbols_when_uniprots_primary_differs():
    """rodA and mrdB are one gene; leaving the two names unexplained reads as a
    mismatch between the record and the entry."""
    hit = {"entry": entry("P0ABG7", ["mrdB", "rodA"], 83333), "symbol": "rodA",
           "taxon_label": "E. coli K-12", "narrowed": False}
    role = G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"})["role"]
    assert "gene rodA, which UniProt lists under the primary name mrdB," in role


def test_evidence_is_deduplicated_and_capped():
    """One paper cited for two locations is one citation, and no entry drowns a
    component in citations."""
    locations = [("Cytoplasm", ["1", "1", "2"]), ("Cell inner membrane", ["1", "3", "4"])]
    hit = {"entry": entry("P1", ["g"], 83333, locations=locations), "symbol": "g",
           "taxon_label": "E. coli K-12", "narrowed": False}
    refs = [e["reference"] for e in
            G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"})["evidence"]]
    assert refs == sorted(set(refs), key=refs.index)
    assert len(refs) <= G.MAX_EVIDENCE


# -------------------------------------------------------------- what it skips


def test_only_protein_components_with_an_unrepresented_symbol_are_candidates():
    doc = {"components": [
        {"component_id": "a", "component_type": "PROTEIN", "gene_symbols": ["x"]},
        {"component_id": "b", "component_type": "PROTEIN", "gene_symbols": ["x"],
         "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "x"}]},
        {"component_id": "c", "component_type": "PROTEIN_COMPLEX", "gene_symbols": ["x"]},
        {"component_id": "d", "component_type": "PROTEIN"},
        {"component_id": "e", "component_type": "PROTEIN", "gene_symbols": ["x", "y"],
         "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "x"}]},
    ]}
    assert [c["component_id"] for c in G.candidates(doc)] == ["a", "e"]


def test_a_record_with_no_canonical_taxon_is_reported_not_guessed_at():
    """Every accession is taxon-paired to a taxon the record itself names; with
    none named there is nothing to pair to."""
    doc = {"components": [{"component_id": "a", "component_type": "PROTEIN",
                           "gene_symbols": ["x"]}]}
    assert G.plan_record(doc, "2026-09-07") == [("a", "no canonical taxon on the record", [])]


# ------------------------------------------------------- status and taxon guards


def test_entry_status_is_read_off_the_entry_not_asserted_from_the_query():
    """The query filters reviewed:true, so this is always REVIEWED today. Reading
    it off the entry is what keeps the field true if the query is ever widened (#262)."""
    reviewed = entry("P1", ["g"], 83333)
    reviewed["entryType"] = "UniProtKB reviewed (Swiss-Prot)"
    assert G.entry_status(reviewed) == "REVIEWED"
    assert G.entry_status({**reviewed, "entryType": "UniProtKB unreviewed (TrEMBL)"}) == "UNREVIEWED"


def test_an_entry_that_does_not_say_whether_it_is_reviewed_is_declined():
    """The query filtered reviewed:true, so a missing entryType is a broken
    contract, not an unreviewed entry. Writing UNREVIEWED would be an assertion
    made from missing data (#271)."""
    assert G.entry_status({}) is None
    e = entry("P1", ["g"], 83333)
    e.pop("entryType", None)
    hit = {"entry": e, "symbol": "g", "taxon_label": "E. coli K-12", "narrowed": False}
    assert G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"}) is None


def test_an_entry_with_no_organism_taxon_is_declined_not_written_as_none():
    """Every accession here is taxon-paired; an entry that cannot be paired is
    declined the way every other shortfall is, rather than writing the literal
    string NCBITaxon:None for the schema to reject (#263)."""
    e = entry("P1", ["g"], 83333)
    e["organism"] = {"scientificName": "Somewhere"}
    hit = {"entry": e, "symbol": "g", "taxon_label": "Somewhere", "narrowed": False}
    assert G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"}) is None


# ------------------------------------------------------------------- gaps
#
# What a seeding run leaves behind is four different questions, not one backlog.


def _doc(components, taxa=(("NCBITaxon:562", "Escherichia coli"),)):
    return {"canonical_examples": [{"taxon_id": t, "taxon_label": lb} for t, lb in taxa],
            "components": list(components)}


@pytest.mark.parametrize("args", [(), ("--gaps",)])
def test_cli_declines_unsupported_symbol_and_queries_the_following_dotted_symbol(
    args, tmp_path, capsys, monkeypatch
):
    valid = "locus.2"
    invalid = "bad:name"
    doc = _doc([{"component_id": "part", "component_type": "PROTEIN", "gene_symbols": [invalid, valid]}])
    doc["identifier"] = "test:structure"
    path = tmp_path / "record.yaml"
    monkeypatch.setattr(G, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(G, "load_records", lambda: [(path, doc)])
    monkeypatch.setattr(G, "CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(G, "_CACHE", {})
    monkeypatch.setattr(G, "_CACHE_DIRTY", False)
    provider = Mock(return_value=json.dumps({"results": [entry("Q12345", [valid], 562)]}).encode())
    monkeypatch.setattr(G, "_get", provider)
    monkeypatch.setattr(G, "pubmed_citations", lambda _ids: {})
    monkeypatch.setattr(G, "ncbi_taxon_names", lambda _ids: {"562": "test taxon"})

    status, out, err = run_cli(G, capsys, *args)
    assert status == 0 and not err
    provider.assert_called_once()
    query = parse_qs(urlsplit(provider.call_args.args[0]).query)["query"]
    assert query == [f"(gene_exact:{valid}) AND (taxonomy_id:562) AND (reviewed:true)"]
    assert invalid in out and "unsupported gene symbol" in out.lower()
    if args:
        assert "part\tUNSUPPORTED_GENE_SYMBOL\t" in out
    assert "Q12345" in out


def test_direct_lookup_declines_unsupported_symbol_before_using_cache_or_provider(monkeypatch):
    provider = Mock(return_value=b'{"results": []}')
    monkeypatch.setattr(G, "_get", provider)
    monkeypatch.setattr(G, "_CACHE", {"bad:name@562": []})
    with pytest.raises(ValueError, match="unsupported gene symbol"):
        G.search_gene("bad:name", 562)
    provider.assert_not_called()


def test_a_component_with_no_gene_symbol_is_its_own_category():
    """No adapter can close this one: there is nothing to resolve. Counting it
    beside the ambiguous ones would suggest more querying might help."""
    doc = _doc([{"component_id": "ssu", "component_type": "PROTEIN",
                 "label": "small-subunit ribosomal proteins"}])
    assert G.gap_report(doc) == [("ssu", G.NO_SYMBOL, "small-subunit ribosomal proteins")]


def test_a_record_with_no_taxon_cannot_pair_anything(fake_search):
    doc = _doc([{"component_id": "a", "component_type": "PROTEIN", "gene_symbols": ["x"]}], taxa=())
    assert G.gap_report(doc) == [("a", G.NO_TAXON, "x")]


def test_an_ambiguous_symbol_names_its_candidates(fake_search):
    """The choice is a curator's, so the report has to say what the choice is
    between -- a bare count sends them back to the API."""
    fake_search[("tatA", 562)] = [entry(a, ["tatA"], t) for a, t in
                                  [("P69428", 83333), ("P69429", 199310), ("P69430", 83334)]]
    doc = _doc([{"component_id": "tata", "component_type": "PROTEIN", "gene_symbols": ["tatA"]}])
    assert G.gap_report(doc) == [("tata", G.AMBIGUOUS, "tatA@562: P69428, P69429, P69430")]


def test_candidates_are_listed_in_a_stable_order(fake_search):
    """The report is read in a diff as often as on a terminal."""
    fake_search[("tatA", 562)] = [entry(a, ["tatA"], 83333) for a in ("P69430", "P69428", "P69429")]
    doc = _doc([{"component_id": "tata", "component_type": "PROTEIN", "gene_symbols": ["tatA"]}])
    assert G.gap_report(doc)[0][2] == "tatA@562: P69428, P69429, P69430"


def test_a_symbol_with_no_entry_anywhere_is_not_reported_as_ambiguous(fake_search):
    doc = _doc([{"component_id": "b", "component_type": "PROTEIN", "gene_symbols": ["gvpA", "gvpC"]}])
    assert G.gap_report(doc) == [("b", G.NO_ENTRY, "gvpA, gvpC")]


def test_a_component_that_already_has_an_accession_is_not_a_gap(fake_search):
    doc = _doc([{"component_id": "a", "component_type": "PROTEIN", "gene_symbols": ["x"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "x"}]}])
    assert G.gap_report(doc) == []


def test_only_protein_components_are_counted(fake_search):
    """PROTEIN_COMPLEX components have no route here at all (#182); counting them
    would inflate this backlog with a different issue's work."""
    doc = _doc([{"component_id": "ring", "component_type": "PROTEIN_COMPLEX", "gene_symbols": ["x"]},
                {"component_id": "lipid", "component_type": "LIPID"}])
    assert G.gap_report(doc) == []


def test_one_ambiguous_symbol_makes_the_component_ambiguous(fake_search):
    """A component whose first symbol finds nothing and whose second is ambiguous
    still has a choice available -- reporting NO_REVIEWED_ENTRY would hide it."""
    fake_search[("rtxB", 562)] = []
    fake_search[("hlyB", 562)] = [entry("P08716", ["hlyB"], 83333), entry("Q46717", ["hlyB"], 83334)]
    doc = _doc([{"component_id": "abc", "component_type": "PROTEIN",
                 "gene_symbols": ["rtxB", "hlyB"]}])
    assert G.gap_report(doc) == [("abc", G.AMBIGUOUS, "hlyB@562: P08716, Q46717")]


def test_every_category_has_a_stated_meaning():
    """The report prints these; a category with no sentence is a category the
    reader has to guess at."""
    assert set(G.GAP_MEANING) == {
        G.NO_TAXON, G.NO_SYMBOL, G.UNSUPPORTED_SYMBOL, G.AMBIGUOUS, G.NO_EXACT, G.NO_ENTRY
    }
    assert all(v and not v.endswith(".") for v in G.GAP_MEANING.values())


def test_a_partly_covered_component_is_still_reported(fake_search):
    """A component named for ten csm genes holding six accessions is not done.
    Reporting only components with zero accessions undercounts the work in the
    one place whose job is to state it (#298)."""
    doc = _doc([{"component_id": "csm", "component_type": "PROTEIN",
                 "gene_symbols": ["csmB", "csmD"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:Q46383", "gene_symbol": "csmB"}]}])
    assert G.gap_report(doc) == [("csm", G.NO_ENTRY, "[1 already] csmD")]


def test_a_fully_covered_component_is_not_reported(fake_search):
    doc = _doc([{"component_id": "a", "component_type": "PROTEIN", "gene_symbols": ["x"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "x"}]}])
    assert G.gap_report(doc) == []


def test_a_synonym_of_an_accession_already_held_is_covered_not_missing(fake_search):
    """secY and prlA are one entry. resolve() drops the second by accession, so
    counting prlA as missing would fill the report with the #266 artefact."""
    both = [entry("P0AGA2", ["secY", "prlA"], 83333)]
    fake_search[("prlA", 562)] = both
    doc = _doc([{"component_id": "secy", "component_type": "PROTEIN",
                 "gene_symbols": ["secY", "prlA"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:P0AGA2", "gene_symbol": "secY"}]}])
    assert G.gap_report(doc) == []


def test_a_symbol_seeding_would_have_taken_is_flagged_as_seedable(fake_search):
    """Only reachable on a corpus --apply has not been run over; saying so beats
    reporting it as an absence."""
    fake_search[("mreB", 562)] = [entry("P0A9X4", ["mreB"], 83333)]
    doc = _doc([{"component_id": "mreb", "component_type": "PROTEIN",
                 "gene_symbols": ["mreB"],
                 "protein_examples": [{"uniprot_id": "UniProtKB:P99999", "gene_symbol": "other"}]}])
    assert G.gap_report(doc) == [("mreb", G.NO_ENTRY, "[1 already] mreB (seedable: P0A9X4)")]


def test_entries_found_but_rejected_by_the_name_recheck_are_their_own_category(fake_search):
    """Finding entries and rejecting them is a different fact from finding
    nothing, and points at a different remedy -- the symbol may be one UniProt
    spells another way (#299)."""
    fake_search[("flgE", 562)] = [entry("P1", ["flgD"], 83333)]
    doc = _doc([{"component_id": "hook", "component_type": "PROTEIN", "gene_symbols": ["flgE"]}])
    assert G.gap_report(doc) == [("hook", G.NO_EXACT, "flgE@562: 1 hit(s)")]


def test_ambiguity_outranks_an_inexact_hit(fake_search):
    """A component with a real choice available should be reported as having one."""
    fake_search[("a", 562)] = [entry("P1", ["other"], 83333)]
    fake_search[("b", 562)] = [entry("P2", ["b"], 83333), entry("P3", ["b"], 83334)]
    doc = _doc([{"component_id": "c", "component_type": "PROTEIN", "gene_symbols": ["a", "b"]}])
    assert G.gap_report(doc) == [("c", G.AMBIGUOUS, "b@562: P2, P3")]


def test_resolve_symbol_stops_at_the_first_taxon_that_answers(fake_search):
    """per_taxon is a generator so the seeding pass does not pay for requests the
    gap report needs and it does not."""
    asked = []
    original = G.search_gene
    G.search_gene = lambda s, t: (asked.append((s, t)), original(s, t))[1]
    try:
        fake_search[("mreB", 83333)] = [entry("P0A9X4", ["mreB"], 83333)]
        G.resolve_symbol("mreB", [(83333, "E. coli K-12"), (562, "E. coli")])
    finally:
        G.search_gene = original
    assert asked == [("mreB", 83333)]


def test_include_complexes_reaches_protein_complex_components_with_symbols(fake_search):
    doc = _doc([
        {"component_id": "ring", "component_type": "PROTEIN_COMPLEX", "gene_symbols": ["fliF"]},
        {"component_id": "hook", "component_type": "PROTEIN", "gene_symbols": ["flgE"]},
        {"component_id": "nucleosome", "component_type": "OTHER", "gene_symbols": ["CSE4"]},
        {"component_id": "scaffold_region", "component_type": "OTHER", "label": "untyped region"},
        {"component_id": "rrna", "component_type": "RNA", "gene_symbols": ["rrs"]},
    ])
    assert [c["component_id"] for c in G.candidates(doc)] == ["hook"]
    assert [c["component_id"] for c in G.candidates(doc, include_complexes=True)] == [
        "ring",
        "hook",
        "nucleosome",
    ]
    assert [
        c["component_id"]
        for c in G.candidates(doc, include_complexes=True, include_non_protein=True)
    ] == ["ring", "hook", "nucleosome", "rrna"]


def test_seed_records_applies_to_other_components_with_gene_symbols_when_include_complexes(
    fake_search, monkeypatch, tmp_path
):
    fake_search[("CSE4", 559292)] = [
        entry("P36012", ["CSE4"], 559292, organism="Saccharomyces cerevisiae S288C", label="Histone H3-like")
    ]
    monkeypatch.setattr(G, "pubmed_citations", lambda pmids: {})
    monkeypatch.setattr(G, "ncbi_taxon_names", lambda tids: {"559292": "Saccharomyces cerevisiae S288C"})
    written_paths = []
    monkeypatch.setattr(G, "_write", lambda d, p: written_paths.append(p))

    doc = {
        "identifier": "GO:0000776",
        "canonical_examples": [
            {"taxon_id": "NCBITaxon:559292", "taxon_label": "Saccharomyces cerevisiae S288C"}
        ],
        "components": [
            {
                "component_id": "centromeric_cse4_nucleosome",
                "component_type": "OTHER",
                "gene_symbols": ["CSE4"],
            }
        ],
    }
    rec_path = tmp_path / "kinetochore.yaml"
    assert G.seed_records([(rec_path, doc)], include_complexes=False, apply=True, today="2026-10-23") == 0
    assert "protein_examples" not in doc["components"][0]

    added = G.seed_records([(rec_path, doc)], include_complexes=True, apply=True, today="2026-10-23")
    assert added == 1
    assert written_paths == [rec_path]
    assert doc["components"][0]["protein_examples"][0]["uniprot_id"] == "UniProtKB:P36012"


def test_causal_graph_report_classifies_gene_or_protein_nodes():
    doc = {
        "components": [
            {"component_id": "covered_comp", "component_type": "PROTEIN", "gene_symbols": ["a"],
             "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "a"}]},
            {"component_id": "partial_comp", "component_type": "PROTEIN", "gene_symbols": ["a", "b"],
             "protein_examples": [{"uniprot_id": "UniProtKB:P1", "gene_symbol": "a"}]},
            {"component_id": "seedable_comp", "component_type": "PROTEIN", "gene_symbols": ["c"]},
            {"component_id": "nosym_comp", "component_type": "PROTEIN", "label": "generic subunit"},
        ],
        "causal_graphs": [{
            "name": "g1",
            "nodes": [
                {"id": "n1", "node_type": "GENE_OR_PROTEIN", "label": "A", "component_ref": "covered_comp"},
                {"id": "n2", "node_type": "GENE_OR_PROTEIN", "label": "AB", "component_ref": "partial_comp"},
                {"id": "n3", "node_type": "GENE_OR_PROTEIN", "label": "C", "component_ref": "seedable_comp"},
                {"id": "n4", "node_type": "GENE_OR_PROTEIN", "label": "D", "component_ref": "nosym_comp"},
                {
                    "id": "n_dangling",
                    "node_type": "GENE_OR_PROTEIN",
                    "label": "Ghost",
                    "component_ref": "no_such_comp",
                },
                {"id": "n5", "node_type": "GENE_OR_PROTEIN", "label": "Ext1", "xrefs": ["UniProtKB:P99999"]},
                {"id": "n6", "node_type": "GENE_OR_PROTEIN", "label": "Ext2"},
                {"id": "n7", "node_type": "BIOLOGICAL_PROCESS", "label": "Proc"},
            ],
        }],
    }
    rows = G.causal_graph_report(doc)
    assert [(nid, cat) for _, nid, cat, _ in rows] == [
        ("n1", G.CG_COVERED),
        ("n2", G.CG_PARTIAL),
        ("n3", G.CG_SEEDABLE),
        ("n4", G.CG_NO_SYMBOL),
        ("n_dangling", G.CG_DANGLING_REF),
        ("n5", G.CG_UNANCHORED_XREF),
        ("n6", G.CG_UNANCHORED),
    ]


def test_verify_records_checks_status_taxon_and_label(monkeypatch, tmp_path):
    monkeypatch.setattr(
        G, "fetch_entries_by_accession",
        lambda accs: {"P0A9X4": entry("P0A9X4", ["mreB"], 83333, organism="Escherichia coli (strain K12)")},
    )
    monkeypatch.setattr(G, "ncbi_taxon_names", lambda tids: {"83333": "Escherichia coli K-12"})
    good_doc = {
        "canonical_examples": [{"taxon_id": "NCBITaxon:83333", "taxon_label": "Escherichia coli K-12"}],
        "components": [{
            "component_id": "mreb",
            "protein_examples": [{
                "uniprot_id": "UniProtKB:P0A9X4",
                "protein_label": "A protein",
                "gene_symbol": "mreB",
                "entry_status": "REVIEWED",
                "taxon_id": "NCBITaxon:83333",
                "taxon_label": "Escherichia coli K-12",
            }],
        }],
    }
    assert G.verify_records([(tmp_path / "good.yaml", good_doc)]) == []

    bad_doc = {
        "canonical_examples": [{"taxon_id": "NCBITaxon:83333", "taxon_label": "Escherichia coli K-12"}],
        "components": [{
            "component_id": "mreb",
            "protein_examples": [{
                "uniprot_id": "UniProtKB:P0A9X4",
                "protein_label": "A protein",
                "gene_symbol": "mreB",
                "entry_status": "REVIEWED",
                "taxon_id": "NCBITaxon:83333",
                "taxon_label": "Escherichia coli (strain K12)",
            }],
        }],
    }
    issues = G.verify_records([(tmp_path / "bad.yaml", bad_doc)])
    assert len(issues) == 1
    assert "taxon_label" in issues[0][3]


def test_verify_records_rejects_unprefixed_curie_secondary_acc_protein_label_and_dangling_ref(
    monkeypatch, tmp_path
):
    merged_entry = entry("P0A9X4", ["mreB"], 83333, label="Rod shape-determining protein MreB")
    merged_entry["secondaryAccessions"] = ["P13519"]
    monkeypatch.setattr(
        G, "fetch_entries_by_accession",
        lambda accs: {"P0A9X4": merged_entry, "P13519": merged_entry},
    )
    monkeypatch.setattr(G, "ncbi_taxon_names", lambda tids: {"83333": "Escherichia coli K-12"})
    doc = {
        "canonical_examples": [{"taxon_id": "NCBITaxon:83333", "taxon_label": "Escherichia coli K-12"}],
        "components": [{
            "component_id": "mreb",
            "protein_examples": [
                {
                    "uniprot_id": "P0A9X4",
                    "protein_label": "Rod shape-determining protein MreB",
                    "gene_symbol": "mreB",
                    "entry_status": "REVIEWED",
                    "taxon_id": "NCBITaxon:83333",
                    "taxon_label": "Escherichia coli K-12",
                },
                {
                    "uniprot_id": "UniProtKB:P13519",
                    "protein_label": "Stale protein label",
                    "gene_symbol": "wrongSym",
                    "entry_status": "REVIEWED",
                    "taxon_id": "NCBITaxon:83333",
                    "taxon_label": "Escherichia coli K-12",
                },
            ],
        }],
        "causal_graphs": [{
            "name": "g1",
            "nodes": [{
                "id": "n1",
                "node_type": "GENE_OR_PROTEIN",
                "label": "MreB",
                "component_ref": "nonexistent_comp",
                "xrefs": ["UniProtKB:P13519"],
            }],
        }],
    }
    issues = G.verify_records([(tmp_path / "doc.yaml", doc)])
    problems = [p for _, _, _, p in issues]
    assert any("must carry the 'UniProtKB:' prefix" in p for p in problems)
    assert sum("secondary accession; superseded by UniProtKB:P0A9X4" in p for p in problems) == 2
    assert any("protein_label is 'Stale protein label'" in p for p in problems)
    assert any("gene_symbol 'wrongSym' not in UniProt gene/locus tokens" in p for p in problems)
    assert any("dangling component_ref 'nonexistent_comp'" in p for p in problems)


def test_gene_names_and_build_example_support_ordered_locus_and_orfs():
    locus_entry = {
        "primaryAccession": "Q9KN58",
        "entryType": "UniProtKB reviewed (Swiss-Prot)",
        "genes": [{"orderedLocusNames": [{"value": "VC_A0107"}], "orfNames": [{"value": "VCA0107"}]}],
        "organism": {"taxonId": 243277, "scientificName": "Vibrio cholerae"},
        "proteinDescription": {"recommendedName": {"fullName": {"value": "T6SS sheath protein VipA"}}},
        "comments": [],
    }
    assert G.gene_names(locus_entry) == ["VC_A0107", "VCA0107"]
    assert G.primary_gene_token(locus_entry) == "VC_A0107"
    hit = {"entry": locus_entry, "symbol": "vipA", "taxon_label": "Vibrio cholerae", "narrowed": False}
    ex = G.build_example(hit, "2026-10-17", {}, {"243277": "Vibrio cholerae O1 biovar El Tor str. N16961"})
    assert ex["gene_symbol"] == "VC_A0107"
    assert "gene vipA, which UniProt lists under the primary name VC_A0107," in ex["role"]
    assert G.missing_symbols({"gene_symbols": ["vipA", "VC_A0107"], "protein_examples": [ex]}) == []


def test_build_example_discloses_when_entry_has_no_gene_tokens():
    geneless_entry = {
        "primaryAccession": "A0ACM8DFF3",
        "entryType": "UniProtKB unreviewed (TrEMBL)",
        "genes": [],
        "organism": {"taxonId": 29292, "scientificName": "Pyrodictium abyssi"},
        "proteinDescription": {"submissionNames": [{"fullName": {"value": "Cannula protein"}}]},
        "comments": [],
    }
    assert G.primary_gene_token(geneless_entry) is None
    hit = {"entry": geneless_entry, "symbol": "canA", "taxon_label": "Pyrodictium abyssi", "narrowed": False}
    ex = G.build_example(hit, "2026-10-17", {}, {"29292": "Pyrodictium abyssi"})
    assert ex["gene_symbol"] == "canA"
    assert "gene canA, which UniProt lists without a gene symbol," in ex["role"]
    assert G.missing_symbols({"gene_symbols": ["canA"], "protein_examples": [ex]}) == []


def test_missing_symbols_recognizes_synonym_recorded_in_role():
    hit = {"entry": entry("P0ABG7", ["mrdB", "rodA"], 83333), "symbol": "rodA",
           "taxon_label": "E. coli K-12", "narrowed": False}
    ex = G.build_example(hit, "2026-09-07", {}, {"83333": "Escherichia coli K-12"})
    comp = {"gene_symbols": ["rodA"], "protein_examples": [ex]}
    assert G.missing_symbols(comp) == []


def test_missing_symbols_recognizes_also_declared_synonyms_and_locus_tags():
    comp = {
        "gene_symbols": ["secY", "prlA"],
        "protein_examples": [{
            "uniprot_id": "UniProtKB:P0AGA2",
            "gene_symbol": "secY",
            "role": (
                "The single reviewed UniProtKB entry for gene secY "
                "(also declared as synonym prlA) in Escherichia coli K-12."
            ),
        }],
    }
    assert G.missing_symbols(comp) == []


