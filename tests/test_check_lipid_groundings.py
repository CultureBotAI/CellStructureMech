"""The lipid check distinguishes a component's identity from its evidence."""

from scripts import check_lipid_groundings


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
