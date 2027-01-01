"""Exercise publication with a tiny tracked file set and a real staging directory."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import stage_pages as pages


class TestStagePages(TestCase):
    def stage(self, files):
        with TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            root, out = folder / "source", Path(folder) / "public"
            for name, content in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            tracked = "\0".join(files).encode()
            with (
                patch.object(pages, "ROOT", root),
                patch.object(pages.subprocess, "check_output", return_value=tracked),
            ):
                pages.stage(out)
            return {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}

    def test_publish_sequence_download_without_a_404(self):
        files = dict.fromkeys(pages.REQUIRED, b"")
        files["pages/data/sequence_map.json"] = b"[]"
        self.assertEqual(self.stage(files), files)

    def test_tracked_root_404_and_assets(self):
        files = dict.fromkeys(pages.REQUIRED, b"")
        files["404.html"] = b'<a href="#main">Skip</a><a href="/CellStructureMech/pages/index.html">Home</a>'
        self.assertEqual(self.stage(files), files)

    def test_404_rejects_relative_link_that_breaks_at_depth(self):
        files = dict.fromkeys(pages.REQUIRED, b"")
        files["404.html"] = b'<a href="pages/index.html">Home</a>'
        with self.assertRaisesRegex(SystemExit, "404.html"):
            self.stage(files)

    def test_404_checks_site_root_targets(self):
        files = dict.fromkeys(pages.REQUIRED, b"")
        files["404.html"] = b'<script src="/CellStructureMech/pages/missing.js"></script>'
        with self.assertRaisesRegex(SystemExit, "missing.js"):
            self.stage(files)
