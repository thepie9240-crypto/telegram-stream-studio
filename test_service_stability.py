import asyncio,json,os,signal,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock,patch
import bot,test_bot,group_controls,library_store,service_health
from video_library import add,MAX_VIDEOS

class ServiceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown

    async def test_stale_pause_flags_are_not_current_runtime_state(self):
        a=self.app;a.phase='watch_waiting';a.playback_paused=True;a.watch_recovery_state={'deadline':time.monotonic()+10}
        result=service_health.snapshot(a)
        self.assertFalse(result['paused']);self.assertFalse(result['stream_active']);self.assertEqual(result['phase'],'idle')
        await a.status();self.assertIn('IDLE',a.bot.messages[-1])
        service_health.write_snapshot(a,self.data/'health.json')
        payload=(self.data/'health.json').read_text();self.assertNotIn('session',payload);self.assertEqual(json.loads(payload)['library_limit'],15)

    async def test_ended_panel_cannot_be_overridden_by_stale_recovery(self):
        a=self.app;a.stream_info={'name':'movie'};a.watch_recovery_state={'reconnecting':False};a.playback_paused=True
        text=group_controls.render(a,ended=True)
        self.assertIn('ENDED',text);self.assertIn('Stream ended',text);self.assertNotIn('WAITING FOR PLAY',text)

    async def test_panel_failure_cannot_stop_a_live_job(self):
        a=self.app;a.stream_info={'name':'movie'};a.playback_id='token';a.status_message=test_bot.FakeMessage()
        a.job=asyncio.create_task(asyncio.Event().wait())
        with patch.object(group_controls,'update',side_effect=ConnectionError):await a.panel('progress',force=True)
        self.assertFalse(a.job.done())

    async def test_initial_notice_failure_keeps_preparation_observed(self):
        a=self.app;a.gpu.submit=AsyncMock(return_value={'id':'job'});a.run_studio=AsyncMock();a.send=AsyncMock(side_effect=ConnectionError)
        doc=bot.types.Document(id=1,access_hash=2,file_reference=b'',date=None,mime_type=None,size=100,dc_id=2,
            attributes=[bot.types.DocumentAttributeFilename('video.mkv')])
        await a.accept_video(NS(document=doc));await a.preparation_task
        a.run_studio.assert_awaited_once()

    async def test_notification_error_does_not_report_committed_video_as_failed(self):
        a=self.app;job={'id':'job','committed':True};a.gpu.await_result=AsyncMock(return_value={'name':'movie','id':'id'})
        a.gpu.edit_progress=AsyncMock(side_effect=ConnectionError)
        await a.run_studio(job)
        self.assertEqual(a.gpu.edit_progress.await_count,1)

    async def test_delete_rolls_back_files_and_metadata_when_save_fails(self):
        a=self.app;source=self.downloads/'movie.mkv';source.write_bytes(b'original bytes')
        info=add(a.state,{'file':source.name,'name':'Movie'});a.persist=Mock(side_effect=OSError('disk full'))
        with self.assertRaises(OSError):library_store.delete(a,info)
        self.assertEqual(source.read_bytes(),b'original bytes');self.assertEqual(a.state['last']['id'],info['id'])
        self.assertEqual(list(self.downloads.glob('.delete-*')),[])

    async def test_committed_delete_removes_only_selected_assets(self):
        a=self.app
        for name in ('movie.mkv','audio.ogg','video.ivf','keep.mkv'):(self.downloads/name).write_bytes(b'data')
        info=add(a.state,{'file':'movie.mkv','name':'Movie','watch_hd':{'video':'video.ivf','audio':'audio.ogg'}})
        library_store.delete(a,info)
        self.assertEqual([p.name for p in self.downloads.iterdir()],['keep.mkv']);self.assertFalse(a.state['videos'])

    async def test_crash_journal_restores_uncommitted_or_finishes_committed_delete(self):
        a=self.app;info=add(a.state,{'file':'movie.mkv','name':'Movie'})
        journal=self.downloads/'.delete-test.json';trash=self.downloads/'.discard-test-0'
        data={'v':1,'id':info['id'],'files':[{'original':'movie.mkv','trash':trash.name}]}
        journal.write_text(json.dumps(data));trash.write_bytes(b'movie')
        library_store.recover(self.downloads,a.state);self.assertEqual((self.downloads/'movie.mkv').read_bytes(),b'movie')
        (self.downloads/'movie.mkv').rename(trash);journal.write_text(json.dumps(data));a.state['videos']=[]
        library_store.recover(self.downloads,a.state);self.assertFalse(trash.exists());self.assertFalse(journal.exists())

    async def test_invalid_journal_cannot_delete_outside_downloads(self):
        outside=self.data/'keep';outside.write_bytes(b'keep')
        (self.downloads/'.delete-bad.json').write_text(json.dumps({'v':1,'id':'gone','files':[{'original':'../keep','trash':'.discard-bad'}]}))
        library_store.recover(self.downloads,self.app.state);self.assertEqual(outside.read_bytes(),b'keep')

    async def test_uploading_video_cannot_be_deleted(self):
        a=self.app;source=self.downloads/'movie.mkv';source.write_bytes(b'video');info=add(a.state,{'file':source.name,'name':'Movie'})
        a.export_video_id=info['id'];a.export_task=asyncio.create_task(asyncio.Event().wait())
        event=NS(sender_id=42,is_private=True,chat_id=42,data=('eraseyes:'+info['id']).encode(),answer=AsyncMock())
        try:
            await a._callback_action(event)
            self.assertTrue(source.exists());self.assertIn('upload',a.bot.messages[-1])
        finally:a.export_task.cancel();await asyncio.gather(a.export_task,return_exceptions=True)

    async def test_failed_atomic_write_keeps_previous_encrypted_settings(self):
        a=self.app;a.persist();before=(self.data/'settings.enc').read_bytes()
        a.state['audio']=7
        with patch('service_health.os.fsync',side_effect=OSError):
            with self.assertRaises(OSError):a.persist()
        self.assertEqual((self.data/'settings.enc').read_bytes(),before)

class ProcessTests(unittest.TestCase):
    def test_guard_uses_current_pid_and_fresh_heartbeat_not_historical_pause(self):
        from service_guard import reason
        now=time.time();app={'pid':123,'pm2_env':{'status':'online','pm_uptime':(now-1000)*1000}}
        self.assertIsNone(reason(app,{'pid':123,'updated_at':now,'phase':'watch_waiting'},now))
        self.assertEqual(reason(app,{'pid':123,'updated_at':now-200},now),'stale heartbeat')
        self.assertEqual(reason(app,{'pid':99,'updated_at':now},now),'missing heartbeat')
        app['pm2_env']['status']='stopped';self.assertIsNone(reason(app,{},now))
        app['pm2_env']['status']='errored';self.assertEqual(reason(app,{},now),'errored')
    @unittest.skipUnless(sys.platform=='linux','Linux service lock and parent-death protection')
    def test_duplicate_service_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'service.lock'
            code='from service_health import single_instance; import sys,time\nwith single_instance(sys.argv[1]):\n print("ready",flush=True)\n time.sleep(30)'
            child=subprocess.Popen([sys.executable,'-c',code,str(path)],stdout=subprocess.PIPE,cwd=bot.ROOT,text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(),'ready')
                with self.assertRaises(RuntimeError):
                    with service_health.single_instance(path):pass
            finally:child.terminate();child.wait(timeout=5);child.stdout.close()
            with service_health.single_instance(path):pass

    @unittest.skipUnless(sys.platform=='linux','Linux parent-death signal')
    def test_killed_parent_cannot_leave_a_stopped_child(self):
        code='import subprocess,sys,time\nsubprocess.Popen([sys.executable,sys.argv[1],sys.executable,"-u","-c","import os,time;print(os.getpid(),flush=True);time.sleep(60)"])\ntime.sleep(60)'
        parent=subprocess.Popen([sys.executable,'-c',code,str(bot.ROOT/'ffmpeg_runner.py')],stdout=subprocess.PIPE,text=True)
        pid=None
        try:
            pid=int(parent.stdout.readline());os.kill(pid,signal.SIGSTOP);parent.kill();parent.wait(timeout=5)
            for _ in range(100):
                stat=Path(f'/proc/{pid}/stat')
                if not stat.exists() or stat.read_text().split()[2]=='Z':break
                time.sleep(.02)
            else:self.fail('Stopped child survived its parent')
        finally:
            if parent.poll() is None:parent.kill();parent.wait()
            if pid:
                try:os.kill(pid,signal.SIGKILL)
                except ProcessLookupError:pass
            parent.stdout.close()
