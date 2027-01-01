# CellStructureMech text maps

The existing MiniLM / PCA view stays at `pages/embedding-map.html`. Its ONNX refresh, cosine neighbors and `just text-map-check` are independent of the optional BGE-large / PaCMAP view at `pages/text-map/`. The sequence view stays at `pages/sequence-map.html`.

Both text maps use the same description builder. To inspect the complete ordered input without loading weights, run `just text-map-inputs --output .temp/bge/current.jsonl`. An explicit `--limit` or `--record` selects a subset. The cache key combines the encoder profile, identifier and SHA-256 of the exact text. A change to display metadata can require a new map even when the vectors are reusable.

## Local refresh

Use the paired CLAW pipeline and Python 3.13 environment from revision `644f7e49e310`. The following example assumes a local CLAW checkout in `CLAW_ROOT` and an existing Hugging Face hub cache in `HF_HUB_CACHE`. The locked dependencies and all ten model files must already be available locally.

```sh
artifacts="$CLAW_ROOT/src/kg_microbe_governance/artifacts"
export CLAW_EMBEDDING_PIPELINE="$artifacts/scripts/embedding_pipeline.py"
export CLAW_EMBEDDING_RUNTIME="$artifacts/embedding-runtime"
snapshot="$HF_HUB_CACHE/models--BAAI--bge-large-en-v1.5/snapshots/d4aa6901d3a41ba39fb536a557fa166f842b0e09"
just bge-text-map --snapshot "$snapshot" --device mps --work .temp/bge
```

Use `--device cpu` when appropriate. Device changes create a different cache profile. The refresh checks the snapshot contents, runs 64 records twice and requires zero new encodings on the second pass. Inspect the private canary generation under `.temp/bge/canary/bundle/`. Its record destinations resolve from one level below the site root.

After the trial passes, repeat the same command with `--full`. The complete run has a separate cache. It creates an immutable generation under `data/text_map/` and validates the current pointer against the exported records and cached vectors. Keep the private workspace, SQLite databases, weights and model environment out of the published tree.

## Publication

Set `enabled: true` in `conf/text_map.yaml` only with a checked full generation. Keep the pipeline available to the renderer through `CLAW_EMBEDDING_PIPELINE` or its governed consumer location. Run `just text-map-check`, `just render` and `just render-check`. Rendering needs no inference libraries. It validates fresh full-corpus inputs, the approved encoder and projection, the active generation, each record destination and the branch-root publication budget before replacing the site. It copies only the verified HTML, points and manifest into the new route. Leave the switch off when a real generation is unavailable.
