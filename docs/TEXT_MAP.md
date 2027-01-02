# CellStructureMech text maps

The existing MiniLM / PCA view stays at `pages/embedding-map.html`. Its ONNX refresh, cosine neighbors and `just text-map-check` are independent of the optional BGE-large / PaCMAP view at `pages/text-map/`. The sequence view stays at `pages/sequence-map.html`.

Both text maps use the same description builder. To inspect the complete ordered input without loading weights, run `just text-map-inputs --output .temp/bge/current.jsonl`. An explicit `--limit` or `--record` selects a subset. The cache key combines the encoder profile, identifier and SHA-256 of the exact text. The site uses each current record’s name, category and link at its saved BGE coordinates.

## Checkout and CI

The checkout includes [the CLAW pipeline](../scripts/embedding_pipeline.py).
The renderer and CI use its standard-library validation and staging code.
They need no model weights, inference libraries, external CLAW checkout or
`CLAW_EMBEDDING_PIPELINE` setting. The optional override selects a local
pipeline for refresh. Publication always uses the pinned copy in this checkout.

| Validator provenance | Value |
| --- | --- |
| Source | [CultureBotAI/culturebotai-claw at `644f7e49e310cc127422caeeda0e8e7452e01ce2`](https://github.com/CultureBotAI/culturebotai-claw/blob/644f7e49e310cc127422caeeda0e8e7452e01ce2/src/kg_microbe_governance/artifacts/scripts/embedding_pipeline.py) |
| CLAW path | `src/kg_microbe_governance/artifacts/scripts/embedding_pipeline.py` |
| Local copy | `scripts/embedding_pipeline.py` |
| Upstream SHA-256 | `917f424f33b3c704355a10b6a74274e56adbc1bab5ac044538938202cc7696af` |

The checkout test removes three local changes before checking the upstream digest.

- Long identifiers wrap in search results and in the selected record on phones. [claw #1600](https://github.com/CultureBotAI/culturebotai-claw/issues/1600)
- Changing the search clears the previously selected point and its link. [claw #1601](https://github.com/CultureBotAI/culturebotai-claw/issues/1601)
- On return, the viewer redraws after the browser restores the search. If the page body has focus, the restored search receives it so Tab reaches the first match. [claw #1601](https://github.com/CultureBotAI/culturebotai-claw/issues/1601)

Once these changes ship together upstream, pin the released file directly.

To manage this file through CLAW sync,
register this source and target for the `cellstructuremech` consumer in CLAW’s
`src/kg_microbe_governance/vendored_artifacts.json`. The existing
`scripts/.vendored_canon_ref` pin does not cover this file.

## Local refresh

Use the included pipeline and the paired Python 3.13 environment from the CLAW revision above. The following example assumes a local CLAW checkout in `CLAW_ROOT` and an existing Hugging Face hub cache in `HF_HUB_CACHE`. The locked dependencies and all ten model files must already be available locally.

```sh
artifacts="$CLAW_ROOT/src/kg_microbe_governance/artifacts"
export CLAW_EMBEDDING_RUNTIME="$artifacts/embedding-runtime"
snapshot="$HF_HUB_CACHE/models--BAAI--bge-large-en-v1.5/snapshots/d4aa6901d3a41ba39fb536a557fa166f842b0e09"
just bge-text-map --snapshot "$snapshot" --device mps --work .temp/bge
```

Use `--device cpu` when appropriate. Device changes create a different cache profile. The refresh checks the snapshot contents, runs 64 records twice and requires zero new encodings on the second pass. Inspect the private canary generation under `.temp/bge/canary/bundle/`. Its record destinations resolve from one level below the site root.

After the trial passes, repeat the same command with `--full`. The complete run has a separate cache. It creates an immutable generation under `data/text_map/` and validates the current pointer against the exported records and cached vectors. Keep the private workspace, SQLite databases, weights and model environment out of the published tree.

## Publication

Set `enabled: true` in `conf/text_map.yaml` only with a checked full generation. Run `just text-map-check`, `just render` and `just render-check`. Rendering needs no inference libraries.

The BGE check reports changed descriptions, additions and removals.
Refresh with `just bge-text-map` when fewer than 95% of current identifiers
have a point or when you want revised descriptions to affect positions.
Changed text alone does not block a build. The separate MiniLM checks
still apply.

The saved generation must be complete and pass the pinned encoder,
projection, checksum and viewer checks. When its inputs still match, the
shared pipeline stages the exact original files. Otherwise the site joins
points to current identifiers, drops retired points and leaves additions
unplotted. It renders names and links from the current catalogue while
keeping the coordinates and text hashes from the projection. When the
published files differ, the site manifest records their own coverage and
checksums alongside the original `projection_manifest`. The build checks
every destination and the branch-root size budget.

The renderer builds the entire site in a temporary directory beside the
destination. It checks the finished tree and rechecks the generation pointer
before publication. A default build budgets the staged root `404.html` in
place of the previous copy. It installs that file separately and restores it
if the final pages replacement fails. A custom output leaves the root alone.
For an existing site the renderer exchanges the page directories in one
filesystem operation (`renamex_np` on macOS or `renameat2` on Linux). A failed
asset copy or exchange leaves the previous site in place. If the host lacks
atomic exchange, use a fresh `--out` directory. Both a new destination and
`--check` work without exchange support.

A successful pages rename or exchange commits the new site. If status output or
cleanup fails afterward, the renderer warns on stderr and exits successfully.
A cleanup warning names the remaining build directory. After an exchange,
that directory may still contain files from the previous site.
