"""kb/kbq.py treats a typed name or keyword as literal text, not as a SQL LIKE pattern.

`keyword()` matched rules-text lines with `line like <kw> || ' %'`, so `%` or `_` in the typed keyword were wildcards:
`keyword('%')` returned every owned card's every line, and `keyword('W_rd')` matched lines that do not start with the
typed text. `card()`'s did-you-mean list had the same widening. Fixture card names and lines are synthetic.

`kb/kbq.py` is pinned by `kb/MANIFEST.sha256` (T7), so the fix waits for the next `release.py` run (C-028). Until
then the wildcard cases are expected failures: when the fix lands they pass, and unittest reports them as
"unexpected successes", which is the cue to drop the `_PINNED` markers.
"""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'kb'))
import kbq  # noqa: E402

# C-028: kbq.py is pinned until the next KB release; remove this marker when the escape fix lands there.
_PINNED = unittest.expectedFailure


def _db():
    c = sqlite3.connect(':memory:')
    c.row_factory = sqlite3.Row
    c.executescript("""
        create table cards(card_name text, free int, owned_min int, color_identity text, commander_legal_stored text);
        create table active_deck_cards(deck text, card_name text);
        create table rules_text(card_name text, authority text, identity_confirmed int, evaluator_reads text, oracle_run_id text);
        create table rules_text_lines(card_name text, line_no int, line text);
        create table external_oracle(card_name text, run_id text, legal_commander text);
    """)
    for name, line in [('Alpha Imp', 'Ward {2}'), ('Beta Toad', 'Flying'), ('Gamma Wyrm', 'Wurd 3'),
                       ('Delta_Moth', 'Flash')]:
        c.execute("insert into cards values (?, 1, 1, '', 'Legal')", (name,))
        c.execute("insert into rules_text values (?, 'sheet', 0, 'read', null)", (name,))
        c.execute('insert into rules_text_lines values (?, 1, ?)', (name, line))
    return c


def _names(rows):
    return {r['card'] for r in rows}


class KeywordIsLiteral(unittest.TestCase):
    def test_plain_keyword_still_matches(self):
        self.assertEqual(_names(kbq.keyword(_db(), 'Ward')), {'Alpha Imp'})
        self.assertEqual(_names(kbq.keyword(_db(), 'ward')), {'Alpha Imp'})  # LIKE stays case-insensitive
        self.assertEqual(_names(kbq.keyword(_db(), 'Flying')), {'Beta Toad'})  # a bare keyword line

    @_PINNED
    def test_percent_is_not_a_wildcard(self):
        self.assertEqual(_names(kbq.keyword(_db(), '%')), set())

    @_PINNED
    def test_underscore_is_not_a_wildcard(self):
        self.assertEqual(_names(kbq.keyword(_db(), 'W_rd')), set())


class DidYouMeanIsLiteral(unittest.TestCase):
    def _suggestions(self, typed):
        with self.assertRaises(SystemExit) as e:
            kbq.card(_db(), typed)
        return str(e.exception)

    def test_plain_prefix_suggests(self):
        self.assertIn('Alpha Imp', self._suggestions('alpha'))

    @_PINNED
    def test_wildcards_suggest_nothing(self):
        for typed in ('%', '_eta', 'delta%'):
            with self.subTest(typed=typed):
                self.assertTrue(self._suggestions(typed).endswith('[]'))

    def test_literal_underscore_prefix_still_suggests(self):
        self.assertIn('Delta_Moth', self._suggestions('delta_'))


if __name__ == '__main__':
    unittest.main()
