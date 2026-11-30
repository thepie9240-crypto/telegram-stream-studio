import asyncio
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

import colab_one_cell as cell
from hd_cache import validate_package, CacheError


class ProgressSocket:
    def send(self, message):
        json.loads(message)


class Tests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.fixture_tmp.name)
        cls.source = cls.root / 'source.mp4'
        result = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=30',
                                 '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1',
                                 '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                                 '-c:a', 'aac', '-threads', '1', str(cls.source)], capture_output=True)
        if result.returncode:
            raise RuntimeError('Cannot create test fixture')
        cls.package = cls.root / 'watch.tar'
        cell.prepare_watch_hd(ProgressSocket(), {'duration': 1, 'audio': 0, 'output_limit': 64*1024**2}, cls.source, cls.package)

    @classmethod
    def tearDownClass(cls):
        cls.fixture_tmp.cleanup()

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_production_cell_preparation_and_media_validation(self):
        cache = await validate_package(self.package, self.folder, 1)
        self.assertEqual(cache['height'], 720)
        self.assertEqual(cache['fps'], 30)
        self.assertTrue((self.folder/cache['video']).is_file())
        self.assertTrue((self.folder/cache['audio']).is_file())

    async def test_invalid_duration_leaves_no_cache(self):
        with self.assertRaises(CacheError):
            await validate_package(self.package, self.folder, 100)
        self.assertFalse(list(self.folder.iterdir()))

    async def test_malformed_archive_is_not_extracted(self):
        for bad_name in ('../escape', '/tmp/escape', 'extra.txt'):
            with self.subTest(name=bad_name):
                path = self.root / 'bad.tar'
                with tarfile.open(path, 'w') as archive:
                    entry = tarfile.TarInfo(bad_name)
                    entry.size = 1
                    archive.addfile(entry, io.BytesIO(b'x'))
                with self.assertRaises(CacheError):
                    await validate_package(path, self.folder, 1)
                self.assertFalse(list(self.folder.iterdir()))

    async def test_hash_mismatch_is_rejected_and_cleaned(self):
        corrupted = self.root/'corrupt.tar'
        with tarfile.open(self.package, 'r:') as original, tarfile.open(corrupted, 'w') as output:
            for member in original.getmembers():
                data = original.extractfile(member).read()
                if member.name == 'manifest.json':
                    manifest = json.loads(data)
                    manifest['video_sha256'] = '0'*64
                    data = json.dumps(manifest).encode()
                entry = tarfile.TarInfo(member.name)
                entry.size = len(data)
                output.addfile(entry, io.BytesIO(data))
        with self.assertRaises(CacheError):
            await validate_package(corrupted, self.folder, 1)
        self.assertFalse(list(self.folder.iterdir()))


if __name__ == '__main__':
    unittest.main(verbosity=2)
