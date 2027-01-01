"""Dataset publications are displayed on the dataset that supplies them."""

from lxml import html


def test_pride_publication_belongs_to_its_dataset(repo_root, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(repo_root / "scripts"))
    from scripts import render_pages

    cited = {"repository": "PRIDE", "title": "First short title", "accession": "PXD000001",
             "url": "https://example.org/first", "publication": "PMID:12345"}
    uncited = {"repository": "PRIDE", "title": "Second short title", "accession": "PXD000002",
               "url": "https://example.org/second", "evidence": [{"reference": "PMID:12345"}]}
    record = {"identifier": "cellstructuremech:fixture", "label": "Fixture", "structure_category": "OTHER",
              "mapping_status": "PROPOSED", "datasets": [cited, uncited]}
    path = repo_root / "data/structures/other/fixture.yaml"
    monkeypatch.setattr(render_pages, "load_records", lambda: [(path, record)])
    render_pages._render(tmp_path, text_map_enabled=False)

    page = html.fromstring((tmp_path / "structures/other/fixture.html").read_bytes())
    rows = page.xpath('//ul[@class="datasets"]/li')
    assert len(rows) == 2
    for row, dataset in zip(rows, [cited, uncited], strict=True):
        assert row.xpath("./a[1]/strong/text()") == [dataset["title"]]
        assert row.xpath("./a[1]/@href") == [dataset["url"]]
        assert row.xpath("./code/text()") == [dataset["accession"]]
    assert "Publication:" in rows[0].text_content()
    assert rows[0].xpath("./a[code='PMID:12345']/@href") == ["https://pubmed.ncbi.nlm.nih.gov/12345"]
    assert "Publication:" not in rows[1].text_content()
    assert rows[1].xpath(".//ul[@class='evidence']//code/text()") == ["PMID:12345"]
