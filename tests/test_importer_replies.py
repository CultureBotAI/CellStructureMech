"""Offline CLI contracts. Exercise the real transport decoders and intercept every writer."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import sys
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from unittest.mock import Mock

import pytest
from PIL import Image

from cellstructuremech import ingest
from scripts import cell_image_library as cil
from scripts import complex_portal as cp
from scripts import interpro_groundings as ip
from scripts import micro_xrefs as mx
from scripts import pmc_oa as pmc
from scripts import psortdb, subtiwiki
from tests import test_cell_image_library as images
from tests import test_complex_portal as complexes
from tests import test_interpro_groundings as families
from tests import test_micro_xrefs as terms
from tests import test_pmc_oa as articles
from tests import test_psortdb as locations
from tests import test_subtiwiki as genes


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    """Feed one response per request. Good replies must reach the writer exactly once."""

    def invoke(module, responses, *, args=(), record=None, ok=False):
        path = tmp_path / "example.yaml"
        original = json.dumps(record or {"canonical_examples": [{"taxon_id": "NCBITaxon:83333"}]})
        path.write_text(original)
        if hasattr(module, "REPO_ROOT"):
            monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
        if module in (ip, mx):
            monkeypatch.setattr(module, "load_records", lambda: [(path, json.loads(original))])
        else:
            args = [*args, "--record", str(path)]
        writer = Mock()
        image = module in (cil, pmc)
        monkeypatch.setattr(
            module, "write_image_with_validated_record" if image else "write_validated_structure", writer
        )
        event = Mock()
        monkeypatch.setattr(module, "record_curation_event", event)
        replies = iter(responses)

        def open_reply(*args, **kwargs):
            body = next(replies)
            if isinstance(body, Exception):
                stream = Mock()
                stream.read.side_effect = body
                return nullcontext(stream)
            return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())

        monkeypatch.setattr(ingest.urllib.request, "urlopen", open_reply)
        monkeypatch.setattr(sys, "argv", [module.__name__, *args, "--apply"])
        code = module.main()
        out = capsys.readouterr()
        assert code == (0 if ok else 2), out
        assert writer.call_count == event.call_count == int(ok)
        assert path.read_text() == original and list(tmp_path.iterdir()) == [path]
        if ok:
            assert list(replies) == []
        else:
            assert "refused" in out.err and "Traceback" not in out.err

    return invoke


def broken():
    return [http.client.IncompleteRead(b"partial"), b'{"cut":', []]


def malformed(payload, objects, arrays):
    """Corrupt a single nested value, including falsey non-arrays."""
    for path in (*objects, *arrays):
        values = [{}, False, 0, "", "one"] if path in arrays else [[], ["unexpected"]]
        for value in values:
            changed = deepcopy(payload)
            node = changed
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            yield changed


def test_complex_portal(run):
    args = ["--accession", "CPX-4022", "--taxon", "NCBITaxon:83333", "--scope-note", "example"]
    entry = complexes.ENTRY
    run(cp, [entry], args=args, ok=True)
    bad = malformed(
        entry,
        [("participants", 1), ("participants", 0, "identifier"), ("evidenceType",), ("complexAssemblies", 0)],
        [("participants",), ("complexAssemblies",)],
    )
    for response in [*broken(), *bad]:
        run(cp, [response], args=args)


@pytest.mark.parametrize(
    "identifier",
    ["   ", "UniProtKB:", ":P123", "bad prefix:123", "A:B:C", "CPX-", "CPX-A", "ComplexPortal:CPX-"],
)
def test_complex_portal_rejects_incomplete_participant_before_event(run, identifier):
    args = ["--accession", "CPX-4022", "--taxon", "NCBITaxon:83333", "--scope-note", "example"]
    entry = deepcopy(complexes.ENTRY)
    entry["participants"][0]["identifier"] = identifier
    run(cp, [entry], args=args)


def bad_uniprot(data):
    yield from broken()
    yield from malformed(
        data,
        [
            ("organism",),
            ("genes", 0),
            ("genes", 0, "geneName"),
            ("genes", 0, "geneName", "value"),
            ("proteinDescription",),
            ("proteinDescription", "recommendedName"),
            ("proteinDescription", "recommendedName", "fullName"),
            ("proteinDescription", "recommendedName", "fullName", "value"),
        ],
        [("genes",)],
    )
    yield {**data, "genes": [*data["genes"], False]}


def test_subtiwiki(run, monkeypatch):
    target = subtiwiki.Target("example", 1705, "fliF")
    monkeypatch.setattr(subtiwiki, "TARGETS", (target,))
    record = {
        "identifier": subtiwiki.RECORD_ID,
        "components": [{"component_id": "example", "label": "Example"}],
    }
    category = genes.category_payload()
    link = genes.wrapped({"gene_id": target.gene_id, "uniprot": "P23447"})
    protein = locations.uniprot_payload()
    protein["primaryAccession"] = "P23447"
    protein["organism"]["taxonId"] = subtiwiki.TAXON_NUMBER
    protein["genes"][0]["geneName"]["value"] = target.gene_symbol
    run(subtiwiki, [category, link, protein], record=record, ok=True)
    for response in [*broken(), *malformed(category, [("data",), ("data", "genes", 0)], [("data", "genes")])]:
        run(subtiwiki, [response, link, protein], record=record)
    for response in [*broken(), {"code": 200, "isSuccess": True, "data": []}]:
        run(subtiwiki, [category, response, protein], record=record)
    for response in bad_uniprot(protein):
        run(subtiwiki, [category, link, response], record=record)


def test_micro_xrefs(run):
    mapping = mx.MAPPINGS[0]
    record = {"identifier": mapping.record_id, "label": mapping.record_label}
    reply = terms.payload(mapping)
    run(mx, [reply], record=record, ok=True)
    bad = malformed(reply, [("_embedded",), ("_embedded", "terms", 0)], [("_embedded", "terms")])
    for response in [*broken(), *bad]:
        run(mx, [response], record=record)


def test_interpro_groundings(run, monkeypatch):
    review = ip.REVIEWS[0]
    monkeypatch.setattr(ip, "plan_reviews", partial(ip.plan_reviews, reviews=(review,)))
    record = families.record_for(review)
    replies = [families.fetch_for(review)(ip.protein_url(a)) for a in review.scope_accessions]
    run(ip, replies, record=record, ok=True)
    bad = malformed(
        replies[-1],
        [("results", 0), ("results", 0, "metadata"), ("results", 0, "proteins", 0)],
        [("results",), ("results", 0, "proteins")],
    )
    for response in [*broken(), *bad]:
        run(ip, [*replies[:-1], response], record=record)


IMAGE_ARGS = ["--taxon", "NCBITaxon:83333", "--taxon-label", "Test", "--modality", "TEM"]


def test_cell_image_library(run):
    args = ["--accession", "39991", *IMAGE_ARGS]
    jpeg = io.BytesIO()
    Image.new("RGB", (4, 4)).save(jpeg, format="JPEG")
    image = jpeg.getvalue()
    run(cil, [images.HTML, image], args=args, ok=True)
    data = cil.json_ld_datasets(images.HTML)
    script = b'<script type="application/ld+json">'
    bad = malformed(data, [(0, "image"), (0, "image", "url"), (1, "license"), (1, "description")], [])
    for response in [
        http.client.IncompleteRead(b"<"),
        images.HTML + script + b'{"cut":',
        script + b"false</script>",
        images.HTML + script + b"[0]</script>",
        *(script + json.dumps(v).encode() + b"</script>" for v in bad),
    ]:
        run(cil, [response, image], args=args)
    for response in [http.client.IncompleteRead(image[:12]), image[:12]]:
        run(cil, [images.HTML, response], args=args)


@pytest.mark.parametrize("damage", ["missing-end", "bad-data-crc", "bad-end-crc"])
def test_cell_image_library_refuses_broken_png_before_event(run, damage):
    args = ["--accession", "39991", *IMAGE_ARGS]
    html = images.HTML.replace(b".jpg", b".png")
    png = images.raster_bytes("PNG")
    run(cil, [html, png], args=args, ok=True)
    # Pillow writes one IDAT immediately before the 12-byte IEND in this tiny image.
    assert png[37:41] == b"IDAT" and png[-8:-4] == b"IEND"
    if damage == "missing-end":
        png = png[:-12]
    else:
        damaged = bytearray(png)
        damaged[-13 if damage == "bad-data-crc" else -1] ^= 1
        png = bytes(damaged)
    run(cil, [html, png], args=args)


def test_pmc_oa(run):
    args = ["image", "--pmcid", "PMC123", "--version", "2", "--figure", "F1", *IMAGE_ARGS]
    xml, image = articles.XML, articles.IMAGE
    uri = articles.METADATA["xml_url"].split("?")[0]
    data = {**articles.METADATA, "xml_url": uri + "?md5=" + hashlib.md5(xml).hexdigest()}
    run(pmc, [data, xml, image], args=args, ok=True)
    bad = malformed(data, [("xml_url",), ("media_urls", 1), ("doi",), ("is_retracted",)], [("media_urls",)])
    for response in [*broken(), *bad]:
        run(pmc, [response, xml, image], args=args)
    for response in [http.client.IncompleteRead(b"<"), xml[:-10]]:
        run(pmc, [data, response], args=args)
    for response in [http.client.IncompleteRead(b"test"), image[:-2]]:
        run(pmc, [data, xml, response], args=args)


def test_psortdb(run, monkeypatch):
    archive = locations.archive_bytes()
    monkeypatch.setattr(
        psortdb,
        "parse_download",
        partial(
            psortdb.parse_download, expected_sha256=hashlib.sha256(archive).hexdigest(), expected_row_count=1
        ),
    )
    record = locations.record()
    protein, paper = locations.uniprot_payload(), locations.pubmed_payload()
    run(psortdb, [archive, protein, paper], record=record, ok=True)
    for response in [http.client.IncompleteRead(b"bplist"), archive[:-3]]:
        run(psortdb, [response], record=record)
    for response in bad_uniprot(protein):
        run(psortdb, [archive, response, paper], record=record)
    bad = malformed(paper, [("result",), ("result", str(psortdb.TARGET.pmid))], [])
    for response in [*broken(), *bad]:
        run(psortdb, [archive, protein, response], record=record)


def test_pmc_search_rejects_malformed_results(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["pmc_oa", "coverage", "--term", "example"])
    good = {"esearchresult": {"count": "0", "idlist": []}}
    monkeypatch.setattr(pmc, "get_json", lambda url: good)
    assert pmc.main() == 0
    capsys.readouterr()
    bad = malformed(good, [("esearchresult",)], [("esearchresult", "idlist")])
    for reply in [[], *bad, {"esearchresult": {"count": "1", "idlist": [{}]}}]:
        monkeypatch.setattr(pmc, "get_json", Mock(return_value=reply))
        monkeypatch.setattr(pmc, "get_bytes", lambda url: pytest.fail("invalid search led to a request"))
        assert pmc.main() == 2
        assert "refused" in capsys.readouterr().err


def test_micro_invalid_second_reply_discards_entire_plan(monkeypatch, tmp_path):
    first, second = mx.MAPPINGS
    records = [
        (tmp_path / f"{i}.yaml", {"identifier": m.record_id, "label": m.record_label})
        for i, m in enumerate((first, second))
    ]
    monkeypatch.setattr(mx, "load_records", lambda: records)
    monkeypatch.setattr(mx, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["micro_xrefs", "--apply"])
    writer = Mock()
    monkeypatch.setattr(mx, "write_validated_structure", writer)
    replies = [io.BytesIO(json.dumps(terms.payload(first)).encode()), io.BytesIO(b'{"_embedded": []}')]
    monkeypatch.setattr(ingest.urllib.request, "urlopen", Mock(side_effect=replies))
    assert mx.main() == 2
    writer.assert_not_called()
    assert all("xrefs" not in row for _, row in records)


@pytest.mark.parametrize(
    "reply",
    [
        b"<ListBucketResult>",
        b"<html/>",
        b"<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>",
    ],
)
def test_pmc_search_refuses_broken_listing(monkeypatch, capsys, reply):
    monkeypatch.setattr(sys, "argv", ["pmc_oa", "coverage", "--term", "example"])
    monkeypatch.setattr(pmc, "get_json", lambda url: {"esearchresult": {"count": "1", "idlist": ["123"]}})
    monkeypatch.setattr(pmc, "get_bytes", lambda url: reply)
    assert pmc.main() == 2
    output = capsys.readouterr()
    assert "refused" in output.err and not output.out
