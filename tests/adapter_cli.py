"""Exercise an adapter's argument parser and collect its status and diagnostics."""

import sys
from unittest.mock import patch


def run_cli(adapter, capsys, *args):
    with patch.object(sys, "argv", [adapter.__name__, *args]):
        status = adapter.main()
    captured = capsys.readouterr()
    return status, captured.out, captured.err
