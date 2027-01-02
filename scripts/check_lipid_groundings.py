#!/usr/bin/env python3
"""Report LIPID components grounded to GO in the given records or the whole corpus.

Each finding gives the record, component ID and GO term. Exit 1 on any finding.
"""

import argparse
from pathlib import Path

import yaml

try:
    from corpus import REPO_ROOT, STRUCTURES_DIR
except ImportError:
    from scripts.corpus import REPO_ROOT, STRUCTURES_DIR


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", nargs="*", type=Path)
    paths = parser.parse_args(argv).records or sorted(STRUCTURES_DIR.rglob("*.yaml"))
    if not paths:
        parser.error("no structure records found")
    failed = False
    for path in paths:
        record = yaml.safe_load(path.read_bytes())
        for component in record.get("components") or []:
            grounding = str(component.get("grounding") or "").strip()
            if component.get("component_type") == "LIPID" and grounding.startswith("GO:"):
                name = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
                print(name, component["component_id"], grounding, sep="\t")
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
