"""tools/kb_bootstrap.py on a throwaway repo layout: status levels, and install refusing anything that does not match
the release manifest. Runs everywhere; no real database needed."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))

import kb_bootstrap as kbb  # noqa: E402

REAL_INSTALL, REAL_STATUS = kbb.install, kbb.status   # run_install points main at the throwaway root

DBS = {'mtg_cards_v0.2.sqlite': b'v02 database bytes', 'mtg_cards.sqlite': b'v01 database bytes'}


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / 'kb').mkdir()
        (self.root / 'tools').mkdir()
        (self.root / 'kb' / 'MANIFEST.sha256').write_text(
            ''.join(f'{hashlib.sha256(b).hexdigest()}  {n}\n' for n, b in DBS.items()), encoding='utf-8')
        (self.root / 'tools' / 'kb_release.json').write_text(json.dumps({
            'release': 'test-release', 'zip_name': 'rel.zip', 'zip_sha256': 'unused', 'url': 'http://invalid/',
            'databases': list(DBS), 'search_dirs': ['data']}), encoding='utf-8')
        for d in kbb.DOCTRINE:
            (self.root / d).parent.mkdir(parents=True, exist_ok=True)
            (self.root / d).write_text('doc', encoding='utf-8')

    def make_zip(self, name='other.zip', **override):
        z = self.root / name
        with zipfile.ZipFile(z, 'w') as f:
            for n, b in {**DBS, **override}.items():
                f.writestr(f'release_dir/{n}', b)
        return z

    def test_without_databases_grounding_is_doctrine_only(self):
        st = kbb.status(self.root)
        self.assertEqual(st['grounding'], 'doctrine_only')
        self.assertTrue(all(st['doctrine'].values()))
        self.assertTrue(any('kb_bootstrap.py install' in n for n in st['next_steps']))

    def test_install_verifies_then_grounds(self):
        done = kbb.install(self.make_zip(), self.root)
        self.assertEqual(len(done), 2)
        self.assertEqual(kbb.status(self.root)['grounding'], 'kb_grounded')
        again = kbb.install(self.make_zip(), self.root)
        self.assertTrue(all('already' in d for d in again))

    def test_install_refuses_a_database_that_does_not_match_the_manifest(self):
        with self.assertRaises(ValueError):
            kbb.install(self.make_zip(**{'mtg_cards_v0.2.sqlite': b'tampered'}), self.root)
        self.assertFalse((self.root / 'kb' / 'mtg_cards_v0.2.sqlite').exists())

    def test_a_bad_second_database_installs_nothing(self):
        # The first database verifies, the second does not: install must leave kb/ as it was, not half-installed
        # with status reporting kb_grounded off the first database alone.
        with self.assertRaises(ValueError):
            kbb.install(self.make_zip(**{'mtg_cards.sqlite': b'tampered'}), self.root)
        self.assertFalse((self.root / 'kb' / 'mtg_cards_v0.2.sqlite').exists())
        self.assertFalse((self.root / 'kb' / 'mtg_cards.sqlite').exists())
        self.assertEqual(kbb.status(self.root)['grounding'], 'doctrine_only')

    def test_a_validation_failure_leaves_existing_databases_byte_for_byte(self):
        old = {'mtg_cards_v0.2.sqlite': b'previous v02 bytes', 'mtg_cards.sqlite': b'previous v01 bytes'}
        for n, b in old.items():
            (self.root / 'kb' / n).write_bytes(b)
        with self.assertRaises(ValueError):
            kbb.install(self.make_zip(**{'mtg_cards.sqlite': b'tampered'}), self.root)
        for n, b in old.items():
            self.assertEqual((self.root / 'kb' / n).read_bytes(), b, n)

    def test_a_missing_second_database_leaves_existing_databases_byte_for_byte(self):
        # Codex, MtG#72 (KB72-R1): the missing-member path, with both destinations already present.
        old = {'mtg_cards_v0.2.sqlite': b'previous v02 bytes', 'mtg_cards.sqlite': b'previous v01 bytes'}
        for n, b in old.items():
            (self.root / 'kb' / n).write_bytes(b)
        z = self.root / 'partial.zip'
        with zipfile.ZipFile(z, 'w') as f:
            f.writestr('mtg_cards_v0.2.sqlite', DBS['mtg_cards_v0.2.sqlite'])
        with self.assertRaises(ValueError):
            kbb.install(z, self.root)
        for n, b in old.items():
            self.assertEqual((self.root / 'kb' / n).read_bytes(), b, n)

    def test_a_zip_missing_the_second_database_installs_nothing(self):
        z = self.root / 'partial.zip'
        with zipfile.ZipFile(z, 'w') as f:
            f.writestr('mtg_cards_v0.2.sqlite', DBS['mtg_cards_v0.2.sqlite'])
        with self.assertRaises(ValueError):
            kbb.install(z, self.root)
        self.assertFalse((self.root / 'kb' / 'mtg_cards_v0.2.sqlite').exists())

    def run_install(self, argv, src=None, fail=False, pin_hash=None):
        """kbb.main on this throwaway root with download faked: copies src, or writes a partial file and raises."""
        seen = []

        def fake_download(url, dest):
            seen.append((url, dest))
            if fail:
                dest.write_bytes(b'partial')
                raise OSError('connection reset')
            shutil.copy(src, dest)
            return dest
        pin = kbb.load_pin(self.root)
        if pin_hash:
            pin['zip_sha256'] = pin_hash
        with unittest.mock.patch.object(kbb, 'download', fake_download), \
                unittest.mock.patch.object(kbb, 'load_pin', lambda *_: pin), \
                unittest.mock.patch.object(kbb, 'install', lambda zp, pin: REAL_INSTALL(zp, self.root, pin)), \
                unittest.mock.patch.object(kbb, 'status', lambda *_: REAL_STATUS(self.root)), \
                unittest.mock.patch('sys.stderr'), unittest.mock.patch('sys.stdout'):
            rc = kbb.main(argv)
        return rc, seen

    def test_url_query_does_not_rename_the_pinned_zip_out_of_its_check(self):
        # pin zip_sha256 is 'unused', so a zip named rel.zip must be refused by the pinned-name check
        rc, seen = self.run_install(['install', '--url', 'https://example.invalid/dl/rel.zip?raw=1#frag'],
                                    self.make_zip('rel.zip'))
        self.assertEqual(rc, 2)
        self.assertEqual(seen[0][1].name, 'rel.zip')
        self.assertFalse(seen[0][1].exists())
        self.assertFalse((self.root / 'kb' / 'mtg_cards_v0.2.sqlite').exists())

    def test_url_with_no_path_name_falls_back_to_a_fixed_name(self):
        rc, seen = self.run_install(['install', '--url', 'https://example.invalid/?file=rel.zip'], self.make_zip())
        self.assertEqual(rc, 0)
        self.assertEqual(seen[0][1].name, 'kb_release.zip')

    def test_url_download_is_removed_after_a_successful_install(self):
        rc, seen = self.run_install(['install', '--url', 'https://example.invalid/dl/other.zip'], self.make_zip())
        self.assertEqual(rc, 0)
        self.assertEqual(kbb.status(self.root)['grounding'], 'kb_grounded')
        self.assertFalse(seen[0][1].exists())
        self.assertFalse(seen[0][1].parent.exists())

    def test_a_failed_url_download_leaves_no_partial_file(self):
        rc, seen = self.run_install(['install', '--url', 'https://example.invalid/dl/other.zip'], fail=True)
        self.assertEqual(rc, 2)
        self.assertFalse(seen[0][1].exists())
        self.assertFalse(seen[0][1].parent.exists())

    def test_the_automatic_release_download_is_removed_after_install(self):
        src = self.make_zip('rel.zip')
        rc, seen = self.run_install(['install'], src, pin_hash=kbb.sha256(src))
        self.assertEqual(rc, 0)
        self.assertEqual(seen[0][0], 'http://invalid/')
        self.assertEqual(seen[0][1].name, 'rel.zip')
        self.assertFalse(seen[0][1].parent.exists())

    def test_a_rejected_automatic_download_is_removed(self):
        # Codex, MtG#72 (KB72-R3): completed automatic download, then refused by the pinned-zip hash check.
        rc, seen = self.run_install(['install'], self.make_zip('rel.zip'), pin_hash='0' * 64)
        self.assertEqual(rc, 2)
        self.assertFalse(seen[0][1].parent.exists())
        self.assertFalse((self.root / 'kb' / 'mtg_cards_v0.2.sqlite').exists())

    def test_a_failed_automatic_download_leaves_no_partial_file(self):
        rc, seen = self.run_install(['install'], fail=True)
        self.assertEqual(rc, 2)
        self.assertFalse(seen[0][1].parent.exists())

    def test_pinned_zip_name_with_wrong_hash_is_refused(self):
        with self.assertRaises(ValueError):
            kbb.install(self.make_zip('rel.zip'), self.root)

    def test_a_different_database_is_unpinned_not_grounded(self):
        (self.root / 'kb' / 'mtg_cards_v0.2.sqlite').write_bytes(b'someone else\'s build')
        self.assertEqual(kbb.status(self.root)['grounding'], 'kb_unpinned')

    def test_the_repo_pin_names_the_release_the_kb_manifest_describes(self):
        pin = json.loads((ROOT / 'tools' / 'kb_release.json').read_text(encoding='utf-8'))
        manifest = json.loads((ROOT / 'kb' / 'SOURCE_MANIFEST.json').read_text(encoding='utf-8'))
        self.assertEqual(pin['release'], manifest['release'])
        self.assertEqual(set(kbb.manifest_hashes(ROOT, pin['databases'])), set(pin['databases']))


if __name__ == '__main__':
    unittest.main()
