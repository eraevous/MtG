# Module: tools.kb_bootstrap
> Reports whether this checkout can ground card work in the KB (kb_grounded / kb_unpinned / doctrine_only) and installs the pinned KB release databases into kb/, verified against kb/MANIFEST.sha256.

@ai-path: tools.kb_bootstrap
@ai-source-file: tools/kb_bootstrap.py
@ai-role: governance
@ai-intent: "Make a missing or mismatched KB visible and fixable, so agents stop falling back to their own reading of Oracle text without saying so."
@ai-version: 0.1.0
@schema-version: 0.3
@ai-generated: true
@ai-verified: false
@ai-risk-pii: none
@ai-dependencies: none
@ai-contracts: P-01, P-03

### Inputs and outputs
| Direction | What |
|---|---|
| In | tools/kb_release.json (release, zip name and sha256, download URL, search dirs), kb/MANIFEST.sha256, a release zip (local, found, or downloaded) |
| Out | Status (text or JSON, exit 0/3/4 by level); kb/mtg_cards_v0.2.sqlite and kb/mtg_cards.sqlite |

### Risks, invariants and known gaps
- Never edits a database (CHARTER: rebuild, never hand-edit). It only replaces a file with the released one, after the hash matches.
- A zip with the pinned name must match the pinned sha256. Any other zip is accepted only if its databases match kb/MANIFEST.sha256.
- Install is all or nothing: every database is extracted and checked before any replaces a file in kb/, so a bad or missing second database cannot leave kb/ half-installed while status reads the first one as kb_grounded.
- A `--url` download is named from the URL path without its query string (so a query cannot rename the pinned zip out of its sha256 check) and is deleted afterwards.
- The download URL is a public GitHub release asset (C-006), so install works from any clone and in CI (the `kb` job in .github/workflows/ci.yml). It also finds the zip in data/ or the Claude project files.
- Every KB release must update tools/kb_release.json. tests/test_kb_bootstrap.py checks it names the release kb/SOURCE_MANIFEST.json describes.
