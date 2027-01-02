# Schema guide

`src/cellstructuremech/schema/cellstructuremech.yaml` defines
**CellStructureRecord**, the single tree root. One YAML per record.

The [generated field table](../pages/schema.html#class-CellStructureRecord)
lists each field, its type, whether it is required and how many values it accepts.
Follow the class and enumeration links for nested fields and allowed values.
Run `just render` after a schema change. `just render-check` detects stale pages.

`ComplexParticipant.source_name` preserves a nonprotein participant's source
name without asserting a gene. The Complex Portal adapter assigns `gene_symbol`
only to protein participants; the source-composition table displays both under
the neutral heading "Source name".

`mech_shared.yaml` and `history.yaml` are vendored byte-identically from
culturebotai-claw at the commit in `scripts/.vendored_canon_ref`, and compared
against it by `just vendored-check` in the `vendored-sync` workflow. Do not
edit them here — change them in claw and re-sync.

Regenerate Pydantic classes with `just gen-schema` (output is git-ignored).

`related_records` admits directed pathway relations: `PARTICIPATES_IN`,
`PRODUCED_BY`, `SITE_OF`, and `SUPPORTS_ENZYME_DELIVERY`. The scope note identifies
the relevant organism exemplar and pathway segment. A yeast S288C pathway is
not evidence for an E. coli structure, and enzyme trafficking is not proof that
synthesis occurs inside the trafficking vesicle. `conf/pathwaymech_targets.json`
pins the checked target metadata and original record SHA-256 digests with source
attribution. `just check-pathway-links` verifies the links offline; pass
`--pathwaymech-root /path/to/PathwayMech` to also verify their committed source
objects. Refresh this snapshot deliberately before using a different revision.
