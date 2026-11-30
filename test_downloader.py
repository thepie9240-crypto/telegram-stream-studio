import asyncio
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from downloader import download_video, CHUNK_SIZE


class Iterator:
    def __init__(self, client, kwargs):
        self.client = client
        self.kwargs = kwargs
        self.offset = kwargs['offset']
        self.remaining = kwargs['limit']
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.remaining:
            raise StopAsyncIteration
        self.client.active += 1
        self.client.maximum = max(self.client.maximum, self.client.active)
        try:
            # Deliberately return chunks out of order.
            await asyncio.sleep(0.003 * (4 - self.offset // CHUNK_SIZE % 4))
            if self.client.fail and self.offset >= CHUNK_SIZE:
                raise RuntimeError('simulated network failure')
            if self.client.block:
                await asyncio.sleep(100)
            data = self.client.payload[self.offset:self.offset + CHUNK_SIZE]
            self.offset += self.kwargs['stride']
            self.remaining -= 1
            return data
        finally:
            self.client.active -= 1

    async def close(self):
        self.closed = True


class Client:
    def __init__(self, payload, *, fail=False, block=False):
        self.payload = payload
        self.fail = fail
        self.block = block
        self.active = self.maximum = 0
        self.iterators = []

    def iter_download(self, message, **kwargs):
        iterator = Iterator(self, kwargs)
        self.iterators.append(iterator)
        return iterator


class Tests(unittest.IsolatedAsyncioTestCase):
    async def test_out_of_order_hash_and_bounded_workers(self):
        payload = bytes(range(251)) * (CHUNK_SIZE * 9 // 251) + b'end'
        client = Client(payload)
        progress = []

        async def report(current, total):
            progress.append(current)

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'video.part'
            await download_video(client, SimpleNamespace(document=SimpleNamespace(size=len(payload))), path, report,
                                 progress_interval=0.01)
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(payload).digest())
        self.assertGreater(client.maximum, 1)
        self.assertLessEqual(client.maximum, 4)
        self.assertEqual(progress[-1], len(payload))
        self.assertEqual(progress, sorted(progress))
        self.assertTrue(all(i.closed for i in client.iterators))

    async def test_failure_cancels_all_workers(self):
        client = Client(b'x' * (CHUNK_SIZE * 8), fail=True)

        async def report(*args):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(RuntimeError):
                await download_video(client, SimpleNamespace(document=SimpleNamespace(size=len(client.payload))),
                                     Path(temporary) / 'video.part', report)
        self.assertEqual(client.active, 0)
        self.assertTrue(all(i.closed for i in client.iterators))

    async def test_cancellation_closes_iterators(self):
        client = Client(b'x' * (CHUNK_SIZE * 8), block=True)

        async def report(*args):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            task = asyncio.create_task(download_video(client, SimpleNamespace(document=SimpleNamespace(size=len(client.payload))),
                                                      Path(temporary) / 'video.part', report))
            await asyncio.sleep(0.03)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(client.active, 0)
        self.assertTrue(all(i.closed for i in client.iterators))

    async def test_small_file_and_ui_failure(self):
        client = Client(b'hello video')

        async def report(*args):
            raise RuntimeError('UI unavailable')

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'video.part'
            await download_video(client, SimpleNamespace(document=SimpleNamespace(size=len(client.payload))), path, report)
            self.assertEqual(path.read_bytes(), client.payload)
        self.assertEqual(len(client.iterators), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
