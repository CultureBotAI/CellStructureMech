#!/usr/bin/env python3
"""Render the browsable site under pages/ from data/structures/.

Generated, committed, and served from `main`, matching the sibling Mech
repos. Regenerate with `just render`; `--check` fails when the committed
output is out of step with the corpus.

Usage:
    python scripts/render_pages.py
    python scripts/render_pages.py --out /tmp/site --check
"""

from __future__ import annotations

import argparse
import ctypes
import filecmp
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import defaultdict
from contextlib import suppress
from pathlib import Path
from typing import TextIO
from urllib.parse import quote

from corpus import REPO_ROOT, load_records
from jinja2 import Environment, FileSystemLoader, select_autoescape

from cellstructuremech.claw_facets.facets import verify
from cellstructuremech.content_facets import record_vector, template_context
from cellstructuremech.text_map_site import check_publication_size, prepare_text_map

FACET_ASSETS = REPO_ROOT / "src/cellstructuremech/claw_facets"

TEMPLATES_DIR = REPO_ROOT / "src" / "cellstructuremech" / "templates"
IMAGES_DIR = REPO_ROOT / "data" / "images"
EMBEDDINGS_DIR = REPO_ROOT / "data" / "embeddings"
PAGES_DIR = REPO_ROOT / "pages"
REFERENCES = REPO_ROOT / "data" / "website" / "references.json"

CATEGORY_BLURB = {
    "ENVELOPE": "Membranes, cell wall, S-layer, capsule, outer membrane, periplasm.",
    "APPENDAGE": "Flagella, archaella, pili, fimbriae, stalks, and their motors.",
    "CYTOSKELETON": "MreB, FtsZ, crescentin, ParM and other filament systems.",
    "MICROCOMPARTMENT": "Protein-shelled organelles — carboxysomes, metabolosomes, encapsulins.",
    "INCLUSION": "Storage and buoyancy bodies — PHA granules, polyphosphate, gas vesicles.",
    "MEMBRANE_ORGANELLE": "Lipid-bounded internal compartments — thylakoids, chlorosomes, magnetosomes.",
    "NUCLEOID": "The chromosome-organising structure and its condensation machinery.",
    "RIBONUCLEOPROTEIN": "Ribosome, RNA polymerase holoenzyme, SRP, degradosome.",
    "SECRETION_SYSTEM": "Type I–IX secretion systems and the Sec / Tat translocons.",
    "DIVISION_MACHINERY": "Divisome, Z ring, Min system, elongasome.",
    "ENERGY_COMPLEX": "ATP synthase, respiratory and photosynthetic complexes, nitrogenase.",
    "SPORE": "Endospore layers, exosporium, and spore-specific structures.",
    "OTHER": "Records that fit no other bucket.",
}

PREFIX_URL = {
    "GO": "http://purl.obolibrary.org/obo/GO_",
    "CHEBI": "http://purl.obolibrary.org/obo/CHEBI_",
    "NCBITaxon": "http://purl.obolibrary.org/obo/NCBITaxon_",
    "RO": "http://purl.obolibrary.org/obo/RO_",
    "BFO": "http://purl.obolibrary.org/obo/BFO_",
    "UO": "http://purl.obolibrary.org/obo/UO_",
    "SO": "http://purl.obolibrary.org/obo/SO_",
    "CL": "http://purl.obolibrary.org/obo/CL_",
    "UBERON": "http://purl.obolibrary.org/obo/UBERON_",
    "InterPro": "https://www.ebi.ac.uk/interpro/entry/InterPro/",
    "Pfam": "https://www.ebi.ac.uk/interpro/entry/pfam/",
    "UniProtKB": "https://www.uniprot.org/uniprotkb/",
    "ComplexPortal": "https://www.ebi.ac.uk/complexportal/complex/",
    "RNAcentral": "https://rnacentral.org/rna/",
    "ECO": "http://purl.obolibrary.org/obo/ECO_",
    "PDB": "https://www.rcsb.org/structure/",
    "EMDB": "https://www.ebi.ac.uk/emdb/",
    "EMPIAR": "https://www.ebi.ac.uk/empiar/EMPIAR-",
    "CryoETDataPortal": "https://cryoetdataportal.czscience.com/datasets/",
    "PMID": "https://pubmed.ncbi.nlm.nih.gov/",
    "DOI": "https://doi.org/",
    "METPO": "https://w3id.org/metpo/",
    "uniprot.location": "https://www.uniprot.org/locations/",
}


def curie_url(curie: str) -> str | None:
    if ":" not in curie:
        return None
    prefix, local = curie.split(":", 1)
    if prefix == "MICRO" and re.fullmatch(r"[0-9]{7}", local):
        iri = "http://purl.obolibrary.org/obo/MICRO_" + local
        return "https://www.ebi.ac.uk/ols4/ontologies/micro/classes/" + quote(quote(iri, safe=""), safe="")
    if prefix == "uniprot.location" and not re.fullmatch(r"SL-[0-9]{4}", local):
        return None
    base = PREFIX_URL.get(prefix)
    return f"{base}{local}" if base else None


def page_name(path: Path, records_root: Path) -> str:
    rel = path.relative_to(records_root).with_suffix("")
    return "/".join(rel.parts)


def _exchange_directories(staged: Path, published: Path) -> None:
    """Atomically exchange two nonempty directories, leaving both intact on error."""
    # os.replace cannot replace a nonempty directory. Use the host's exchange
    # operation so a reader never sees a missing or partly copied site.
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(staged), os.fsencode(published)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rename_swap = 0x00000002
        result = libc.renamex_np(old, new, rename_swap)
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        at_fdcwd, rename_exchange = -100, 2
        result = libc.renameat2(at_fdcwd, old, at_fdcwd, new, rename_exchange)
    else:
        raise OSError("atomic directory exchange unavailable; render to a new --out directory")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(published))


def _write_message(stream: TextIO, message: str) -> OSError | ValueError | None:
    """A failed status write cannot undo publication or mask a build error."""
    try:
        print(message, file=stream, flush=True)
    except (OSError, ValueError) as exc:
        # Don't let Python retry a failed buffered flush at shutdown and exit 120.
        if stream is sys.__stdout__ or stream is sys.__stderr__:
            with suppress(OSError, ValueError):
                stream.close()
        return exc
    return None


def render(out_dir: Path, *, replace: bool = False) -> None:
    if out_dir.is_symlink() or REPO_ROOT.resolve().is_relative_to(out_dir.resolve()):
        raise ValueError("unsafe site output directory")
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError("site output must be a directory")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    # Keep the build on the destination filesystem. Own its cleanup explicitly
    # so a failed removal can be reported with the exact directory left behind.
    build = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}-build-", dir=out_dir.parent))
    try:
        staged = build / "site"
        staged.mkdir()
        with prepare_text_map(REPO_ROOT) as ready:
            _render(staged, text_map_enabled=ready is not None)
            if ready is not None:
                ready.stage(staged)

        size = check_publication_size(REPO_ROOT, staged)
        message = f"Publication size including tracked root files: {size:,} bytes"
        if replace:
            message += f"\nrendered site under {out_dir}"
        if ready is not None and ready.pipeline.current_bundle(ready.source).name != ready.expected_bundle:
            raise ValueError("text map generation changed during rendering")

        # The rename or exchange commits the finished site. No checks follow it.
        if replace and out_dir.exists():
            _exchange_directories(staged, out_dir)
        else:
            staged.rename(out_dir)
    finally:
        try:
            shutil.rmtree(build)
        except OSError as exc:
            _write_message(sys.stderr, f"warning: could not remove build directory {build}: {exc}")

    error = _write_message(sys.stdout, message)
    if error is not None:
        installed = f"site installed at {out_dir}, " if replace else ""
        _write_message(sys.stderr, f"warning: {installed}status output failed: {error}")


def _render(out_dir: Path, *, text_map_enabled: bool) -> None:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["curie_url"] = curie_url
    env.globals.update(template_context(), text_map_enabled=text_map_enabled)
    references = json.loads(REFERENCES.read_text(encoding="utf-8"))["references"]
    env.globals["reference_labels"] = {key: item["label"] for key, item in references.items()}
    env.filters["curie_url"] = lambda identifier: (
        references[identifier]["url"] if identifier in references else curie_url(identifier))

    records = load_records()
    records_root = REPO_ROOT / "data" / "structures"
    by_category: dict[str, list[dict]] = defaultdict(list)
    index = []
    timestamps: list[str] = []
    for path, doc in records:
        name = page_name(path, records_root)
        for ev in doc.get("curation_history") or []:
            if ts := ev.get("timestamp"):
                timestamps.append(str(ts))
        entry = {
            "content_vector": record_vector(doc),
            "identifier": doc["identifier"],
            "label": doc["label"],
            "category": doc.get("structure_category"),
            "kind": doc.get("structure_kind"),
            "status": doc.get("mapping_status"),
            "page": f"structures/{name}.html",
            "definition": doc.get("definition", ""),
            "synonyms": " ".join(s["synonym_text"] for s in doc.get("synonyms") or []),
        }
        by_category[entry["category"]].append(entry)
        index.append(entry)

    latest_ts = max(timestamps) if timestamps else "unknown"
    corpus_date = latest_ts.replace("T", " ").replace("Z", " UTC") if "T" in latest_ts else latest_ts
    corpus_digest = hashlib.sha256(
        json.dumps([doc for _, doc in records], sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
    env.globals["local_records"] = {entry["identifier"]: entry for entry in index}
    env.globals["corpus_date"] = corpus_date
    env.globals["corpus_digest"] = corpus_digest
    env.globals["total_records"] = len(index)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".nojekyll").write_text("")
    shutil.copy(TEMPLATES_DIR / "style.css", out_dir / "style.css")
    shutil.copy(TEMPLATES_DIR / "record-browser.js", out_dir / "record-browser.js")
    for asset in ("record-facets.js", "record-facets.css"):
        shutil.copyfile(FACET_ASSETS / asset, out_dir / asset)
    # Vendored byte-identical across all seven Mech sites: reads localStorage
    # "mech-theme", sets data-theme before paint, injects the toggle button.
    shutil.copy(TEMPLATES_DIR / "theme-toggle.js", out_dir / "theme-toggle.js")

    categories = [
        {"name": c, "count": len(v), "blurb": CATEGORY_BLURB.get(c, ""), "page": f"category/{c.lower()}.html"}
        for c, v in sorted(by_category.items())
    ]
    grounded = sum(1 for e in index if str(e["identifier"]).startswith("GO:"))
    (out_dir / "index.html").write_text(
        env.get_template("index.html").render(
            categories=categories, total=len(index), grounded=grounded, root=""
        ),
        encoding="utf-8",
    )
    (out_dir / "browse.html").write_text(
        env.get_template("browse.html").render(records=index, root=""), encoding="utf-8"
    )
    (out_dir / "catalogue-tree.html").write_text(
        env.get_template("catalogue-tree.html").render(root=""), encoding="utf-8"
    )
    grounded_records = [
        entry for entry in index if str(entry["identifier"]).startswith("GO:")
    ]
    (out_dir / "grounded.html").write_text(
        env.get_template("browse.html").render(
            records=grounded_records,
            root="",
            page_title="GO-grounded structures",
            heading="GO-grounded structures",
            lede=(
                f"{len(grounded_records)} structures use an exact Gene Ontology "
                "cellular-component identifier."
            ),
        ),
        encoding="utf-8",
    )
    (out_dir / "index.json").write_text(
        json.dumps(index, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "corpus.json").write_text(
        json.dumps(
            {
                "corpus": "CellStructureMech",
                "record_count": len(records),
                "corpus_updated": corpus_date,
                "corpus_digest": corpus_digest,
                "schema": "https://github.com/CultureBotAI/CellStructureMech/blob/main/src/cellstructuremech/schema/cellstructuremech.yaml",
                "records": [doc for _, doc in records],
            },
            indent=1,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    embedding_map = json.loads((EMBEDDINGS_DIR / "structure_text_map.json").read_text())
    data_dir = out_dir / "data"
    data_dir.mkdir(exist_ok=True)
    for name in ("structure_text_map.json", "structure_text_neighbors.json"):
        shutil.copy(EMBEDDINGS_DIR / name, data_dir / name)
    (out_dir / "embedding-map.html").write_text(
        env.get_template("embedding_map.html").render(
            root="", model=embedding_map["model"]
        ),
        encoding="utf-8",
    )
    seq_map_path = EMBEDDINGS_DIR / "sequence_map.json"
    if seq_map_path.exists():
        seq_map = json.loads(seq_map_path.read_text(encoding="utf-8"))
        shutil.copy(seq_map_path, data_dir / "sequence_map.json")
        (out_dir / "sequence-map.html").write_text(
            env.get_template("sequence_map.html").render(
                root="",
                seq_map=seq_map,
                seq_map_json=json.dumps(seq_map, separators=(",", ":"))
                .replace("<", "\\u003c")
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029"),
            ),
            encoding="utf-8",
        )

    for cat in categories:
        p = out_dir / cat["page"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            env.get_template("category.html").render(
                category=cat, records=by_category[cat["name"]], root="../"
            ),
            encoding="utf-8",
        )

    for path, doc in records:
        name = page_name(path, records_root)
        p = out_dir / "structures" / f"{name}.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        # The page sits at structures/<category>/<slug>.html: the directories
        # below pages/ are structures/ plus every part of `name` except the
        # file itself, i.e. exactly len(parts). Getting this wrong (#21) sent
        # every record page one level too deep for its stylesheet and images.
        depth = len(Path(name).parts)
        # Hosted images are served from data/images/ where they are committed,
        # not copied into the page tree: GitHub Pages publishes the repository
        # root, so one copy is reachable and two were 1.3 MB of duplication
        # (#31). The page sits `depth` levels below pages/, and pages/ is one
        # below the root.
        root = "../" * depth
        img_base = f"{root}../data/images/{path.parent.name}/{path.stem}/"
        p.write_text(
            env.get_template("structure.html").render(
                r=doc, root=root, source_path=str(path.relative_to(REPO_ROOT)),
                img_base=img_base,
            ),
            encoding="utf-8",
        )


def _tree_differs(a: Path, b: Path) -> list[str]:
    diffs: list[str] = []

    def walk(cmp: filecmp.dircmp, prefix: str) -> None:
        diffs.extend(f"{prefix}{n}" for n in cmp.left_only + cmp.right_only + cmp.diff_files)
        for name, sub in cmp.subdirs.items():
            walk(sub, f"{prefix}{name}/")

    walk(filecmp.dircmp(a, b), "")
    return diffs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PAGES_DIR)
    parser.add_argument("--check", action="store_true", help="Render to a temp dir and diff against --out.")
    args = parser.parse_args()
    verify(FACET_ASSETS)

    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            expected = Path(tmp) / "site"
            render(expected)
            if not args.out.exists():
                print(f"{args.out} does not exist; run `just render`", file=sys.stderr)
                return 1
            diffs = _tree_differs(expected, args.out)
        if diffs:
            print(f"pages/ is stale ({len(diffs)} file(s) differ), e.g. {diffs[:5]}; run `just render`",
                  file=sys.stderr)
            return 1
        _write_message(sys.stdout, "pages/ is current")
        return 0

    render(args.out, replace=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as exc:
        print(f"site build refused: {exc}", file=sys.stderr)
        sys.exit(1)
