import asyncio,time
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,patch
import bot,test_bot,playback_lifecycle as life

class PauseTests(IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown

    async def test_repeated_pause_and_failed_resume_do_not_extend_window(self):
        a=self.app;life.set_paused(a,True);deadline=a.pause_deadline
        self.assertAlmostEqual(deadline-time.monotonic(),1800,delta=.1)
        life.set_paused(a,True);self.assertEqual(a.pause_deadline,deadline)
        a.pause_deadline=time.monotonic()-1
        with self.assertRaisesRegex(bot.UserError,'30-minute'):life.check_resume(a)
        life.set_paused(a,False);self.assertIsNone(a.pause_deadline)
        life.set_paused(a,True);self.assertGreater(a.pause_deadline,deadline-.1)

    async def test_expiry_cleans_up_real_job_without_cancelling_colab(self):
        a=self.app;path=self.downloads/'movie.mp4';path.write_bytes(b'fixture')
        a.state.update(stream_mode='watch',watch_quality='180p',group=-100123)
        a.probe=AsyncMock(return_value=({}, {},100));a.resolve_group=AsyncMock(return_value=(AsyncMock(),NS(title='Local')))
        a.prepare_stream_slot=AsyncMock();a.end_owned_call=AsyncMock();a.terminate_ffmpeg=AsyncMock();a.gpu.cancel=AsyncMock()
        async def publisher(*args,**kwargs):
            a.position=62.4;life.set_paused(a,True)
            await asyncio.Event().wait()
        a.watch.publish=AsyncMock(side_effect=publisher)
        with patch.object(life,'PAUSE_TIMEOUT',.04),patch.object(life,'POLL',.005),patch('group_controls.update',AsyncMock()):
            a.job=asyncio.create_task(a.run_job(None,{'file':path.name,'name':'Movie','duration':100}))
            await asyncio.wait_for(a.job,1)
        self.assertTrue(a.pause_expired);self.assertTrue(a.watch_resume_expired)
        self.assertIsNone(a.playback_id);self.assertIsNone(a.stream_info)
        self.assertFalse(a.busy);self.assertTrue(path.exists());a.gpu.cancel.assert_not_awaited()

    async def test_old_watchdog_cannot_cancel_replacement_job(self):
        a=self.app;a.playback_id='old';life.set_paused(a,True,timeout=0)
        old=asyncio.create_task(asyncio.Event().wait());new=asyncio.create_task(asyncio.Event().wait())
        a.playback_id='new';a.job=new
        await life.watchdog(a,old,'old')
        self.assertFalse(old.cancelled());self.assertFalse(new.cancelled())
        old.cancel();await asyncio.gather(old,return_exceptions=True)

    async def test_expired_buttons_cannot_resume_before_watchdog_cleanup(self):
        from playback_controls import callback
        a=self.app;a.playback_id='token';a.playback_ctl=AsyncMock()
        a.job=asyncio.create_task(asyncio.Event().wait());life.set_paused(a,True,timeout=0)
        with self.assertRaisesRegex(bot.UserError,'expired'):await callback(a,'token','toggle')
        a.playback_ctl.assert_not_awaited()
