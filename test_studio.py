import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telethon import types
from websockets.asyncio.client import connect
import studio_bridge
from studio_bridge import StudioBridge, GpuError, runtime_bundle
from studio_client import encode_command, package_hd
from subtitle_tools import merge_sinhala_marks, prepare_subtitle, read_text_file, prep_ass
from video_library import migrate, add, find, drop


class LibraryTests(unittest.TestCase):
    def test_migration_preserves_movie_and_fifteen_slot_limit(self):
        state = {'last': {'name': 'old', 'file': 'old.mp4', 'watch_hd': {'video': 'old.ivf'}}, 'auto': True}
        migrate(state)
        identifier = state['last']['id']
        migrate(state)
        self.assertEqual(identifier, state['last']['id'])
        self.assertFalse(state['auto'])
        for i in range(14):
            add(state, {'file': f'{i}.mp4'})
        with self.assertRaises(ValueError):
            add(state, {'file': 'sixteenth.mp4'})
        self.assertEqual(find(state, identifier)['watch_hd']['video'], 'old.ivf')
        selected = state['last']['id']
        drop(state, selected)
        self.assertIsNotNone(state['last'])
        self.assertIsNone(find(state, selected))
        add(state, {'file': 'new.mp4'})
        self.assertEqual(len(state['videos']), 15)

    def test_karaoke_clusters_and_encoding(self):
        self.assertEqual(merge_sinhala_marks('ක{\\k20}ා'), 'කා{\\k20}')
        self.assertEqual(merge_sinhala_marks('ක්\u200d{\\k30}ර'), 'ක්\u200dර{\\k30}')
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'sub.srt'
            p.write_text('සිංහල', encoding='utf-16')
            self.assertEqual(read_text_file(p), 'සිංහල')
            p.write_bytes(b'\x81\xff\x91')
            with self.assertRaises(ValueError):
                read_text_file(p)

    def test_runtime_contains_only_expected_source(self):
        import io, zipfile
        one, two = runtime_bundle(), runtime_bundle()
        self.assertEqual(hashlib.sha256(one).digest(), hashlib.sha256(two).digest())
        with zipfile.ZipFile(io.BytesIO(one)) as archive:
            self.assertEqual(set(archive.namelist()), set(studio_bridge.RUNTIME_FILES))
            self.assertNotIn(b'BOT_TOKEN=', b''.join(archive.read(n) for n in archive.namelist()))

    def test_ass_font_spacing_and_inline_karaoke_fixes(self):
        text = ('[V4+ Styles]\nFormat: Name, Fontname, Spacing\nStyle: Default,Missing Font,4\n'
                '[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n'
                'Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\\fsp4\\fnMissing}ක{\\k20}ා\n')
        with tempfile.TemporaryDirectory() as temporary:
            source, target = Path(temporary) / 'source.ass', Path(temporary) / 'prepared.ass'
            source.write_text(text, encoding='utf-8')
            with patch('subtitle_tools.installed_families', return_value={'noto sans', 'noto sans sinhala'}):
                _, merged = prep_ass(source, target)
            result = target.read_text(encoding='utf-8')
            self.assertIn('Style: Default,Noto Sans Sinhala,0', result)
            self.assertIn('\\fsp0\\fnNoto Sans Sinhala', result)
            self.assertIn('කා{\\k20}', result)
            self.assertEqual(merged, 1)


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.app = SimpleNamespace(state={'owner': 42, 'audio': 0, 'videos': [], 'last': None},
                                   send=AsyncMock(), panel=AsyncMock(), persist=lambda: None,
                                   bot=SimpleNamespace(get_input_entity=AsyncMock(return_value=types.InputPeerUser(42, 99))))
        self.bridge = StudioBridge(self.app, port=0)
        self.root_patch = patch.object(studio_bridge, 'ROOT', self.folder)
        # runtime bundle uses real source; only the job destination is overridden later.
        await self.bridge.start()
        self.bundle_hash = hashlib.sha256(runtime_bundle()).digest()
        self.bridge.active = {'token': 'test-token', 'bundle': runtime_bundle(), 'expires': time.monotonic() + 100,
                              'queue': asyncio.Queue(maxsize=1), 'used': False, 'ws': None,
                              'ready': False, 'job': None, 'kind': 'both'}
        self.url = f'ws://127.0.0.1:{self.bridge.port}'

    async def asyncTearDown(self):
        await self.bridge.close()
        self.tmp.cleanup()

    async def handshake(self, ws):
        await ws.send(json.dumps({'token': 'test-token', 'version': 2}))
        runtime = json.loads(await ws.recv())
        self.assertEqual(runtime['type'], 'runtime')
        self.assertEqual(hashlib.sha256(base64.b64decode(runtime['bundle'])).digest(), self.bundle_hash)
        await ws.send(json.dumps({'type': 'ready', 'gpu': 'Tesla T4', 'encode_profiles': 1,'quality_profiles':3}))
        self.assertEqual(json.loads(await ws.recv())['type'], 'ready')
        self.assertTrue(self.bridge.ready)

    async def test_invalid_ticket_does_not_revoke_valid_session(self):
        original = self.bridge.active
        async with connect(self.url) as ws:
            await ws.send(json.dumps({'token': 'wrong'}))
            await ws.wait_closed()
        self.assertIs(self.bridge.active, original)

    async def test_disconnect_clears_ready(self):
        async with connect(self.url) as ws:
            await self.handshake(ws)
        for _ in range(30):
            if self.bridge.active is None:
                break
            await asyncio.sleep(.02)
        self.assertFalse(self.bridge.ready)

    async def test_replayed_ticket_cannot_cancel_first_client(self):
        async with connect(self.url) as first:
            await self.handshake(first)
            async with connect(self.url) as second:
                await second.send(json.dumps({'token': 'test-token'}))
                await second.wait_closed()
            self.assertTrue(self.bridge.ready)

    async def test_corrupt_output_never_enters_library(self):
        self.root_patch.start()
        (self.folder / 'data' / 'downloads').mkdir(parents=True)
        try:
            with patch.dict(os.environ, {'API_ID': '1', 'API_HASH': 'fake', 'BOT_TOKEN': 'fake'}):
                async with connect(self.url) as ws:
                    await self.handshake(ws)
                    job = await self.bridge.submit(SimpleNamespace(id=1, document=SimpleNamespace(size=100, id=2)), 'clip.mkv')
                    await ws.recv()
                    await ws.send(json.dumps({'type': 'approve'}))
                    await ws.recv()
                    await ws.send(json.dumps({'type': 'downloaded', 'duration': 1}))
                    for _ in range(50):
                        if job['stage'] == 'subtitle_choice': break
                        await asyncio.sleep(.01)
                    await self.bridge.choose_subtitle(identifier=job['id'])
                    await ws.recv()
                    await ws.send(json.dumps({'type': 'upload_begin', 'artifact': 'mp4', 'size': 3, 'sha256': '0' * 64}))
                    self.assertEqual(json.loads(await ws.recv())['type'], 'upload_ready')
                    await ws.send(b'bad')
                    self.assertEqual(json.loads(await ws.recv())['type'], 'error')
                    with self.assertRaises(GpuError):
                        await job['future']
                self.assertFalse(self.app.state['videos'])
                self.assertFalse(list(job['folder'].iterdir()))
        finally:
            self.root_patch.stop()

    async def test_cancel_clears_job_and_connection(self):
        self.root_patch.start()
        (self.folder / 'data' / 'downloads').mkdir(parents=True)
        try:
            async with connect(self.url) as ws:
                await self.handshake(ws)
                job = await self.bridge.submit(SimpleNamespace(id=1, document=SimpleNamespace(size=100, id=2)), 'clip.mkv')
                await ws.recv()
                await self.bridge.cancel()
                await ws.wait_closed()
                self.assertTrue(job['future'].cancelled())
                self.assertFalse(self.bridge.ready)
                self.assertFalse(self.app.state['videos'])
        finally:
            self.root_patch.stop()

    async def test_full_dual_output_and_subtitles_single_graph(self):
        source = self.folder / 'source.mkv'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=gray:s=1280x720:r=30',
                        '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '2', '-c:v', 'libx264', '-preset', 'ultrafast',
                        '-c:a', 'aac', str(source)], check=True)
        subfile = self.folder / 'input.srt'
        subfile.write_text('1\n00:00:00,000 --> 00:00:01,900\nසිංහල අකුරු නිවැරදිව · English subtitles\n', encoding='utf-8')
        burn = prepare_subtitle(subfile, self.folder)
        mp4, video, audio = self.folder / 'encoded.mp4', self.folder / 'video.ivf', self.folder / 'audio.ogg'
        command = encode_command(source, mp4, video, audio, 0, burn, True, encoder='libx264')
        self.assertEqual(command[command.index('-filter_complex') + 1].count('ass=filename'), 1)
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        package = package_hd(self.folder)
        # Keep subtitle/font artifacts for visual QA outside the temp test folder.
        preview = os.environ.get('STUDIO_QA_FOLDER')
        if preview:
            import shutil
            Path(preview).mkdir(parents=True, exist_ok=True)
            shutil.copy(mp4, Path(preview) / 'subtitle-fixture.mp4')
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', '0.5', '-i', str(mp4), '-frames:v', '1',
                            str(Path(preview) / 'subtitle-preview.png')], check=True)
        self.root_patch.start()
        (self.folder / 'data' / 'downloads').mkdir(parents=True)
        try:
            with patch.dict(os.environ, {'API_ID': '1', 'API_HASH': 'fake', 'BOT_TOKEN': 'fake'}):
                async with connect(self.url) as ws:
                    await self.handshake(ws)
                    message = SimpleNamespace(id=7, document=SimpleNamespace(size=source.stat().st_size, id=123))
                    job = await self.bridge.submit(message, 'test.mkv')
                    observer = asyncio.create_task(self.bridge.await_result(job))
                    self.assertEqual(json.loads(await ws.recv())['type'], 'job')
                    await ws.send(json.dumps({'type': 'approve'}))
                    self.assertEqual(json.loads(await ws.recv())['type'], 'telegram_auth')
                    await ws.send(json.dumps({'type': 'downloaded', 'duration': 2}))
                    for _ in range(50):
                        if job['stage'] == 'subtitle_choice': break
                        await asyncio.sleep(.01)
                    # A stale Skip button cannot approve a new video's subtitle choice.
                    with self.assertRaises(GpuError):
                        await self.bridge.choose_subtitle(identifier='old-job')
                    self.app.bot.download_media = AsyncMock(return_value=subfile.read_bytes())
                    subtitle_message = SimpleNamespace(document=SimpleNamespace(size=subfile.stat().st_size),
                                                       file=SimpleNamespace(name='subtitle.srt'))
                    await self.bridge.choose_subtitle(subtitle_message)
                    self.assertEqual(json.loads(await ws.recv())['subtitle']['extension'], '.srt')
                    for path, kind in ((mp4, 'mp4'), (package, 'hd')):
                        content = path.read_bytes()
                        checksum = hashlib.sha256(content).hexdigest()
                        await ws.send(json.dumps({'type': 'upload_begin', 'artifact': kind,
                                                  'size': len(content), 'sha256': checksum}))
                        self.assertEqual(json.loads(await ws.recv())['type'], 'upload_ready')
                        for offset in range(0, len(content), 512 * 1024):
                            await ws.send(content[offset:offset + 512 * 1024])
                        self.assertEqual(json.loads(await ws.recv())['type'], 'validating')
                        self.assertEqual(json.loads(await ws.recv())['type'], 'artifact_saved')
                    await ws.send(json.dumps({'type': 'finish'}))
                    self.assertEqual(json.loads(await ws.recv())['type'], 'complete')
                    result = await asyncio.wait_for(job['future'], 5)
                    self.assertTrue(result.get('watch_hd'))
                    self.assertTrue((job['folder'] / result['file']).exists())
                    self.assertEqual(len(self.app.state['videos']), 1)
                    self.assertEqual(result['watch_hd']['source_file'], result['file'])
                    self.assertTrue(result['subtitle_burned'])
                    await observer
                    self.assertTrue(self.bridge.ready)
                    # A second video must work over the SAME socket after the first
                    # task's await_result cleanup (which used to close the socket).
                    second = await self.bridge.submit(message, 'second.mkv')
                    self.assertEqual(json.loads(await ws.recv())['type'],'job')
                    await ws.send(json.dumps({'type':'approve'}))
                    self.assertEqual(json.loads(await ws.recv())['type'],'telegram_auth')
                    await ws.send(json.dumps({'type':'downloaded','duration':2}))
                    for _ in range(50):
                        if second['stage']=='subtitle_choice': break
                        await asyncio.sleep(.01)
                    await self.bridge.choose_subtitle(identifier=second['id'])
                    await ws.recv()
                    for path,kind in ((mp4,'mp4'),(package,'hd')):
                        content=path.read_bytes()
                        await ws.send(json.dumps({'type':'upload_begin','artifact':kind,'size':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
                        self.assertEqual(json.loads(await ws.recv())['type'],'upload_ready')
                        for offset in range(0,len(content),512*1024):
                            await ws.send(content[offset:offset+512*1024])
                        self.assertEqual(json.loads(await ws.recv())['type'],'validating')
                        self.assertEqual(json.loads(await ws.recv())['type'],'artifact_saved')
                    await ws.send(json.dumps({'type':'finish'}))
                    self.assertTrue(json.loads(await ws.recv())['continue'])
                    await second['future']
                    self.assertEqual(len(self.app.state['videos']),2)
                    self.assertTrue(self.bridge.ready)
        finally:
            self.root_patch.stop()


if __name__ == '__main__':
    unittest.main()
