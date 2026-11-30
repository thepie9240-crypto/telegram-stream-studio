import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telethon import types, functions
from telethon import errors
from test_bot import FakeBot
import bot
from watch_mode import WatchError
from watch_worker import build_commands


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.downloads = self.data/'downloads'
        self.downloads.mkdir()
        self.patches = [patch.object(bot, 'DATA', self.data), patch.object(bot, 'DOWNLOADS', self.downloads)]
        for p in self.patches:
            p.start()
        self.app = bot.StreamBot()
        self.app.bot.session.close()
        self.app.bot = FakeBot()

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def test_existing_rtmp_is_not_overwritten(self):
        self.app.existing_call = AsyncMock(return_value=types.InputGroupCall(1, 2))
        client = AsyncMock(return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=True)))
        self.app.create_owned_call = AsyncMock()
        with self.assertRaises(WatchError):
            await self.app.watch.prepare_call(client, object(), {'name': 'test.mp4'})
        self.app.create_owned_call.assert_not_awaited()

    async def test_existing_normal_call_is_joined_without_recreation(self):
        self.app.existing_call = AsyncMock(return_value=types.InputGroupCall(1, 2))
        client = AsyncMock(return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=False, schedule_date=None)))
        self.app.create_owned_call = AsyncMock()
        created = await self.app.watch.prepare_call(client, object(), {'name': 'test.mp4'})
        self.assertFalse(created)
        self.app.create_owned_call.assert_not_awaited()

    async def test_watch_cleanup_preserves_group_conversation(self):
        self.app.call = {'id': 1, 'access_hash': 2, 'mode': 'watch'}
        self.app.state['owned_call'] = self.app.call
        self.app.connect_user = AsyncMock()
        await self.app.end_owned_call()
        self.app.connect_user.assert_not_awaited()
        self.assertIsNone(self.app.state['owned_call'])

    async def test_new_call_uses_normal_mode_and_allows_self_unmute(self):
        self.app.existing_call = AsyncMock(return_value=None)
        requests = []

        async def client(request):
            requests.append(request)
            bytes(request)
            if isinstance(request, functions.phone.CreateGroupCallRequest):
                call = types.GroupCall(id=1, access_hash=2, participants_count=0, unmuted_video_limit=0, version=1)
                return SimpleNamespace(updates=[types.UpdateGroupCall(call)])
            return True

        await self.app.watch.prepare_call(client, types.InputPeerChat(10), {'name': 'test.mp4'})
        self.assertFalse(requests[0].rtmp_stream)
        self.assertIsInstance(requests[1], functions.phone.ToggleGroupCallSettingsRequest)
        self.assertFalse(requests[1].join_muted)
        self.assertEqual(self.app.call['mode'], 'watch')

    async def test_source_path_is_a_single_escaped_argument_and_audio_is_selected(self):
        path = Path('/tmp/movie with spaces; $(never-run).mp4')
        sound, video = build_commands(path, audio=1)
        self.assertEqual(sound[sound.index('-i') + 1], str(path))
        self.assertEqual(video[video.index('-i') + 1], str(path))
        self.assertIn('0:a:1', sound)
        self.assertIn('0:v:0', video)
        self.assertIn('yuv420p', video)

    async def test_unchanged_unmute_setting_is_not_a_failure(self):
        self.app.existing_call = AsyncMock(return_value=None)

        async def create(*args, **kwargs):
            self.app.call = {'id': 1, 'access_hash': 2, 'mode': 'watch'}

        self.app.create_owned_call = create
        client = AsyncMock(side_effect=errors.GroupcallNotModifiedError(request=None))
        self.assertTrue(await self.app.watch.prepare_call(client, types.InputPeerChat(10), {'name': 'test.mp4'}))

    async def test_hd_missing_cache_does_not_create_a_group_call(self):
        self.app.state['watch_quality'] = '720p'
        self.app.existing_call = AsyncMock()
        with self.assertRaises(WatchError):
            await self.app.watch.publish(AsyncMock(), object(), {'file': 'movie.mp4'}, 10)
        self.app.existing_call.assert_not_awaited()

    async def test_hd_audio_change_requires_a_matching_preparation(self):
        self.app.state.update(watch_quality='720p', audio=1)
        self.app.existing_call = AsyncMock()
        info = {'file': 'movie.mp4', 'watch_hd': {'source_file': 'movie.mp4', 'audio_track': 0}}
        with self.assertRaises(WatchError):
            await self.app.watch.publish(AsyncMock(), object(), info, 10)
        self.app.existing_call.assert_not_awaited()


if __name__ == '__main__':
    unittest.main(verbosity=2)
