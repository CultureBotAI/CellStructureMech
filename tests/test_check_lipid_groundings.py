"""The lipid check distinguishes a component's identity from its evidence."""

import subprocess

from scripts import check_lipid_groundings, run_qc


def test_only_go_grounded_lipids_fail(tmp_path, capsys):
    record = tmp_path / "record.yaml"
    record.write_text(
        """\
components:
- component_id: lipids
  component_type: LIPID
  grounding_status: REVIEWED_LABEL_ONLY
  evidence:
  - reference: GO:0046860
- component_id: complex
  component_type: PROTEIN_COMPLEX
  grounding: GO:0005742
"""
    )
    assert check_lipid_groundings.main([str(record)]) == 0
    assert not capsys.readouterr().out

    record.write_text(
        record.read_text().replace("grounding_status: REVIEWED_LABEL_ONLY", "grounding: GO:0046860")
    )
    assert check_lipid_groundings.main([str(record)]) == 1
    assert capsys.readouterr().out.splitlines() == [f"{record}\tlipids\tGO:0046860"]


def test_qc_stops_on_go_grounded_lipid(tmp_path, monkeypatch, capsys):
    (tmp_path / "record.yaml").write_text(
        "components:\n- component_id: lipids\n  component_type: LIPID\n  grounding: GO:0046860\n"
    )
    monkeypatch.setattr(check_lipid_groundings, "STRUCTURES_DIR", tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        code = 0
        if command[1:] == ["scripts/check_lipid_groundings.py"]:
            code = check_lipid_groundings.main([])
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(run_qc.subprocess, "run", run)
    assert run_qc.main() == 1
    assert calls[-1][1:] == ["scripts/check_lipid_groundings.py"]
    assert "record.yaml\tlipids\tGO:0046860" in capsys.readouterr().out
