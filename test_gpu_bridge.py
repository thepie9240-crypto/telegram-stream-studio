import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import bot
from gpu_bridge import GpuBridge, GpuError, BLOCK
from test_bot import FakeBot, FakeMessage
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.downloads = self.data / 'downloads'
        self.downloads.mkdir()
        self.patches = [patch.object(bot, 'DATA', self.data), patch.object(bot, 'DOWNLOADS', self.downloads)]
        for p in self.patches:
            p.start()
        self.app = bot.StreamBot()
        self.app.bot.session.close()
        self.app.bot = FakeBot()
        self.app.state['owner'] = 42
        self.app.status_message = FakeMessage()
        self.bridge = GpuBridge(self.app, port=0)
        self.bridge.ticket = lambda token, **kwargs: 'test-ticket-not-a-real-key'
        await self.bridge.start()
        self.source = self.downloads / 'source.mp4'
        result = await asyncio.to_thread(subprocess.run, [
            'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=25',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1',
            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-threads', '1', str(self.source)], capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.info = {'file': self.source.name, 'name': 'Original <clip>.mp4', 'size': self.source.stat().st_size}
        self.app.state['last'] = self.info
        self.task = asyncio.create_task(self.bridge.encode(self.info))
        for _ in range(500):
            if self.bridge.active:
                break
            if self.task.done():
                await self.task
            await asyncio.sleep(0.01)
        self.assertIsNotNone(self.bridge.active)

    async def asyncTearDown(self):
        if not self.task.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self.bridge.close()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def open_valid(self):
        ws = await connect(f'ws://127.0.0.1:{self.bridge.port}', proxy=None, compression=None)
        await ws.send(json.dumps({'token': self.bridge.active['token']}))
        metadata = json.loads(await ws.recv())
        self.assertEqual(metadata['type'], 'job')
        await ws.send(json.dumps({'type': 'download'}))
        begin = json.loads(await ws.recv())
        self.assertEqual(begin['type'], 'download_begin')
        contents = bytearray()
        while True:
            data = await ws.recv()
            if isinstance(data, str):
                end = json.loads(data)
                self.assertEqual(end['sha256'], hashlib.sha256(contents).hexdigest())
                break
            contents.extend(data)
        self.assertEqual(contents, self.source.read_bytes())
        return ws

    async def test_full_transfer_validation_and_original_preserved(self):
        self.app.state['stream_mode'] = 'watch'
        ws = await self.open_valid()
        async with connect(f'ws://127.0.0.1:{self.bridge.port}', proxy=None) as duplicate:
            await duplicate.send(json.dumps({'token': self.bridge.active['token']}))
            with self.assertRaises(ConnectionClosed):
                await duplicate.recv()
        data = self.source.read_bytes()
        await ws.send(json.dumps({'type': 'progress', 'seconds': 0.8, 'speed': '10x'}))
        await ws.send(json.dumps({'type': 'upload_begin', 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}))
        self.assertEqual(json.loads(await ws.recv())['type'], 'upload_ready')
        for offset in range(0, len(data), BLOCK):
            await ws.send(data[offset:offset + BLOCK])
        self.assertEqual(json.loads(await ws.recv())['type'], 'validating')
        self.assertEqual(json.loads(await ws.recv())['type'], 'complete')
        encoded = await self.task
        self.assertEqual(self.app.video_path(encoded).read_bytes(), data)
        self.assertTrue(self.source.exists())
        self.assertEqual(encoded['original'], self.source.name)
        self.assertEqual(self.app.state['audio'], 0)
        self.assertEqual(self.app.state['stream_mode'], 'rtmp')
        self.assertIsNone(self.bridge.active)
        await ws.close()

    async def test_invalid_and_expired_tickets(self):
        for token in ('wrong', self.bridge.active['token']):
            if token != 'wrong':
                self.bridge.active['expires'] = time.monotonic() - 1
            async with connect(f'ws://127.0.0.1:{self.bridge.port}', proxy=None) as ws:
                await ws.send(json.dumps({'token': token}))
                with self.assertRaises(ConnectionClosed):
                    await ws.recv()
        self.assertFalse(self.bridge.active['connected'])

    async def test_corrupt_upload_not_accepted(self):
        ws = await self.open_valid()
        data = self.source.read_bytes()
        await ws.send(json.dumps({'type': 'upload_begin', 'size': len(data), 'sha256': '0' * 64}))
        await ws.recv()
        await ws.send(data)
        with self.assertRaises(GpuError):
            await self.task
        self.assertEqual(self.app.state['last'], self.info)
        self.assertTrue(self.source.exists())
        self.assertFalse(list(self.downloads.glob('*.part')))
        await ws.close()

    async def test_stop_closes_connection_without_deleting_source(self):
        ws = await self.open_valid()
        self.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.task
        with self.assertRaises(ConnectionClosed):
            await ws.recv()
        self.assertTrue(self.source.exists())
        self.assertIsNone(self.bridge.active)

    async def test_hd_upload_enables_720_without_replacing_original(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.task = asyncio.create_task(self.bridge.encode({**self.info, '_gpu_kind': 'watch_hd'}))
        for _ in range(500):
            if self.bridge.active:
                break
            await asyncio.sleep(0.01)
        import colab_one_cell as cell
        from test_hd_cache import ProgressSocket
        colab = self.data/'colab'
        colab.mkdir()
        package = colab/'watch.tar'
        await asyncio.to_thread(cell.prepare_watch_hd, ProgressSocket(),
                                {'duration': 1, 'audio': 0, 'output_limit': 64*1024**2}, self.source, package)
        ws = await self.open_valid()
        data = package.read_bytes()
        await ws.send(json.dumps({'type': 'upload_begin', 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}))
        self.assertEqual(json.loads(await ws.recv())['type'], 'upload_ready')
        for offset in range(0, len(data), BLOCK):
            await ws.send(data[offset:offset+BLOCK])
        self.assertEqual(json.loads(await ws.recv())['type'], 'validating')
        self.assertEqual(json.loads(await ws.recv())['type'], 'complete')
        result = await self.task
        self.assertEqual(result['file'], self.info['file'])
        self.assertTrue(self.source.is_file())
        self.assertEqual(result['watch_hd']['fps'], 30)
        self.assertEqual(self.app.state['watch_quality'], '720p')
        self.assertEqual(self.app.state['stream_mode'], 'watch')
        self.assertTrue((self.downloads/result['watch_hd']['video']).is_file())
        await ws.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
