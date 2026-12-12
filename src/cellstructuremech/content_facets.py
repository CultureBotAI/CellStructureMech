"""Optional content displayed on the structure detail pages."""

from .claw_facets.facets import STATES, Facets

PROFILE = {"version": 1, "features": [
    {"key": "synonyms", "short": "Syn", "label": "Synonyms"},
    {"key": "xrefs", "short": "Xref", "label": "Cross-references"},
    {"key": "image", "short": "Img", "label": "Hosted image"},
]}


def template_context():
    return {
        "facets": Facets(PROFILE),
        "content_profile": PROFILE,
        "content_labels": {name: label for name, _, label in STATES.values()},
    }


def record_vector(record):
    fields = {
        "synonyms": record.get("synonyms"),
        "xrefs": record.get("xrefs"),
        "image": any(image.get("file") for image in record.get("images") or []),
    }
    return "".join("+" if fields[f["key"]] else "-" for f in PROFILE["features"])
