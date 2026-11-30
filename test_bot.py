"""Offline behavior tests. No Telegram messages or video chats are created."""
import asyncio
import contextlib
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import bot
from telethon import types


class FakeMessage:
    def __init__(self):
        self.text = ''
        self.edits = []

    async def edit(self, text, **kwargs):
        self.text = text
        self.edits.append(text)


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, who, text, **kwargs):
        self.messages.append(text)
        return FakeMessage()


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

    async def asyncTearDown(self):
        if self.app.preparation_task and not self.app.preparation_task.done():
            self.app.preparation_task.cancel()
            await asyncio.gather(self.app.preparation_task,return_exceptions=True)
        if self.app.busy:
            self.app.job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.app.job
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_owner_boundary(self):
        event = SimpleNamespace(is_private=True, sender_id=999, raw_text='/stop', respond=AsyncMock())
        self.app.stop = AsyncMock()
        await self.app.handle_message(event)
        self.app.stop.assert_not_called()
        event.respond.assert_awaited_once()

    async def test_pairing_requires_secret(self):
        self.app.state['owner'] = None
        event = SimpleNamespace(is_private=True, sender_id=42, raw_text='/start wrong', respond=AsyncMock(), delete=AsyncMock())
        await self.app.handle_message(event)
        self.assertIsNone(self.app.state['owner'])
        event.raw_text = '/start ' + bot.PAIRING_CODE
        await self.app.handle_message(event)
        self.assertEqual(self.app.state['owner'], 42)
        event.delete.assert_awaited_once()

    async def test_settings_encrypted_and_roundtrip(self):
        self.app.state['session'] = 'SECRET_SESSION'
        self.app.persist()
        self.assertNotIn(b'SECRET_SESSION', (self.data / 'settings.enc').read_bytes())
        self.assertEqual(bot.load_state()['session'], 'SECRET_SESSION')

    async def test_paths_cannot_escape(self):
        with self.assertRaises(bot.UserError):
            self.app.video_path({'file': '../outside.mkv'})

    async def test_video_metadata_goes_to_colab_without_vps_download(self):
        document = types.Document(id=1, access_hash=2, file_reference=b'', date=None,
                                  mime_type='video/mp4', size=128, dc_id=2,
                                  attributes=[types.DocumentAttributeFilename('../../clip.mp4')])
        source = SimpleNamespace(document=document)

        patcher = patch.object(bot, 'download_video', new_callable=AsyncMock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.gpu.submit = AsyncMock(return_value={'id': 'test'})
        self.app.run_studio = AsyncMock()
        await self.app.accept_video(source)
        await self.app.preparation_task
        self.app.gpu.submit.assert_awaited_once_with(source, '../../clip.mp4')
        bot.download_video.assert_not_awaited()
        self.assertFalse(list(self.downloads.iterdir()))
        self.assertEqual(self.app.run_studio.call_args.args[0]['id'],'test')

    async def test_stop_cleans_partial_download(self):
        started = asyncio.Event()
        info = {'name': 'test.mp4', 'file': 'test.mp4', 'size': 100}

        async def download(message, file, progress_callback):
            Path(file).write_bytes(b'partial')
            started.set()
            await asyncio.sleep(100)

        async def transfer(client, message, path, callback):
            await download(message, path, callback)
        patcher = patch.object(bot, 'download_video', side_effect=transfer)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.status_message = FakeMessage()
        self.app.job = asyncio.create_task(self.app.run_job(object(), info))
        await started.wait()
        await self.app.stop()
        self.assertFalse(list(self.downloads.iterdir()))
        self.assertEqual(self.app.phase, 'idle')
        self.assertFalse(self.app.busy)

    async def test_new_stream_waits_for_call_discard_confirmation(self):
        self.app.probe = AsyncMock(return_value=({'index': 0}, {'index': 1}, 10))
        client = AsyncMock()
        client.return_value = SimpleNamespace(call=types.GroupCall(id=123,access_hash=456,participants_count=2,unmuted_video_limit=0,version=1),participants=[])
        self.app.resolve_group = AsyncMock(return_value=(client, SimpleNamespace(title='Test')))
        self.app.existing_call = AsyncMock(return_value=types.InputGroupCall(123, 456))
        self.app.status_message = FakeMessage()
        await self.app.run_job(None, {'name': 'test.mp4', 'file': 'test.mp4', 'size': 0})
        self.assertTrue(all(isinstance(c.args[0],bot.functions.phone.DiscardGroupCallRequest) for c in client.await_args_list))
        self.assertIsNone(self.app.call)
        self.assertTrue(any('තහවුරු' in m for m in self.app.bot.messages))

    async def test_create_request_and_cancel_race(self):
        started = asyncio.Event()
        release = asyncio.Event()
        requests = []

        async def client(request):
            requests.append(request)
            # Serialization catches bad flags / positional arguments too.
            bytes(request)
            started.set()
            await release.wait()
            call = types.GroupCall(id=88, access_hash=99, participants_count=0,
                                   unmuted_video_limit=0, version=1, rtmp_stream=True)
            return SimpleNamespace(updates=[types.UpdateGroupCall(call)])

        task = asyncio.create_task(self.app.create_owned_call(client, types.InputPeerChat(10), 'Test'))
        await started.wait()
        task.cancel()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(requests[0].rtmp_stream)
        self.assertEqual(self.app.state['owned_call']['id'], 88)

    async def test_probe_real_h264_and_audio_selection(self):
        path = self.downloads / 'sample.mp4'
        command = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=25',
                   '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1',
                   '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                   '-c:a', 'aac', '-threads', '1', str(path)]
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True)
        self.assertEqual(result.returncode, 0)
        video, audio, duration = await self.app.probe(path)
        self.assertEqual(video['codec_name'], 'h264')
        self.assertEqual(audio['codec_name'], 'aac')
        self.assertGreater(duration, 0)
        self.app.state['audio'] = 1
        with self.assertRaises(bot.UserError):
            await self.app.probe(path)

    async def test_real_rtmp_sender_and_call_cleanup(self):
        path = self.downloads / 'sample.mkv'
        command = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=25',
                   '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '3',
                   '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                   '-c:a', 'eac3', '-threads', '1', str(path)]
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True)
        self.assertEqual(result.returncode, 0)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        destination = f'rtmp://127.0.0.1:{port}/live'
        received = self.downloads / 'received.flv'
        listener = await asyncio.create_subprocess_exec(
            'ffmpeg', '-v', 'error', '-listen', '1', '-i', destination + '/test-key',
            '-c', 'copy', '-f', 'flv', str(received),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        await asyncio.sleep(0.5)
        requests = []

        async def client(request):
            requests.append(request)
            if isinstance(request, bot.functions.phone.GetGroupCallStreamRtmpUrlRequest):
                return SimpleNamespace(url=destination, key='test-key')
            if isinstance(request, bot.functions.phone.CreateGroupCallRequest):
                call = types.GroupCall(id=77, access_hash=88, participants_count=0,
                                       unmuted_video_limit=0, version=1, rtmp_stream=True)
                return SimpleNamespace(updates=[types.UpdateGroupCall(call)])
            return True

        self.app.resolve_group = AsyncMock(return_value=(client, SimpleNamespace(title='Test group')))
        self.app.connect_user = AsyncMock(return_value=client)
        self.app.existing_call = AsyncMock(return_value=None)
        self.app.status_message = FakeMessage()
        try:
            await asyncio.wait_for(self.app.run_job(None, {'name': 'sample.mkv', 'file': 'sample.mkv', 'size': path.stat().st_size}), 30)
            await asyncio.wait_for(listener.communicate(), 10)
            self.assertTrue(received.is_file())
            video, audio, duration = await self.app.probe(received)
            self.assertEqual(video['codec_name'], 'h264')
            self.assertEqual(audio['codec_name'], 'aac')
            self.assertGreater(duration, 2)
            self.assertIsNone(self.app.call)
            self.assertTrue(any(isinstance(r, bot.functions.phone.DiscardGroupCallRequest) for r in requests))
            self.assertTrue(any('Video finished' in m for m in self.app.bot.messages), self.app.bot.messages)
            self.assertTrue(any('LIVE' in m for m in self.app.status_message.edits))
        finally:
            if listener.returncode is None:
                listener.kill()
                await listener.communicate()


if __name__ == '__main__':
    unittest.main(verbosity=2)
