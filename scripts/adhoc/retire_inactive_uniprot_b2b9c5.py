#!/usr/bin/env python3
"""Retire the deleted UniProtKB B2B9C5 protein example from the ciliary pocket collar.

Purpose:  The corpus identifier-liveness gate on main fails on exactly one
          identifier, UniProtKB B2B9C5, a protein example on the ``bilbo1``
          component of ``data/structures/cytoskeleton/ciliary_pocket_collar.yaml``.
          UniProt now reports that accession as Inactive (DELETED, "Deleted from
          sequence source (ENSEMBL)"). Its UniParc sequence record lists the
          active TrEMBL entry Q382W6 for the identical sequence, and Q382W6 is
          already the first protein example on the same component. Removing the
          dead example therefore loses no sequence and guesses no replacement.
          This script re-verifies both facts live before it changes anything,
          then writes through the guarded writer with a curation event.
Inputs:   The record above; anonymous UniProt REST calls
          (https://rest.uniprot.org/uniprotkb/B2B9C5.json and
          https://rest.uniprot.org/uniparc/<UPI>/databases). No credentials.
Outputs:  Dry run (default): prints the evidence and the planned change.
          --apply: rewrites the record via write_validated_structure, appending
          one CurationEvent (llm_assisted). --receipt PATH: writes the fetched
          evidence as JSON (keep receipts outside the repository's build/).
Issue/PR: CultureBotAI/CellStructureMech#3080 (item 1); branch
          fix/identifier-liveness-20261201T0435Z.
Date:     2026-12-01

Usage:
    uv run python scripts/adhoc/retire_inactive_uniprot_b2b9c5.py
    uv run python scripts/adhoc/retire_inactive_uniprot_b2b9c5.py --apply --receipt <path>
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

from cellstructuremech.curate.curation_event import record_curation_event
from cellstructuremech.validation.write_validated import write_validated_structure

REPO_ROOT = Path(__file__).resolve().parents[2]
RECORD = REPO_ROOT / "data" / "structures" / "cytoskeleton" / "ciliary_pocket_collar.yaml"
COMPONENT_ID = "bilbo1"
RETIRED = "B2B9C5"
KEPT = "Q382W6"
UA = {"User-Agent": "CellStructureMech/0.1 (https://github.com/CultureBotAI/CellStructureMech)"}


def fetch_json(url: str) -> dict:
    # urlopen raises HTTPError for any non-2xx answer, so refuse there (#3088).
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{url} returned HTTP {exc.code}; refusing to act on it") from exc


def gather_evidence() -> dict:
    retired_url = f"https://rest.uniprot.org/uniprotkb/{RETIRED}.json"
    retired = fetch_json(retired_url)
    reason = retired.get("inactiveReason") or {}
    if retired.get("entryType") != "Inactive" or reason.get("inactiveReasonType") != "DELETED":
        raise SystemExit(f"UniProt no longer reports {RETIRED} as a deleted inactive entry: "
                         f"{json.dumps(retired)[:400]}")
    upi = (retired.get("extraAttributes") or {}).get("uniParcId")
    if not upi:
        raise SystemExit(f"UniProt gave no UniParc id for {RETIRED}; cannot confirm the sequence is kept")

    uniparc_url = f"https://rest.uniprot.org/uniparc/{upi}/databases?format=json&size=200"
    xrefs = fetch_json(uniparc_url).get("results", [])
    trembl = {x["id"]: x for x in xrefs if x.get("database", "").startswith("UniProtKB/")}
    if RETIRED not in trembl or trembl[RETIRED].get("active") is not False:
        raise SystemExit(f"UniParc {upi} does not list {RETIRED} as inactive")
    kept = trembl.get(KEPT)
    if not kept or kept.get("active") is not True:
        raise SystemExit(f"UniParc {upi} does not list {KEPT} as an active entry for the same sequence")

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "retired_accession": RETIRED,
        "retired_url": retired_url,
        "retired_entry_type": retired.get("entryType"),
        "retired_inactive_reason": reason,
        "uniparc_id": upi,
        "uniparc_url": uniparc_url,
        "kept_accession": KEPT,
        "kept_xref": {k: kept.get(k) for k in ("database", "id", "active", "geneName",
                                               "proteinName", "organism", "lastUpdated")},
        "uniprotkb_xrefs_for_sequence": {acc: x.get("active") for acc, x in sorted(trembl.items())},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Write the record (default: dry run).")
    parser.add_argument("--receipt", type=Path, help="Write the fetched evidence here as JSON.")
    args = parser.parse_args()

    evidence = gather_evidence()
    print(json.dumps(evidence, indent=1))
    if args.receipt:
        args.receipt.write_text(json.dumps(evidence, indent=1) + "\n", encoding="utf-8")

    doc = yaml.safe_load(RECORD.read_text(encoding="utf-8"))
    component = next(c for c in doc["components"] if c.get("component_id") == COMPONENT_ID)
    examples = component.get("protein_examples") or []
    ids = [e.get("uniprot_id") for e in examples]
    # The curation event says the kept accession is the component's first
    # example; require exactly that rather than mere presence (#3088).
    if not ids or ids[0] != f"UniProtKB:{KEPT}":
        raise SystemExit(f"{COMPONENT_ID}'s first protein example is no longer UniProtKB:{KEPT}; "
                         f"re-curate by hand")
    if f"UniProtKB:{RETIRED}" not in ids:
        print(f"{COMPONENT_ID} no longer carries UniProtKB:{RETIRED}; nothing to do")
        return 0
    component["protein_examples"] = [e for e in examples if e.get("uniprot_id") != f"UniProtKB:{RETIRED}"]

    reason = evidence["retired_inactive_reason"].get("deletedReason", "deleted")
    record_curation_event(
        doc,
        curator="claude-opus-5-5",
        action="EDIT",
        changes=(
            f"Removed the BILBO1 protein example for UniProtKB accession {RETIRED}: UniProt "
            f"reports it as an inactive entry ({reason}) as of {evidence['checked_at'][:10]}, "
            f"so it failed the identifier-liveness gate. UniParc {evidence['uniparc_id']} "
            f"lists the active TrEMBL entry {KEPT}, already this component's first protein "
            f"example, for the identical sequence; no replacement was added (#3080)."
        ),
        llm_assisted=True,
    )
    if not args.apply:
        print(f"dry run: would remove UniProtKB:{RETIRED} from {COMPONENT_ID} in "
              f"{RECORD.relative_to(REPO_ROOT)}; pass --apply to write")
        return 0
    write_validated_structure(doc, RECORD)
    print(f"wrote {RECORD.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
