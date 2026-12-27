#!/usr/bin/env python3
"""AEC drift check v0 for the MtG repo. Standard library only.

Runs mechanical checks of the repo against its declared contracts:

  frozen        Pinned files (the 2026-10-20 frozen predictions) still match their SHA-256.     [error]
  purpose       Each codex_++/purpose_files/*.purpose.md names a source file that exists, and
                its @ai-dependencies matches the source's local imports.                          [error / warning]
  semantic      Python outside the semantic owners (grammar/, kb/) that both handles
                `oracle_text` and uses regular expressions must declare `@ai-semantic-role:`
                (P-01: no undeclared competing semantic authority).                               [warning]
  append-only   Ledger files only grow: the base revision's content must be a prefix of
                the current content (needs --base <git ref>).                                     [error]
  governed      Sources under a governed subject in .aec/records.jsonl (the DIO: subject
                formal-representation) still match their SHA-256 anchors. A DIO change is a
                dio_revision decision plus a new source-record version (P-09).                    [error]
  mirror        Each decision record in .aec/records.jsonl has the same status as the latest
                event with that id in decisions/decision_events.jsonl, which stays the one
                decision log (D-0021).                                                            [error]

This checks structure, not purpose. A clean run does not show that P-00..P-09 survived.
See codex_++/project.purpose.md.

Usage:
  python3 tools/drift_check.py                 # all checks except append-only
  python3 tools/drift_check.py --base origin/main
  python3 tools/drift_check.py --strict        # warnings count as failures
  python3 tools/drift_check.py --json
  python3 tools/drift_check.py --hook          # Claude Code PostToolUse hook (reads hook JSON on stdin)
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = Path(__file__).resolve().parent / "drift_rules.json"


class Report:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, level: str, check: str, path: str, msg: str):
        self.items.append({"level": level, "check": check, "path": path, "msg": msg})

    @property
    def errors(self):
        return [i for i in self.items if i["level"] == "error"]

    @property
    def warnings(self):
        return [i for i in self.items if i["level"] == "warning"]


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_rules(root: Path) -> dict:
    path = root / "tools" / "drift_rules.json"
    return json.loads((path if path.exists() else RULES).read_text(encoding="utf-8"))


# --- frozen -----------------------------------------------------------------------------------
def check_frozen(root: Path, rules: dict, rep: Report):
    for rel, digest in rules.get("frozen", {}).items():
        p = root / rel
        if not p.exists():
            rep.add("error", "frozen", rel, "frozen file is missing")
        elif sha256(p) != digest:
            rep.add("error", "frozen", rel,
                    "frozen file changed. Frozen predictions are never edited; write a new, separately "
                    "versioned file instead")


# --- purpose ----------------------------------------------------------------------------------
TAG = re.compile(r"^\s*[-*]?\s*@([\w-]+):\s*(.*?)\s*$")


def parse_tags(text: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for line in text.splitlines():
        m = TAG.match(line)
        if m and m.group(1) not in tags:
            tags[m.group(1)] = m.group(2).strip().strip('"')
    return tags


def split_list(v: str) -> list[str]:
    v = v.strip()
    if not v or v.lower() in {"none", "n/a", "-"}:
        return []
    return [x.strip() for x in re.split(r"[,\s]+", v) if x.strip()]


def imported(tree: ast.AST):
    """(level, top-level name) for every import in `tree`, at any depth. `from . import a, b` gives a and b;
    level 0 is an absolute import. The one import walk both checks below read."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((0, a.name.split(".")[0]) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.level, node.module.split(".")[0]
            else:
                yield from ((node.level, a.name) for a in node.names)


def local_imports(src: Path) -> set[str]:
    """Top-level names of imports that resolve to sibling modules or packages of `src`."""
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return set()
    here = src.parent
    return {n for _, n in imported(tree) if (here / f"{n}.py").exists() or (here / n / "__init__.py").exists()}


def check_purpose(root: Path, rules: dict, rep: Report):
    pdir = root / rules.get("purpose_dir", "codex_++/purpose_files")
    for pf in sorted(pdir.glob("*.purpose.md")):
        rel = pf.relative_to(root).as_posix()
        tags = parse_tags(pf.read_text(encoding="utf-8"))
        src_rel = tags.get("ai-source-file", "")
        if not src_rel:
            rep.add("error", "purpose", rel, "missing @ai-source-file")
            continue
        if src_rel.lower() in {"n/a", "none"}:
            continue
        src = root / src_rel
        if not src.exists():
            rep.add("error", "purpose", rel, f"@ai-source-file {src_rel} does not exist")
            continue
        if src.suffix != ".py" or "ai-dependencies" not in tags:
            continue
        declared = set(split_list(tags["ai-dependencies"]))
        local_declared = {d for d in declared if not d.startswith("ext:")}
        observed = local_imports(src)
        for name in sorted(observed - local_declared):
            rep.add("warning", "purpose", rel,
                    f"{src_rel} imports local module '{name}', which @ai-dependencies does not declare")
        for name in sorted(local_declared - observed):
            rep.add("warning", "purpose", rel,
                    f"@ai-dependencies declares '{name}', but {src_rel} does not import it")


# --- semantic authority -----------------------------------------------------------------------
def imports_module(text: str, module: str) -> bool:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return bool(re.search(rf"\bimport\b[^\n]*\b{module}\b", text))
    return (0, module) in imported(tree)  # stops at the first match


def check_semantic(root: Path, rules: dict, rep: Report):
    owners = tuple(rules.get("semantic_owners", []))
    exclude = tuple(rules.get("scan_exclude", []))
    for py in sorted(root.rglob("*.py")):
        rel = py.relative_to(root).as_posix()
        if rel.startswith(owners) or rel.startswith(exclude) or "/fixtures/" in f"/{rel}":
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "oracle_text" not in text:
            continue
        uses_re = imports_module(text, "re")
        if uses_re and "@ai-semantic-role:" not in text:
            rep.add("warning", "semantic", rel,
                    "reads oracle_text and pattern-matches it outside grammar/ or kb/ without declaring "
                    "'@ai-semantic-role: verifier|candidate-source'. A competing semantic authority? (P-01)")


# --- append-only ------------------------------------------------------------------------------
def git_show(root: Path, ref: str, rel: str) -> bytes | None:
    r = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=root, capture_output=True)
    return r.stdout if r.returncode == 0 else None


def base_commit(root: Path, ref: str) -> bool:
    r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root, capture_output=True)
    return r.returncode == 0


def check_append_only(root: Path, rules: dict, rep: Report, base: str):
    # Fail closed: without a resolvable base every ledger would read as "new in this change" and pass unchecked.
    if not base_commit(root, base):
        rep.add("error", "append-only", base,
                "--base names no commit here (typo, missing remote ref, or not a git checkout); append-only files "
                "were not compared. Fetch the ref, or run without --base to skip this check knowingly")
        return
    for rel in rules.get("append_only", []):
        old = git_show(root, base, rel)
        if old is None:
            continue  # new in this change
        p = root / rel
        if not p.exists():
            rep.add("error", "append-only", rel, f"append-only file deleted (exists at {base})")
            continue
        if not p.read_bytes().startswith(old):
            rep.add("error", "append-only", rel,
                    f"append-only file was rewritten, not appended (compared with {base}). Supersede "
                    "earlier entries with new entries instead")


# --- AEC records: governed sources and the decision mirror -------------------------------------
def load_jsonl(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("//"):
            out.append(json.loads(line))
    return out


def latest_by_id(records: list[dict]) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for r in records:
        if r.get("id") and r.get("version", 0) >= latest.get(r["id"], {}).get("version", 0):
            latest[r["id"]] = r
    return latest


def aec_records(root: Path, rules: dict, rep: Report) -> dict[str, dict] | None:
    rel = rules.get("aec_records")
    if not rel or not (root / rel).exists():
        return None
    try:
        return latest_by_id(load_jsonl(root / rel))
    except (json.JSONDecodeError, UnicodeDecodeError) as ex:
        rep.add("error", "governed", rel, f"cannot read AEC records: {ex}")
        return None


def check_governed(root: Path, rules: dict, rep: Report, records: dict[str, dict] | None):
    subjects = set(rules.get("governed_subjects", []))
    if records is None or not subjects:
        return
    for r in records.values():
        if r.get("type") != "source" or r.get("subject") not in subjects:
            continue
        ref = f"{r['id']}@{r.get('version')}"
        seen: set[str] = set()
        for a in r.get("anchors", []):
            path = a.get("path", "")
            if a.get("root") or path in seen:
                continue  # machine-local roots are AEC's business (aec check), not a repo pin
            seen.add(path)
            p = root / path
            if not p.exists():
                rep.add("error", "governed", path, f"governed source anchored by {ref} is missing")
            elif sha256(p).lower() != str(a.get("sha256", "")).lower():
                rep.add("error", "governed", path,
                        f"governed source changed since {ref} pinned it ({r.get('subject')}). A DIO change is "
                        "a dio_revision decision (P-09): append the decision event and a new version of the "
                        "source record with the new SHA-256; never edit the old record")


def check_mirror(root: Path, rules: dict, rep: Report, records: dict[str, dict] | None):
    log_rel = rules.get("decision_log")
    if records is None or not log_rel or not (root / log_rel).exists():
        return
    log = latest_by_id_lines(load_jsonl(root / log_rel))
    for r in sorted(records.values(), key=lambda x: x["id"]):
        if r.get("type") != "decision":
            continue
        ev = log.get(r["id"])
        if ev is None:
            rep.add("error", "mirror", rules.get("aec_records", ""),
                    f"decision record {r['id']} has no event in {log_rel}; the log is the decision's home")
        elif ev.get("status") != r.get("status"):
            rep.add("error", "mirror", rules.get("aec_records", ""),
                    f"{r['id']} is '{r.get('status')}' in the AEC records but '{ev.get('status')}' in {log_rel}. "
                    "Append a new version of the record that matches the log")


def latest_by_id_lines(events: list[dict]) -> dict[str, dict]:
    """Decision events carry no version: a later line with the same id supersedes an earlier one."""
    out: dict[str, dict] = {}
    for e in events:
        if e.get("id"):
            out[e["id"]] = e
    return out


# --- driver -----------------------------------------------------------------------------------
def run(root: Path = ROOT, base: str | None = None) -> Report:
    rules = load_rules(root)
    rep = Report()
    check_frozen(root, rules, rep)
    check_purpose(root, rules, rep)
    check_semantic(root, rules, rep)
    records = aec_records(root, rules, rep)
    check_governed(root, rules, rep, records)
    check_mirror(root, rules, rep, records)
    if base:
        check_append_only(root, rules, rep, base)
    return rep


def render(rep: Report) -> str:
    if not rep.items:
        return "drift_check: clean (structural checks only, not a purpose review)"
    lines = [f"[{i['level'].upper()}] {i['check']}: {i['path']}: {i['msg']}" for i in rep.items]
    lines.append(f"drift_check: {len(rep.errors)} error(s), {len(rep.warnings)} warning(s)")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--base", help="git ref to compare append-only files against")
    ap.add_argument("--strict", action="store_true", help="treat warnings as failures")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hook", action="store_true", help="Claude Code PostToolUse mode")
    a = ap.parse_args(argv)
    if a.hook:
        try:
            json.load(sys.stdin)  # payload unused in v0: we re-check the whole repo, which is fast
        except Exception:
            pass
        rep = run(Path(a.root))
        if rep.errors:
            print(render(rep), file=sys.stderr)
            return 2  # Claude Code feeds stderr back to the agent
        return 0
    rep = run(Path(a.root), a.base)
    print(json.dumps(rep.items, indent=1) if a.json else render(rep))
    failed = rep.errors or (a.strict and rep.warnings)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
