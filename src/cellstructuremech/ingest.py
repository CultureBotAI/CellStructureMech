"""Small, source-neutral helpers for curator-controlled ingestion scripts."""

from __future__ import annotations

import hashlib
import io
import json
import re
import ssl
import struct
import urllib.parse
import urllib.request
from pathlib import Path

import truststore
from PIL import Image, ImageSequence

from cellstructuremech.validation.write_validated import (
    ValidationFailedError,
    validate_structure,
    write_validated_structure,
)

USER_AGENT = {
    "User-Agent": (
        "CellStructureMech/0.1 "
        "(https://github.com/CultureBotAI/CellStructureMech; curation bot)"
    )
}
TLS_CONTEXT = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def get_bytes(url: str) -> bytes:
    """Read one public source URL with the repository's identifying User-Agent."""
    request = urllib.request.Request(url, headers=USER_AGENT)
    with urllib.request.urlopen(request, timeout=120, context=TLS_CONTEXT) as response:
        return response.read()


def get_json(url: str) -> dict:
    return json.loads(get_bytes(url))


def json_object(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object, got {type(value).__name__}")
    return value


def json_object_list(value: object, label: str, *, optional: bool = False) -> list[dict]:
    if optional and value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a JSON array, got {type(value).__name__}")
    for index, item in enumerate(value):
        json_object(item, f"{label}[{index}]")
    return value


def json_string_list(value: object, label: str, *, optional: bool = False) -> list[str]:
    if optional and value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} must be a JSON array of strings")
    return value


def uniprot_names(payload: dict) -> tuple[str, str]:
    """Read the primary gene and recommended protein name from a UniProt response."""
    genes = json_object_list(payload.get("genes"), "UniProt genes")
    if not genes:
        raise ValueError("UniProt response has no primary gene")
    primary = json_object(genes[0].get("geneName"), "UniProt geneName").get("value")
    description = json_object(payload.get("proteinDescription"), "UniProt proteinDescription")
    recommended = json_object(description.get("recommendedName"), "UniProt recommendedName")
    label = json_object(recommended.get("fullName"), "UniProt fullName").get("value")
    if not isinstance(primary, str) or not primary.strip():
        raise ValueError("UniProt response has no primary gene name")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("UniProt response has no recommended protein name")
    return primary, label


def post_json(url: str, payload: dict) -> dict:
    """POST JSON to one public API with the repository's standard transport."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**USER_AGENT, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120, context=TLS_CONTEXT) as response:
        return json.loads(response.read())


ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
PUBMED_CACHE = Path(__file__).resolve().parents[2] / "build" / "pubmed_citations.json"
TAXON_NAME_CACHE = Path(__file__).resolve().parents[2] / "build" / "ncbi_taxon_names.json"


def _short_citation(summary: dict) -> str | None:
    """"Author et al. 2007, 'Title', Journal." from one esummary record.

    Enough for a reader to tell three citations on the same accession apart,
    which identical boilerplate does not (#41). Returns None rather than a
    half-citation when the title is missing: a reference the reader cannot
    identify is better left as it was than dressed up.
    """
    # The title is quoted, so it is reproduced exactly. Trimming a trailing stop
    # would rewrite "Synechococcus spp." to "spp" -- the same inexact-quotation
    # defect fetch_snippets --verify exists to catch, one directory away (#158).
    title = (summary.get("title") or "").strip()
    if not title:
        return None

    authors = summary.get("authors") or []
    first = authors[0] if authors else {}
    # esummary gives a consortium under collectivename, not name; reading only
    # name threw the author away for exactly the papers where it identifies the
    # work best (#159).
    collective = (first.get("collectivename") or "").strip()
    who = collective or (first.get("name") or "").strip()
    if who and not collective and len(authors) > 1:
        who += " et al."

    year = (summary.get("pubdate") or "")[:4]
    journal = (summary.get("source") or "").strip()
    lead = " ".join(part for part in (who, year) if part).strip()
    quoted = f"\u2018{title}\u2019"
    tail = f", {journal}" if journal else ""
    citation = f"{lead}, {quoted}{tail}" if lead else f"{quoted}{tail}"
    # The stop terminates the citation, so it turns on how the citation ends, not
    # on how the title does -- the journal usually comes after it.
    return citation if citation.endswith((".", "?", "!")) else citation + "."


def pubmed_citations(pmids: list[str], cache_path: Path | None = None) -> dict[str, str]:
    """Short citations by PMID, batched through esummary and cached on disk.

    Only PMIDs absent from the cache are fetched, so re-running a seeding script
    costs nothing and stays usable offline once warmed.
    """
    cache_path = cache_path or PUBMED_CACHE
    cache: dict[str, str] = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    wanted = [str(p) for p in pmids]
    missing = sorted({p for p in wanted if p not in cache})
    for start in range(0, len(missing), 100):
        batch = missing[start:start + 100]
        payload = get_json(f"{ESUMMARY}?db=pubmed&retmode=json&id={','.join(batch)}")
        result = payload.get("result") or {}
        for pmid in batch:
            citation = _short_citation(result.get(pmid) or {})
            if citation:
                cache[pmid] = citation
    if missing:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {p: cache[p] for p in wanted if p in cache}


def ncbi_taxon_names(taxon_ids: list[str], cache_path: Path | None = None) -> dict[str, str]:
    """NCBI's own scientific name per taxon id, batched through esummary and cached.

    A ``taxon_label`` sits beside an ``NCBITaxon`` id, so the name has to come
    from NCBI. Other sources give the same organism their own house string --
    UniProt calls NCBITaxon:83333 "Escherichia coli (strain K12)" where NCBI
    calls it "Escherichia coli K-12" -- and writing theirs beside NCBI's id
    leaves a pair that does not correspond (#270). ``conf/id_label_targets.yaml``
    skips the prefix, so no gate would catch it.

    Ids that do not resolve are absent from the result rather than guessed at.
    """
    cache_path = cache_path or TAXON_NAME_CACHE
    cache: dict[str, str] = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    wanted = [str(t) for t in taxon_ids]
    missing = sorted({t for t in wanted if t not in cache})
    for start in range(0, len(missing), 100):
        batch = missing[start:start + 100]
        payload = get_json(f"{ESUMMARY}?db=taxonomy&retmode=json&id={','.join(batch)}")
        result = payload.get("result") or {}
        for taxon in batch:
            name = ((result.get(taxon) or {}).get("scientificname") or "").strip()
            if name:
                cache[taxon] = name
    if missing:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {t: cache[t] for t in wanted if t in cache}


def named_taxa(record: dict) -> set[str]:
    """Taxa a record already claims; importers may not silently broaden this set."""
    taxa = {item["taxon_id"] for item in record.get("taxonomic_distribution") or []}
    taxa |= {item["taxon_id"] for item in record.get("canonical_examples") or []}
    return taxa


def require_record_taxon(record: dict, taxon_id: str) -> None:
    if taxon_id not in named_taxa(record):
        raise ValueError(
            f"{taxon_id} is not in the record's taxonomic_distribution or canonical_examples"
        )


def upsert(items: list[dict] | None, key: str, value: dict) -> tuple[list[dict], str]:
    existing = items or []
    action = "updated" if any(item.get(key) == value[key] for item in existing) else "added"
    return [item for item in existing if item.get(key) != value[key]] + [value], action


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def s3_https_url(uri: str) -> tuple[str, str | None]:
    """Convert the PMC dataset's s3:// URL to anonymous HTTPS and return its md5."""
    parsed = urllib.parse.urlsplit(uri)
    if parsed.scheme != "s3" or parsed.netloc != "pmc-oa-opendata":
        raise ValueError(f"unexpected PMC object URI: {uri}")
    query = urllib.parse.parse_qs(parsed.query)
    expected_md5 = query.get("md5", [None])[0]
    quoted_path = urllib.parse.quote(parsed.path.lstrip("/"), safe="/")
    return f"https://pmc-oa-opendata.s3.amazonaws.com/{quoted_path}", expected_md5


def verify_md5(data: bytes, expected: str | None, label: str) -> None:
    if expected is None:
        raise ValueError(f"{label} has no md5 in source metadata")
    actual = hashlib.md5(data).hexdigest()  # noqa: S324 — integrity, not cryptography
    if actual != expected:
        raise ValueError(f"{label} md5 mismatch: got {actual}, source says {expected}")


def _check_jpeg_scans(data: bytes) -> None:
    """Pillow can synthesize pixels even when a scan contains no encoded data."""
    # Skip length-delimited headers (including embedded thumbnails). In scans,
    # stuffed FF bytes and restart markers do not begin a new segment.
    marker = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")
    offset = 2  # SOI
    saw_scan = False
    while match := marker.search(data, offset):
        code = data[match.start() + 1]
        offset = match.end()
        if code == 0xD9:  # EOI
            if saw_scan and not data[offset:].strip(b" \t\r\n"):
                return
            break
        if code == 0x01:  # standalone TEM marker
            continue
        length = struct.unpack_from(">H", data, offset)[0]
        if length < 2:
            break
        offset += length
        if code == 0xDA:  # SOS
            if data[offset:offset + 1] == b"\xff" and not data.startswith(b"\xff\x00", offset):
                raise ValueError("empty JPEG scan")
            saw_scan = True
    raise ValueError("image bytes do not match a complete JPEG file")


def _check_gif_blocks(data: bytes) -> None:
    """Require a real trailer after terminated sub-blocks, not a semicolon in a palette."""
    stream = io.BytesIO(data)

    def read(size: int) -> bytes:
        block = stream.read(size)
        if len(block) != size:
            raise ValueError("incomplete GIF block")
        return block

    def color_table(flags: int) -> None:
        if flags & 0x80:
            read(3 * (2 << (flags & 7)))

    color_table(read(13)[10])  # header and logical screen descriptor
    while True:
        kind = read(1)
        if kind == b";" and stream.tell() == len(data):
            return
        if kind == b",":
            color_table(read(9)[8])  # image descriptor
            read(1)  # LZW minimum code size
        elif kind == b"!":
            read(1)  # extension label
        else:
            raise ValueError("unexpected GIF block")
        while size := read(1)[0]:
            read(size)


def verify_image_format(data: bytes, suffix: str) -> None:
    """Check the container, then decode every frame on a fresh stream."""
    formats = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".gif": "GIF", ".webp": "WEBP"}
    fmt = formats.get(suffix)
    if not fmt:
        raise ValueError(f"unsupported image suffix: {suffix}")
    # Pixel decoding can succeed without the trailer. PNG verify checks chunk
    # CRCs only up to IEND, so require the entire zero-length end chunk too.
    if (fmt == "PNG" and not data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")) or (
        fmt == "WEBP" and int.from_bytes(data[4:8], "little") + 8 != len(data)
    ):
        raise ValueError(f"image bytes do not match a complete {suffix} file")
    try:
        with Image.open(io.BytesIO(data), formats=[fmt]) as image:
            image.verify()
        if fmt == "JPEG":
            _check_jpeg_scans(data)
        elif fmt == "GIF":
            _check_gif_blocks(data)
        with Image.open(io.BytesIO(data), formats=[fmt]) as image:
            for frame in ImageSequence.Iterator(image):
                frame.load()
    except (OSError, SyntaxError, EOFError, IndexError, struct.error, Image.DecompressionBombError) as exc:
        raise ValueError(f"image bytes do not match a readable {suffix} file") from exc


def image_destination(record_path: Path, filename: str, repo_root: Path) -> Path:
    if Path(filename).name != filename or not re.fullmatch(
        r"[a-z0-9][a-z0-9._-]*", filename
    ):
        raise ValueError(f"image filename must be a safe lowercase leaf name: {filename!r}")
    return repo_root / "data" / "images" / record_path.parent.name / record_path.stem / filename


def write_image_with_validated_record(
    record: dict,
    record_path: Path,
    filename: str,
    image_bytes: bytes,
    repo_root: Path,
) -> Path:
    """Validate the complete mutation before writing either record artifact."""
    errors = validate_structure(record)
    if errors:
        raise ValidationFailedError(record_path, errors)
    destination = image_destination(record_path, filename, repo_root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(image_bytes)
    write_validated_structure(record, record_path)
    return destination
