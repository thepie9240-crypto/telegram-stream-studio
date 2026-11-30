import asyncio, unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from test_bot import Tests as Fixtures

class Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=Fixtures.asyncSetUp
    asyncTearDown=Fixtures.asyncTearDown
    async def test_existing_stream_cancelled_without_cancelling_colab(self):
        path=self.downloads/'clip.mp4';path.write_bytes(b'video')
        self.app.state['videos']=[{'id':'new','name':'clip','file':'clip.mp4','size':5}]
        self.app.phase='streaming'
        self.app.job=asyncio.create_task(asyncio.sleep(100))
        old=self.app.job
        self.app.gpu.cancel=AsyncMock()
        self.app.run_job=AsyncMock()
        await self.app.callback(NS(sender_id=42,is_private=True,data=b'stream:new',answer=AsyncMock()))
        await self.app.job
        self.assertTrue(old.cancelled())
        self.app.run_job.assert_awaited_once()
        self.app.gpu.cancel.assert_not_awaited()

    async def test_processing_task_is_not_cancelled_by_stream(self):
        self.app.phase='encoding'
        self.app.job=asyncio.create_task(asyncio.sleep(100))
        old=self.app.job
        await self.app.callback(NS(sender_id=42,is_private=True,data=b'stream:new',answer=AsyncMock()))
        self.assertIs(self.app.job,old)
        self.assertFalse(old.cancelled())

    async def test_recovery_or_unknown_stream_phase_is_replaced(self):
        self.app.phase='unusual_stream_failure';self.app.stream_info={'file':'old.mkv'}
        self.app.playback_id='old';self.app.playback_paused=True
        self.app.job=asyncio.create_task(asyncio.Event().wait());old=self.app.job
        await self.app.replace_current_stream()
        self.assertTrue(old.cancelled());self.assertIsNone(self.app.playback_id)

    async def test_direct_mode_can_replace_paused_normal_stream(self):
        import direct_video
        path=self.downloads/'direct.mkv';path.write_bytes(b'video')
        self.app.state['videos']=[{'id':'new','file':path.name,'name':'Direct','direct':True}]
        self.app.phase='watch_waiting';self.app.job=asyncio.create_task(asyncio.Event().wait());old=self.app.job
        self.app.run_job=AsyncMock()
        await direct_video.launch(self.app,'new','watch');await self.app.job
        self.assertTrue(old.cancelled());self.app.run_job.assert_awaited_once()

    async def test_cleanup_phase_still_counts_as_stream_job(self):
        async def run_job():await asyncio.Event().wait()
        self.app.phase='idle';self.app.stream_info=None
        self.app.job=asyncio.create_task(run_job());old=self.app.job
        await self.app.replace_current_stream()
        self.assertTrue(old.cancelled())
