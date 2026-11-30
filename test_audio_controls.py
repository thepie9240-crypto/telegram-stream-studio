import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
import bot,audio_controls
import test_bot
from video_library import add

class AudioControlsTests(IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown

    def video(self):
        return add(self.app.state,{'file':'test.mp4','name':'Dual Audio','size':100,'duration':60,'audio_tracks':[
            {'language':'eng','title':'English'},{'language':'jpn','title':'Japanese'}]})

    async def test_idle_selection_is_per_video(self):
        video=self.video()
        await audio_controls.select(self.app,video['id'],1)
        self.assertEqual(video['default_audio'],1)
        self.assertEqual(self.app.state['owner'],42)

    async def test_live_selection_awaits_ack_and_preserves_video(self):
        video=self.video();self.app.stream_info=video
        self.app.job=asyncio.create_task(asyncio.Event().wait())
        self.app.audio_switch=AsyncMock();self.app.position=123
        await audio_controls.select(self.app,video['id'],1)
        self.app.audio_switch.assert_awaited_once_with(1)
        self.assertEqual(self.app.position,123)
        self.assertFalse(self.app.job.done())
        self.app.audio_switch.side_effect=bot.UserError('failed')
        with self.assertRaises(bot.UserError):await audio_controls.select(self.app,video['id'],0)
        self.assertEqual(video['default_audio'],1)
        self.assertEqual(self.app.state['audio'],1)

    async def test_menu_changes_inline_and_back_works(self):
        video=self.video();message=test_bot.FakeMessage();message.id=983
        event=SimpleNamespace(sender_id=42,is_private=True,chat_id=42,data=('movie:'+video['id']).encode(),
            answer=AsyncMock(),get_message=AsyncMock(return_value=message))
        await self.app.callback(event)
        event.data=('audio_view:'+video['id']).encode();await self.app.callback(event)
        self.assertIn('AUDIO TRACK',message.text)
        event.data=('audio_pick:'+video['id']+':1').encode();await self.app.callback(event)
        self.assertEqual(video['default_audio'],1)
        event.data=b'nav_back';await self.app.callback(event)
        self.assertIn('Dual Audio',message.text)
        self.assertFalse(self.app.bot.messages)
