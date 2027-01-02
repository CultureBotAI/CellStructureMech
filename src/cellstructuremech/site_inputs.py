"""Strict website input contract. Validate before touching the output tree.

Maps may be unavailable as a whole. Within an artifact only display labels,
owner identities/paths and coordinates can be missing, null or blank. An
absent owner list means no owners. Never coerce a number, boolean or array
into text. Unplaced rows belong to the searchable table, never the plot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, ValidationError


def blank(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def display(value: object) -> object:
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else value


Text = Annotated[str, StringConstraints(pattern=r"\S")]
Display = Annotated[str, BeforeValidator(display)]
Coordinate = Annotated[float | None, BeforeValidator(blank)]


class Shape(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Role(Shape):
    id: Text
    label: Display = ""


class Owner(Shape):
    id: Display = ""
    label: Display = ""
    page: Display = ""
    group: Text
    role: Text
    role_label: Display = ""
    channel: Text


class Protein(Shape):
    id: Display = ""
    label: Display = ""
    organism: Display = ""
    taxon_id: Display = ""
    length: int
    length_bin: Text
    x: Coordinate = None
    y: Coordinate = None
    primary_group: Text
    groups: list[Text]
    primary_role: Text
    primary_role_label: Display = ""
    roles: list[Text]
    channels: list[Text]
    records: list[Owner] = Field(default_factory=list)


class SequenceMap(Shape):
    mech: Text
    model: Text
    revision: Text
    dim: int
    pooling: Text
    window: int
    overlap: int
    method: Text
    prep: Text
    neighbors: int
    seed: int
    n_proteins: int
    n_records: int
    n_mentions: int
    group_label: Display = ""
    groups: list[Text]
    roles: list[Role]
    channels: list[Text]
    length_bins: list[Text]
    proteins: list[Protein]


# Projections cover only the website's reference fields in the larger YAML
# schema. Omitted optional sections stay absent. Do not rewrite scientific data.
class Projection(Shape):
    model_config = ConfigDict(extra="allow")


class Evidence(Shape):
    reference: Display = ""
    label: Display = ""
    evidence_type: Text = ""
    evidence_source: Text = ""
    supports: Text = ""
    explanation: Text = ""
    snippet: Text = ""
    notes: str = ""
    retrieved_on: Text = ""


class Cited(Projection):
    evidence: list[Evidence] = Field(default_factory=list)
    reference: Display = ""


class Graph(Projection):
    edges: list[Cited] = Field(default_factory=list)


def check(path: Path, model: type[Shape], data: object, row: int = 1) -> Shape:
    """Report one-based row numbers, including nested list positions."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        fields = []
        location = error["loc"]
        for part in location:
            if isinstance(part, int):
                if len(fields) == 1 and "[" not in fields[0]:
                    row = part + 1
                fields[-1] += f"[{part + 1}]"
            else:
                fields.append(part)
        # Pin rows are keyed by identifier rather than stored in a list.
        if model is Pins and len(location) > 1 and location[0] == "references":
            row = list(data["references"]).index(location[1]) + 1
        field = ".".join(fields) or "$"
        raise ValueError(f"{path}: row {row}, field {field}: {error['msg']}") from None


def read(path: Path, model: type[Shape]) -> tuple[dict, dict, str]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: row {getattr(exc, 'lineno', 1)}, field $: {exc}") from None
    return check(path, model, data).model_dump(), data, raw


def placed(row: dict) -> bool:
    return row["x"] is not None and row["y"] is not None


def sequence_map(path: Path) -> tuple[dict | None, str]:
    if not path.exists():
        return None, ""
    seq, original, raw = read(path, SequenceMap)
    for role in seq["roles"]:
        role["label"] = role["label"] or role["id"]
    for protein in seq["proteins"]:
        protein["label"] = protein["label"] or protein["id"] or "Unidentified protein"
        protein["primary_role_label"] = protein["primary_role_label"] or protein["primary_role"]
        for owner in protein["records"]:
            owner["label"] = owner["label"] or owner["id"] or "Unnamed structure"
            owner["role_label"] = owner["role_label"] or owner["role"]
    plotted = [protein for protein in seq["proteins"] if placed(protein)]
    seq["n_proteins"] = len(plotted)
    seq["n_records"] = len({owner["id"] for p in plotted for owner in p["records"] if owner["id"]})
    return seq, raw


def checked_records(records):
    for path, doc in records:
        view = check(path, Record, doc).model_dump(exclude_unset=True)
        view["label"] = view.get("label") or view["identifier"]
        if view != doc:
            doc.update(view)
    return records


class Organism(Cited):
    taxon_id: Display = ""
    taxon_label: Display = ""


class ProteinExample(Organism):
    uniprot_id: Display = ""
    protein_label: Display = ""


class Component(Cited):
    grounding: Display = ""
    label: Display = ""
    protein_examples: list[ProteinExample] = []


class Dataset(Cited):
    url: Text = ""
    accession: Display = ""
    publication: Display = ""


class Image(Organism):
    source_url: Text = ""
    licence_url: Text = ""


class Trait(Cited):
    trait_id: Display = ""
    trait_label: Display = ""


class Related(Cited):
    identifier: Display = ""
    label: Display = ""
    corpus: Text
    basis: Text
    relation: Text
    source_version: Text
    target_taxon_id: Display = ""
    scope_note: Text = ""


class Record(Cited):
    identifier: Text
    label: Display = ""
    definition_source: Display = ""
    part_of: list[Text] = []
    has_part: list[Text] = []
    parent_structures: list[Text] = []
    xrefs: list[Text] = []
    related_records: list[Related] = []
    components: list[Component] = []
    canonical_examples: list[Organism] = []
    taxonomic_distribution: list[Organism] = []
    functions: list[Cited] = []
    physical_properties: list[Cited] = []
    discussions: list[Cited] = []
    datasets: list[Dataset] = []
    images: list[Image] = []
    associated_traits: list[Trait] = []
    causal_graphs: list[Graph] = []


class Source(Shape):
    file: Text
    url: Text
    sha256: Text
    retrieved: Text = ""


class Reference(Shape):
    label: Display = ""
    url: Text
    source: Text


class Pins(Shape):
    retrieved: Text
    sources: list[Source]
    uniprot_release: Text
    uniprot_license: Text
    uniprot_attribution: Text
    go_version: Text
    micro_version: Text
    references: dict[Text, Reference]


class Metadata(Shape):
    format_version: int
    source_embeddings: Text
    model: Text
    model_revision: Text
    generator_library: Text
    embedding_dimension: int
    text_projection_version: int


class ProjectionInfo(Shape):
    method: Text
    dimensions: int
    explained_variance_ratio: list[float]
    note: Text


class Structure(Shape):
    identifier: Display = ""
    label: Display = ""


class Point(Structure):
    category: Text
    page: Display = ""
    x: Coordinate = None
    y: Coordinate = None


class TextMap(Metadata):
    projection: ProjectionInfo
    records: list[Point]


class Neighbor(Structure):
    cosine_similarity: float


class Neighbors(Structure):
    neighbors: list[Neighbor]


class NeighborMap(Metadata):
    similarity: Text
    records: list[Neighbors]


def load_references(path):
    data, _, _ = read(path, Pins)
    return data["references"]


@dataclass
class SiteInputs:
    records: list
    references: dict
    text: dict | None
    neighbors: dict
    sequence: dict | None
    sequence_download: str


def load(maps, reference_path, load_records):
    pins = load_references(reference_path)
    sequence, raw = sequence_map(maps / "sequence_map.json")
    text = None
    neighbors = {"records": []}
    path = maps / "structure_text_map.json"
    if path.exists():
        text, _, _ = read(path, TextMap)
        for row in text["records"]:
            row["label"] = row["label"] or row["identifier"] or "Unnamed structure"
    path = maps / "structure_text_neighbors.json"
    if path.exists():
        neighbors, _, _ = read(path, NeighborMap)
        for row in neighbors["records"]:
            for item in [row, *row["neighbors"]]:
                item["label"] = item["label"] or item["identifier"] or "Unnamed structure"
    return SiteInputs(checked_records(load_records()), pins, text, neighbors, sequence, raw)
