"""Tests for tools/ast_dependency_extractor.py: standard library only, edge-list and matrix CSV.

  python3 -m unittest discover -s tests
"""
import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ast_dependency_extractor as X  # noqa: E402

SRC = {
    "pkg/a.py": "import os\nfrom pkg import b as bee\n\ndef f():\n    os.path.join('x')\n    bee.g()\n    h()\n\ndef h():\n    pass\n",
    "pkg/b.py": "def g():\n    return 1\n",
    "skipme/c.py": "def k():\n    f()\n",
}


class ExtractorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel, text in SRC.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")
        self.nocfg = self.root / "absent.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(X.main(["--source-dir", str(self.root), "--ignore-dirs", "skipme",
                                     "--config", str(self.nocfg), *args]), 0)
        return out.getvalue()

    def test_no_third_party_imports(self):
        tree = X.ast.parse((ROOT / "tools" / "ast_dependency_extractor.py").read_text(encoding="utf-8"))
        roots = {n.split(".")[0] for node in X.ast.walk(tree) if isinstance(node, (X.ast.Import, X.ast.ImportFrom))
                 for n in ([a.name for a in node.names] if isinstance(node, X.ast.Import) else [node.module or ""])}
        self.assertLessEqual(roots, set(sys.stdlib_module_names))

    def test_edge_list_resolves_imports_and_skips_ignored_dirs(self):
        rows = list(csv.reader(io.StringIO(self.run_cli())))
        self.assertEqual(rows[0], ["Source", "Call"])
        self.assertEqual(sorted(map(tuple, rows[1:])), [
            ("pkg.a.f", "os.path.join"), ("pkg.a.f", "pkg.a.h"), ("pkg.a.f", "pkg.b.g")])

    def test_matrix_has_every_node_as_row_and_column(self):
        rows = list(csv.reader(io.StringIO(self.run_cli("--matrix"))))
        nodes = ["os.path.join", "pkg.a.f", "pkg.a.h", "pkg.b.g"]
        self.assertEqual(rows[0], [""] + nodes)
        self.assertEqual([r[0] for r in rows[1:]], nodes)
        self.assertEqual(rows[2], ["pkg.a.f", "1", "0", "1", "1"])
        self.assertEqual(rows[1], ["os.path.join", "0", "0", "0", "0"])

    def test_output_file_and_config_override(self):
        cfg = self.root / "g.json"
        cfg.write_text(json.dumps({"ignore_dirs": "pkg"}), encoding="utf-8")
        dest = self.root / "edges.csv"
        printed = self.run_cli("--config", str(cfg), "--output", str(dest))
        self.assertIn("Output written to", printed)
        with dest.open(encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows, [["Source", "Call"], ["skipme.c.k", "skipme.c.f"]])

    def test_empty_tree(self):
        empty = self.root / "empty"
        empty.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            X.main(["--source-dir", str(empty), "--config", str(self.nocfg)])
        self.assertEqual(out.getvalue().splitlines(), ["Source,Call"])


if __name__ == "__main__":
    unittest.main()
