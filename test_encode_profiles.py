import asyncio,unittest,tempfile,subprocess,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import encode_profiles as profiles
from studio_client import encode_command

class BudgetTests(unittest.TestCase):
    def test_combined_budget_includes_all_audio(self):
        for both in (False,True):
            plan=profiles.budget(100*1024**2,1200,2,both)
            rate=plan['h264']+plan['vp8']+plan['audio']*plan['audio_streams']
            self.assertLessEqual(rate*1200/8,100*1024**2)
            self.assertEqual(plan['audio_streams'],4 if both else 2)
            self.assertLess(profiles.corrected(plan,150*1024**2,1200)['h264'],plan['h264'])

    def test_normal_graph_stays_normal_and_size_profile_targets_rates(self):
        args=(Path('source'),Path('output'),Path('video'),Path('audio'),0)
        normal=encode_command(*args)
        self.assertIn('3000k',normal);self.assertIn('22',normal)
        plan=profiles.budget(10*1024**2,30,2,True)
        size=encode_command(*args,size_plan=plan,audio_tracks=[{},{}])
        self.assertNotIn('-cq',size);self.assertNotIn('-crf',size)
        self.assertIn(str(plan['vp8']),size);self.assertIn('0:a:1',size)

    def test_real_size_profile_encodes_two_audio_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);source=p/'source.mkv'
            result=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=320x180:r=30:d=3',
                '-f','lavfi','-i','sine=duration=3','-map','0:v','-map','1:a','-c:v','libx264','-preset','ultrafast','-crf','16','-c:a','aac',str(source)],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            plan=profiles.budget(source.stat().st_size,3,1,True)
            cmd=encode_command(source,p/'out.mp4',p/'video.ivf',p/'audio.ogg',0,encoder='libx264',audio_tracks=[{}],size_plan=plan)
            result=subprocess.run(cmd,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr.decode()[-1000:])
            for name in ('out.mp4','video.ivf','audio.ogg'):self.assertGreater((p/name).stat().st_size,100)

class MenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_connected_idle_mode_switch_without_disconnect(self):
        active={'ready':True,'job':None}
        app=SimpleNamespace(state={},gpu=SimpleNamespace(active=active),accept_lock=asyncio.Lock(),persist=lambda:None,send=AsyncMock())
        await profiles.select(app,'normal');self.assertEqual(app.state['encode_mode'],'normal')
        await profiles.select(app,'high');self.assertEqual(app.state['encode_mode'],'high')
        await profiles.select(app,'low');self.assertEqual(app.state['encode_mode'],'low')
        await profiles.select(app,'same_size');self.assertIs(app.gpu.active,active)
        app.gpu.active['job']={'stage':'encoding'}
        with self.assertRaises(Exception):await profiles.select(app,'normal')
        self.assertEqual(app.state['encode_mode'],'low')

class BotMenuTests(unittest.IsolatedAsyncioTestCase):
    import test_bot
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown

    async def test_default_and_inline_switch_on_connected_worker(self):
        import test_bot
        self.assertEqual(self.app.state['encode_mode'],'normal')
        active={'ready':True,'job':None};self.app.gpu.active=active
        message=test_bot.FakeMessage();message.id=778
        event=SimpleNamespace(sender_id=42,is_private=True,chat_id=42,data=b'encode',answer=AsyncMock(),get_message=AsyncMock(return_value=message))
        await self.app.callback(event);self.assertIn('RE ENCODE QUALITY',message.text)
        event.data=b'encode_high';await self.app.callback(event);self.assertEqual(self.app.state['encode_mode'],'high')
        event.data=b'encode_low';await self.app.callback(event);self.assertEqual(self.app.state['encode_mode'],'low')
        event.data=b'encode_normal';await self.app.callback(event)
        self.assertEqual(self.app.state['encode_mode'],'normal')
        self.assertIs(self.app.gpu.active,active)
        self.assertFalse(self.app.bot.messages)
