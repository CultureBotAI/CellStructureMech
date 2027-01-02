"""The site must reject malformed inputs before touching the published tree."""

import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from scripts import render_pages as site


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    # These short input fixtures have no full-corpus BGE generation.
    monkeypatch.setattr(site, "prepare_text_map", lambda root: nullcontext(None))
    root = site.REPO_ROOT
    maps = tmp_path / "data/embeddings"
    maps.mkdir(parents=True)
    for name in ("structure_text_map", "structure_text_neighbors", "sequence_map"):
        file = name + ".json"
        data = json.loads((root / "data/embeddings" / file).read_text())
        key = next(k for k in ("points", "records", "proteins") if k in data)
        data[key] = data[key][:3]
        for count in ("n", "record_count", "n_proteins"):
            if count in data:
                data[count] = 3
        (maps / file).write_text(json.dumps(data))
    monkeypatch.setattr(site, "load_records", lambda: [])
    monkeypatch.setattr(site, "EMBEDDINGS_DIR", maps)
    pins = json.loads(site.REFERENCES.read_text())
    pins["references"] = {"example:1": {"url": "https://example.org", "label": "Pinned", "source": "fixture"}}
    target = tmp_path / "references.json"
    target.write_text(json.dumps(pins))
    monkeypatch.setattr(site, "REFERENCES", target)
    return maps


def refused(tmp_path, file, field):
    out = tmp_path / "pages"
    out.mkdir()
    marker = out / "previous.html"
    marker.write_text("unchanged")
    with pytest.raises(ValueError) as error:
        site.render(out, replace=True)
    message = str(error.value)
    assert file in message and "row" in message and field in message, message
    assert list(out.iterdir()) == [marker] and marker.read_text() == "unchanged"


@pytest.mark.parametrize(
    "name,location,value",
    [
        ("sequence_map", ("proteins", 1, "records"), 1),
        ("sequence_map", ("proteins", 1, "groups"), "Other"),
        ("sequence_map", ("proteins", 1, "roles"), {"one": "Other"}),
        ("sequence_map", ("proteins", 1, "records", 0, "id"), []),
        ("sequence_map", ("proteins", 1, "x"), True),
        ("sequence_map", ("proteins", 1, "y"), float("inf")),
        ("sequence_map", ("proteins", 1, "length"), "123"),
        ("sequence_map", ("groups", 0), None),
        ("sequence_map", ("proteins", 1), None),
        ("sequence_map", ("proteins", 1, "records", 0, "page"), 12),
        ("sequence_map", ("proteins", 1, "label"), []),
        ("sequence_map", ("roles", 0), None),
        ("sequence_map", ("method",), "  "),
        ("structure_text_map", ("records", 1, "category"), []),
        ("structure_text_map", ("projection", "dimensions"), True),
        ("structure_text_neighbors", ("records", 1, "neighbors"), 1),
        ("structure_text_neighbors", ("records", 1, "neighbors", 0, "cosine_similarity"), ""),
        ("references", ("references",), []),
        ("references", ("references", "example:1"), None),
        ("references", ("references", "example:1", "url"), 7),
        ("references", ("references", "example:1", "source"), " "),
    ],
)
def test_bad_map_or_pin_leaves_previous_site_intact(inputs, tmp_path, name, location, value):
    path = (tmp_path if name == "references" else inputs) / (name + ".json")
    data = json.loads(path.read_text())
    row = data
    for key in location[:-1]:
        row = row[key]
    row[location[-1]] = value
    path.write_text(json.dumps(data))
    refused(tmp_path, path.name, next(k for k in reversed(location) if isinstance(k, str)))


@pytest.mark.parametrize(
    "change,field",
    [
        ({"part_of": [["thing:1"]]}, "part_of"),
        ({"evidence": [{"reference": ["bad"]}]}, "reference"),
        ({"has_part": "thing:1"}, "has_part"),
        ({"datasets": [{"publication": 1}]}, "publication"),
        ({"images": [{"reference": []}]}, "reference"),
    ],
)
def test_bad_reference_identifies_source(inputs, tmp_path, monkeypatch, change, field):
    doc = {"identifier": "test:1", "label": "Example", **change}
    monkeypatch.setattr(site, "load_records", lambda: [(Path("fixture.yaml"), doc)])
    refused(tmp_path, "fixture.yaml", field)


def test_one_read_and_only_documented_gaps(inputs, monkeypatch):
    path = inputs / "sequence_map.json"
    data = json.loads(path.read_text())
    first, second, third = data["proteins"]
    del first["x"]
    second.update(y="  ", label=" ", records=[])
    third.update(id=None, label="Named protein")
    third["records"][0].update(id=" ", label="Named owner")
    path.write_text(json.dumps(data))
    seen = []
    original = Path.open

    def watch(p, *args, **kwargs):
        if p.parent == inputs or p.name in {"references.json"}:
            seen.append(p.name)
        return original(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", watch)
    loaded = site.load_site_inputs()
    assert len(seen) == len(set(seen)) == 4
    a, b, c = loaded.sequence["proteins"]
    assert a["x"] is None and b["y"] is None
    assert loaded.sequence["n_proteins"] == 1
    assert loaded.sequence["n_records"] == len({r["id"] for r in c["records"] if r["id"]})
    assert b["label"] == b["id"] and not c["id"]
    assert not c["records"][0]["id"] and c["records"][0]["label"] == "Named owner"


def test_encoded_domain_is_checked_on_every_link_route():
    bad = "https://xn--a.example/path"
    assert site.curie_url(bad) is None
    assert site.curie_url("url:" + bad) is None
    assert "<a " not in str(site.autolink(bad))
    assert site.curie_url("https://example.org../") is None
    good = "https://xn--bcher-kva.example/path"
    assert site.curie_url(good) == good
    env = site.template_environment({"example:1": {"url": bad, "label": "Pinned"}})
    html = env.from_string('{{ "example:1" | term_link("   ") }}').render()
    assert "<a " not in html and "Pinned" in html


def test_missing_required_field_reports_its_row_before_render(inputs, tmp_path):
    path = inputs / "sequence_map.json"
    data = json.loads(path.read_text())
    del data["proteins"][2]["groups"]
    path.write_text(json.dumps(data))
    refused(tmp_path, path.name, "row 3, field proteins[3].groups")


def test_keyed_reference_names_key_and_row(inputs, tmp_path):
    pins = json.loads(site.REFERENCES.read_text())
    pins["references"]["other:2"] = {"url": [], "source": "test"}
    site.REFERENCES.write_text(json.dumps(pins))
    refused(tmp_path, "references.json", "row 2, field references.other:2.url")


def test_record_footer_is_local_and_collection_stamp_tracks_edits(tmp_path, monkeypatch):
    records = [
        (site.REPO_ROOT / f"data/structures/other/{name}.yaml", {
            "identifier": f"example:{name}", "label": name, "structure_category": "OTHER",
            "mapping_status": "PROPOSED", "curation_history": [{"timestamp": "2026-01-01T00:00:00Z"}],
        })
        for name in ("first", "second")
    ]
    monkeypatch.setattr(site, "load_records", lambda: records)
    monkeypatch.setattr(site, "EMBEDDINGS_DIR", tmp_path)

    def render():
        site._render(tmp_path, text_map_enabled=False)
        first = (tmp_path / "structures/other/first.html").read_text().split("<footer>")[1]
        second = (tmp_path / "structures/other/second.html").read_bytes()
        index = (tmp_path / "index.html").read_text().split("<footer>")[1]
        return first, second, index

    first, second, index = render()
    records[0][1]["definition"] = "Revised description"
    records[0][1]["curation_history"].insert(0, {"timestamp": "2026-02-03T00:00:00Z"})
    edited, unchanged, updated = render()
    assert unchanged == second
    assert "corpus as of" not in edited and "digest" not in edited
    assert "2026-01-01" in first and "2026-02-03" in edited
    assert "2026-02-03" in updated and "2 records" in updated
    assert index.split("digest ")[1].split(",")[0] != updated.split("digest ")[1].split(",")[0]
