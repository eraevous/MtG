"""Extract a function-level call graph from a Python tree by static AST parsing (carried over from AEC).

  python3 tools/ast_dependency_extractor.py [--source-dir DIR] [--ignore-dirs a,b] [--output edges.csv] [--matrix]
                                            [--config .graphconfig.json]

Output is CSV: an edge list (header Source,Call) or, with --matrix, a 0/1 adjacency matrix whose first column holds
the caller. It is written to --output, or printed. A `.graphconfig.json` may set `source_dir` and `ignore_dirs` (a
comma-separated string); its values win over the flags. Directories are skipped by prefix of their path relative to
the source directory. --recursive/--no-recursive is accepted for old callers; it never changed anything, and the scan
is always recursive.

Standard library only (AGENTS.md: no third-party dependencies in project code). Not wired into CI: drift_check has
its own import scan.
"""

import argparse
import ast
import csv
import json
import os
import sys
import tokenize
from pathlib import Path
from typing import Dict, List, Tuple

class ASTDependencyExtractor:
    def __init__(self):
        self.defined_functions: Dict[str, Tuple[str, int]] = {}
        self.imports: Dict[str, str] = {}  # alias or name → full module
        self.edges: List[Tuple[str, str]] = []
        self.current_module: str = ""

    def process_file(self, filepath: str, module_name: str):
        self.current_module = module_name
        self.imports = {}  # reset for each file
        try:
            with tokenize.open(filepath) as f:
                source = f.read()
        except (SyntaxError, UnicodeDecodeError, LookupError) as exc:
            print(f"⚠️  Skipping {filepath} due to decode error: {exc}")
            return
        try:
            tree = ast.parse(source, filename=filepath)
            self._walk_tree(tree)
        except SyntaxError:
            print(f"⚠️  Skipping {filepath} due to syntax error.")

    def _walk_tree(self, tree: ast.AST):
        """Iteratively process AST nodes to avoid deep recursion."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom):
                module = node.module
                for alias in node.names:
                    name = alias.name
                    full_name = f"{module}.{name}" if module else name
                    self.imports[alias.asname or name] = full_name

        for func in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            func_name = f"{self.current_module}.{func.name}"
            self.defined_functions[func_name] = (self.current_module, func.lineno)
            for node in ast.walk(func):
                if isinstance(node, ast.Call):
                    callee_name = self._resolve_name(node.func)
                    if callee_name:
                        self.edges.append((func_name, callee_name))

    def _get_name(self, node):
        if isinstance(node, ast.Name):
            return node.id
        elif isinstance(node, ast.Attribute):
            value = self._get_name(node.value)
            return f"{value}.{node.attr}" if value else node.attr
        elif isinstance(node, ast.Call):
            return self._get_name(node.func)
        return None

    def _resolve_name(self, node):
        name = self._get_name(node)
        if name is None:
            return None
        root = name.split(".")[0]
        if root in self.imports:
            resolved = self.imports[root]
            return name.replace(root, resolved, 1)
        return f"{self.current_module}.{name}"

    def get_function_edges(self) -> List[Tuple[str, str]]:
        return self.edges

    def get_function_defs(self) -> Dict[str, Tuple[str, int]]:
        return self.defined_functions


def should_ignore_dir(rel_dir: Path, ignore_dirs: List[str]) -> bool:
    """Return True if ``rel_dir`` should be skipped based on ignore patterns."""
    return any(rel_dir.as_posix().startswith(entry) for entry in ignore_dirs)


def collect_py_files(root_dir: Path, ignore_dirs: List[str]):
    py_files = {}
    for dirpath, dirnames, filenames in os.walk(root_dir):
        rel_dir = Path(dirpath).relative_to(root_dir)
        dirnames[:] = [
            d for d in dirnames if not should_ignore_dir(rel_dir / d, ignore_dirs)
        ]
        files = [f for f in filenames if f.endswith(".py")]
        if files:
            py_files[rel_dir] = [Path(dirpath) / f for f in files]
    return py_files


def load_graph_config(path: Path) -> Dict:
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def adjacency_rows(edges: List[Tuple[str, str]]) -> List[List]:
    """Header row, then one 0/1 row per node: every caller and callee, sorted, as both rows and columns."""
    nodes = sorted({n for edge in edges for n in edge})
    col = {n: i for i, n in enumerate(nodes)}
    grid = {n: [0] * len(nodes) for n in nodes}
    for src, dst in edges:
        grid[src][col[dst]] = 1
    return [[""] + nodes] + [[n] + grid[n] for n in nodes]


def edge_rows(edges: List[Tuple[str, str]]) -> List[List]:
    return [["Source", "Call"]] + [list(e) for e in edges]


def write_csv(rows: List[List], stream) -> None:
    csv.writer(stream, lineterminator=os.linesep).writerows(rows)


def analyze(
    source_dir: str = ".",
    ignore_dirs: str = "venv,.git,.pytest_cache,Scratch,tests,env,Combined_Scripts",
    output: Path = None,
    matrix: bool = False,
    config: Path = Path(".graphconfig.json"),
) -> List[List]:
    """Extract function call dependencies from Python code; write them to `output` or print them."""
    config_data = load_graph_config(config)
    source_path = Path(config_data.get("source_dir", source_dir))
    ignore_dirs_list = config_data.get("ignore_dirs", ignore_dirs).split(",")

    extractor = ASTDependencyExtractor()
    files = collect_py_files(source_path, ignore_dirs_list)
    for rel_path, py_paths in files.items():
        for file_path in py_paths:
            mod_name = (
                str(rel_path / file_path.name).replace("/", ".").replace(".py", "")
            )
            extractor.process_file(str(file_path), module_name=mod_name)

    edges = extractor.get_function_edges()
    rows = adjacency_rows(edges) if matrix else edge_rows(edges)

    if output:
        with open(output, "w", newline="", encoding="utf-8") as f:
            write_csv(rows, f)
        print(f"✅ Output written to {output}")
    else:
        write_csv(rows, sys.stdout)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-dir", default=".", help="Directory to scan for Python files.")
    ap.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=True,
                    help="Accepted for old callers; the scan is always recursive.")
    ap.add_argument("--ignore-dirs", default="venv,.git,.pytest_cache,Scratch,tests,env,Combined_Scripts",
                    help="Comma-separated relative paths to ignore under source_dir.")
    ap.add_argument("--output", type=Path, help="Optional CSV output file.")
    ap.add_argument("--matrix", action=argparse.BooleanOptionalAction, default=False,
                    help="Output as adjacency matrix instead of edge list.")
    ap.add_argument("--config", type=Path, default=Path(".graphconfig.json"),
                    help="Optional path to graph config JSON file.")
    a = ap.parse_args(argv)
    analyze(a.source_dir, a.ignore_dirs, a.output, a.matrix, a.config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
