import asyncio,subprocess,json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,patch
import bot,test_bot,rtmp_player,unified_media
from playback_controls import callback

class ControlsTests(IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    async def test_stale_and_overlapping_commands_cannot_apply(self):
        app=self.app;app.playback_id='new';app.playback_ctl=AsyncMock();app.job=asyncio.create_task(asyncio.Event().wait())
        with self.assertRaises(bot.UserError):await callback(app,'old','toggle')
        await app.audio_lock.acquire()
        try:
            with self.assertRaises(bot.UserError):await callback(app,'new','toggle')
        finally:app.audio_lock.release()
        app.playback_ctl.assert_not_awaited()

    async def test_real_rtmp_pause_seek_resume_and_track(self):
        p=self.downloads;source=p/'source.mkv';out=p/'movie.mkv'
        r=await asyncio.to_thread(subprocess.run,['ffmpeg','-v','error','-f','lavfi','-i','color=s=128x96:r=30:d=30',
            '-f','lavfi','-i','sine=frequency=440:duration=30','-f','lavfi','-i','sine=frequency=880:duration=30',
            '-map','0:v','-map','1:a','-map','2:a','-c:v','libx264','-preset','ultrafast','-threads','1','-c:a','aac',str(source)],capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        r=await asyncio.to_thread(subprocess.run,unified_media.command(source,out,[{},{}],encoder='libx264'),capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        meta=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(out)]))
        video=meta['streams'][0];audios=[s for s in meta['streams'] if s['codec_name']=='aac']
        self.app.stream_audio=1;self.app.state['audio']=0;self.app.status_message=test_bot.FakeMessage();self.app.stream_info={'file':out.name,'name':'Controls'}
        self.app.playback_id='new'
        original=asyncio.create_subprocess_exec;launches=[]
        async def spawn(*args,**kwargs):
            if args[-1]=='rtmp://test/live':
                args=list(args);launches.append(args);args[-1]=str(p/f'rtmp-{len(launches)}.flv');args.insert(3,'-y')
            return await original(*args,**kwargs)
        with patch.object(asyncio,'create_subprocess_exec',side_effect=spawn):
            self.app.job=asyncio.create_task(rtmp_player.publish(self.app,self.app.stream_info,SimpleNamespace(title='Local'),video,audios,30,'rtmp://test/live','private'))
            for _ in range(200):
                if self.app.phase=='streaming':break
                if self.app.job.done():await self.app.job
                await asyncio.sleep(.05)
            self.assertEqual(self.app.stream_audio,1)
            await callback(self.app,'new','toggle');self.assertTrue(self.app.playback_paused)
            position=self.app.position;await asyncio.sleep(.6)
            self.assertLess(abs(self.app.position-position),.6)
            await self.app.audio_switch(0)
            await callback(self.app,'new','forward');self.assertTrue(self.app.playback_paused)
            await callback(self.app,'new','toggle');self.assertFalse(self.app.playback_paused)
            await asyncio.sleep(.6)
            await callback(self.app,'new','back')
            self.assertEqual(self.app.stream_audio,0)
            self.assertGreaterEqual(len(launches),4)
            for args in launches:
                self.assertEqual(args[args.index('-c:a')+1],'copy','prepared AAC must keep its encoded quality')
                self.assertNotIn('-filter_complex',args)
            self.assertEqual(launches[-1][launches[-1].index('-map',launches[-1].index('-map')+1)+1],f'0:{audios[0]["index"]}')
            self.assertFalse(self.app.job.done())
            self.app.job.cancel();await asyncio.gather(self.app.job,return_exceptions=True)

    async def test_watch_real_pipes_pause_seek_fast_audio_and_cleanup(self):
        import os,time
        p=self.downloads;source=p/'source.mkv';out=p/'movie.mkv'
        r=await asyncio.to_thread(subprocess.run,['ffmpeg','-v','error','-f','lavfi','-i','color=s=128x96:r=30:d=30',
            '-f','lavfi','-i','sine=frequency=440:duration=30','-f','lavfi','-i','sine=frequency=880:duration=30',
            '-map','0:v','-map','1:a','-map','2:a','-c:v','libx264','-preset','ultrafast','-threads','1','-c:a','aac',str(source)],capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        r=await asyncio.to_thread(subprocess.run,unified_media.command(source,out,[{},{}],encoder='libx264'),capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        app=self.app;app.stream_audio=1;app.state['audio']=0;app.state['account_id']=42;app.playback_id='new';app.stream_duration=30
        app.stream_info={'file':out.name,'name':'Watch controls','duration':30,'unified':True,'width':128,'height':96}
        app.status_message=test_bot.FakeMessage();app.watch.prepare_call=AsyncMock();app.existing_call=AsyncMock(return_value=bot.types.InputGroupCall(1,2))
        original=asyncio.create_subprocess_exec
        async def spawn(*args,**kwargs):
            harness=str(bot.ROOT/'control-test-linux')
            is_publisher=any(str(a).endswith('unified-publisher/packetizer-linux') for a in args)
            if is_publisher:
                args=(args[0],args[1],harness,'-test.run=TestPipeHarness')
                kwargs['env']={**kwargs.get('env',os.environ),'WATCH_PIPE_TEST':'1'}
            proc=await original(*args,**kwargs)
            if is_publisher:
                readline=proc.stdout.readline
                async def filtered():
                    while True:
                        line=await readline()
                        if not line or line.startswith(b'{'):return line
                proc.stdout.readline=filtered
            return proc
        client=AsyncMock()
        with patch.object(asyncio,'create_subprocess_exec',side_effect=spawn):
            app.job=asyncio.create_task(unified_media.publish(app,client,SimpleNamespace(title='Local'),app.stream_info))
            for _ in range(300):
                if app.playback_ctl and app.position>=1:break
                if app.job.done():await app.job
                await asyncio.sleep(.05)
            self.assertEqual(app.stream_audio,1,'preferences must not change live English track')
            pid=app.proc.pid
            await callback(app,'new','toggle');position=app.position
            await asyncio.sleep(.6);self.assertAlmostEqual(app.position,position,delta=.05)
            began=time.monotonic();await app.audio_switch(0)
            self.assertLess(time.monotonic()-began,5);self.assertEqual(app.stream_audio,0)
            await callback(app,'new','forward');self.assertTrue(app.playback_paused)
            self.assertGreaterEqual(app.position,4)
            await callback(app,'new','toggle');await asyncio.sleep(.6)
            await callback(app,'new','back')
            self.assertEqual(app.proc.pid,pid,'Watch publisher must not restart')
            self.assertEqual(app.stream_audio,0)
            # Losing Telegram's publisher binding must preserve the job and
            # reconnect its real FFmpeg pipes only after an explicit Play.
            from watch_recovery import WatchInterrupted
            app.watch_interruption=WatchInterrupted(12.3,bot.types.InputGroupCall(1,2),(111,222))
            await app.terminate_ffmpeg()
            for _ in range(200):
                if app.phase=='watch_waiting':break
                if app.job.done():await app.job
                await asyncio.sleep(.05)
            self.assertEqual(app.phase,'watch_waiting');self.assertEqual(app.position,12.3)
            await asyncio.sleep(.3);self.assertEqual(app.proc.pid,pid,'rejoined without Play')
            client.return_value=SimpleNamespace(call=SimpleNamespace(rtmp_stream=False,schedule_date=None),participants=[])
            await callback(app,'new','toggle')
            self.assertNotEqual(app.proc.pid,pid);self.assertFalse(app.playback_paused)
            self.assertGreaterEqual(app.position,12.3);self.assertLess(app.position,14.3)
            self.assertEqual(app.stream_audio,0)
            self.assertFalse(any(isinstance(call.args[0],bot.functions.phone.LeaveGroupCallPresentationRequest) for call in client.await_args_list))
            app.job.cancel();await asyncio.gather(app.job,return_exceptions=True)
        self.assertFalse(list(p.glob('watch-unified-*')))
