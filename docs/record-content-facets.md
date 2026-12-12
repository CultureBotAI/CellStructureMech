# Content in the structure catalogue

The catalogue, GO-grounded list and category pages let readers find structures with or without each of three sections. The signed strip beneath each structure name follows the same order as the filters. Search, category, kind, mapping status and sort combine with these filters. The results can be bookmarked. The initial HTML includes the strip, legend and detail links.

| Content on the detail page | Recorded | Not recorded |
|---|---:|---:|
| Synonyms | 690 | 332 |
| Cross-references | 131 | 891 |
| Hosted image | 52 | 970 |

These counts cover the 1,022 records at `e3dfd6825`. A hosted image is an image displayed on the page from a file in the release. A link to an external image resource alone leaves this cell empty. Each published record was checked for all three sections. A bookmark for a recognized state with zero matches opens an empty result set.

Run `python scripts/adhoc/check_structure_content.py` after generating the site to compare all rows, native records and linked detail sections. Add `--url` with the served catalogue URL to exercise Chrome. The generator verifies the pinned shared files in `src/cellstructuremech/claw_facets`.
