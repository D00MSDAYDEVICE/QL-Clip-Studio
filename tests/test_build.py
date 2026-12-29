"""What gets into the zip, and what stops it."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import build  # noqa: E402


class Build(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for k in build.PLACES:
            os.mkdir(os.path.join(self.d, k))
        self.listed = {}
        self.put('app/a.py', b'print(1)\n')

    def put(self, name, raw, listed=True, sha=None):
        with open(os.path.join(self.d, name), 'wb') as f:
            f.write(raw)
        if listed:
            self.listed[name] = sha

    def wrong(self):
        with open(os.path.join(self.d, 'build_files.json'), 'w', encoding='utf-8') as f:
            json.dump(self.listed, f)
        return ' | '.join(build.collect(self.d)[1])

    def test_this_repository(self):
        self.assertEqual(build.collect()[1], [])

    def test_only_what_is_on_the_list(self):
        self.assertEqual(self.wrong(), '')
        self.put('app/notes.txt', b'x', False)
        self.listed['app/gone.py'] = None
        self.assertEqual(self.wrong(), 'app/notes.txt: not in build_files.json | app/gone.py: missing')

    def test_other_bytes(self):
        self.put('app/tool.exe', b'MZ\0', sha='0' * 64)
        self.assertIn('not the bytes', self.wrong())
        self.put('app/tool.exe', b'MZ\0')
        self.assertIn('has to name its SHA-256', self.wrong())

    def test_private_things(self):
        steam = b'7656119' + b'1' * 10
        for raw, says in ((b'x = ' + steam, 'a Steam ID'), (b'C:\\' + b'Users\\someone\\x', 'a folder of somebody'), (b'/ho' + b'me/someone/x', 'a folder of somebody'), (b'-----BEGIN ' + b'PRIVATE KEY-----\n' + b'MI' + b'A' * 64, 'a key')):
            with self.subTest(says):
                self.put('app/a.py', raw)
                self.assertIn(says, self.wrong())
        self.put('app/a.py', b'')
        self.put('app/x.dm_91', b'')
        self.assertIn('must never be in here', self.wrong())

    def test_inside_an_archive(self):
        import hashlib
        p = os.path.join(self.d, 'app', 's.zip')
        with zipfile.ZipFile(p, 'w') as z:
            z.writestr('a/b.txt', 'C:/' + 'Users/someone')
            z.writestr('a/game.pk3', '')
        with open(p, 'rb') as f:
            self.listed['app/s.zip'] = hashlib.sha256(f.read()).hexdigest()
        w = self.wrong()
        self.assertIn('app/s.zip/a/b.txt: a folder of somebody', w)
        self.assertIn('app/s.zip/a/game.pk3: such a file', w)


if __name__ == '__main__':
    unittest.main()
