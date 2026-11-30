import asyncio,json,hashlib,time,unittest,tempfile,threading,base64,subprocess,sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock,patch
from websockets.asyncio.client import connect
import studio_client,studio_bridge,progress_eta,bot,test_bot
from studio_bridge import StudioCancelled
import test_studio

class EtaTests(unittest.TestCase):
    def test_encode_speed_and_transfer_rate(self):
        self.assertEqual(progress_eta.remaining(20,100,10,speed='2.0x'),40)
        self.assertEqual(progress_eta.remaining(25,100,5),15)
        self.assertIsNone(progress_eta.remaining(0,100,1))
        self.assertEqual(progress_eta.clock(65.2),'00:01:06')

    def test_notebook_stop_cleans_temp_directory_and_is_not_error(self):
        ws=Mock();ws.recv.side_effect=[json.dumps({'type':'ready'}),json.dumps({'type':'job','name':'movie','size':100})]
        folders=[]
        def process(*args):
            folder=args[2];folders.append(folder);(folder/'partial.mkv').write_bytes(b'incomplete')
            raise KeyboardInterrupt()
        with patch.object(studio_client,'setup'),patch.object(studio_client,'check_gpu',return_value='Tesla T4'),patch.object(studio_client,'process',side_effect=process):
            studio_client.main(ws)
        self.assertFalse(folders[0].exists())
        messages=[json.loads(c.args[0])['type'] for c in ws.send.call_args_list]
        self.assertIn('disconnect',messages);self.assertNotIn('error',messages)

    def test_stop_during_bootstrap_package_install_has_no_traceback(self):
        code=studio_bridge.connection_script({'v':2})
        with patch('subprocess.run',side_effect=KeyboardInterrupt()):exec(compile(code,'bootstrap','exec'),{})

    def test_encoder_interrupt_terminates_real_child_process(self):
        from colab_one_cell import run_encoder
        original=subprocess.Popen;processes=[]
        def spawn(*args,**kwargs):
            process=original(*args,**kwargs);processes.append(process);return process
        progress=NS(n=0,update=Mock(side_effect=KeyboardInterrupt()),close=Mock())
        command=[sys.executable,'-u','-c','import time; print("out_time_us=1000000\\nspeed=1.0x\\nprogress=continue",flush=True); time.sleep(30)']
        with tempfile.TemporaryDirectory() as folder,patch('colab_one_cell.subprocess.Popen',side_effect=spawn),patch('tqdm.auto.tqdm',return_value=progress):
            with self.assertRaises(KeyboardInterrupt):run_encoder(Mock(),{'duration':10,'output_limit':1000},command,Path(folder)/'out.mkv','Fixture')
        self.assertIsNotNone(processes[0].poll())

class DisconnectTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_studio.BridgeTests.asyncSetUp
    asyncTearDown=test_studio.BridgeTests.asyncTearDown
    handshake=test_studio.BridgeTests.handshake
    async def start_job(self,ws):
        await self.handshake(ws)
        job=await self.bridge.submit(NS(id=1,document=NS(size=100,id=2)),'movie.mkv')
        await ws.recv();await ws.send(json.dumps({'type':'approve'}));await ws.recv()
        return job

    async def test_stop_during_subtitle_wait_cancels_immediately(self):
        self.root_patch.start();(self.folder/'data/downloads').mkdir(parents=True)
        try:
            async with connect(self.url) as ws:
                job=await self.start_job(ws)
                await ws.send(json.dumps({'type':'downloaded','duration':1}))
                for _ in range(100):
                    if job['stage']=='subtitle_choice':break
                    await asyncio.sleep(.01)
                await ws.send(json.dumps({'type':'disconnect'}))
                with self.assertRaises(StudioCancelled):await asyncio.wait_for(asyncio.shield(job['future']),2)
                await ws.wait_closed()
            self.assertFalse(self.bridge.ready);self.assertFalse(self.app.state['videos'])
        finally:self.root_patch.stop()

    async def test_mid_upload_disconnect_deletes_partial_and_keeps_other_files(self):
        self.root_patch.start();folder=self.folder/'data/downloads';folder.mkdir(parents=True)
        keep=folder/'existing.mkv';keep.write_bytes(b'existing library file')
        try:
            async with connect(self.url) as ws:
                job=await self.start_job(ws)
                await ws.send(json.dumps({'type':'downloaded','duration':1}))
                for _ in range(100):
                    if job['stage']=='subtitle_choice':break
                    await asyncio.sleep(.01)
                await self.bridge.choose_subtitle(identifier=job['id']);await ws.recv()
                await ws.send(json.dumps({'type':'upload_begin','artifact':'mp4','size':100,'sha256':'a'*64}))
                self.assertEqual(json.loads(await ws.recv())['type'],'upload_ready')
                await ws.send(b'partial');await ws.send(json.dumps({'type':'disconnect'}))
                with self.assertRaises(StudioCancelled):await asyncio.wait_for(asyncio.shield(job['future']),2)
                await ws.wait_closed()
            self.assertEqual(list(folder.iterdir()),[keep]);self.assertEqual(keep.read_bytes(),b'existing library file')
            self.assertFalse((self.folder/'data/recovery').exists())
        finally:self.root_patch.stop()

    async def test_progress_eta_does_not_modify_stream_state(self):
        self.app.phase='watch_together_hd';self.app.status_message=object();original=self.app.status_message
        job={'id':'test','stage':'encoding','name':'Movie','current':20,'total':100,'started':time.monotonic(),
             'phase_started':time.monotonic()-10,'eta_seconds':40,'eta_updated':time.monotonic()}
        with patch.object(self.bridge,'edit_progress',AsyncMock()) as edit:
            task=asyncio.create_task(self.bridge.report_studio(job));await asyncio.sleep(.02)
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.assertIn('Stage ETA: 00:00:40',edit.call_args.args[1])
        self.assertEqual(self.app.phase,'watch_together_hd');self.assertIs(self.app.status_message,original)
        self.app.panel.assert_not_awaited()

    async def test_disconnect_during_verification_cancels_probe_and_cleans_file(self):
        self.root_patch.start();folder=self.folder/'data/downloads';folder.mkdir(parents=True)
        started=asyncio.Event();cancelled=asyncio.Event()
        async def inspect(path):
            started.set()
            try:await asyncio.Event().wait()
            finally:cancelled.set()
        try:
            with patch.object(studio_bridge,'inspect_media',side_effect=inspect):
                async with connect(self.url) as ws:
                    job=await self.start_job(ws)
                    await ws.send(json.dumps({'type':'downloaded','duration':1}))
                    for _ in range(100):
                        if job['stage']=='subtitle_choice':break
                        await asyncio.sleep(.01)
                    await self.bridge.choose_subtitle(identifier=job['id']);await ws.recv()
                    await ws.send(json.dumps({'type':'upload_begin','artifact':'mp4','size':3,'sha256':hashlib.sha256(b'abc').hexdigest()}))
                    await ws.recv();await ws.send(b'abc');await ws.recv();await started.wait();await ws.close()
                    with self.assertRaises(StudioCancelled):await asyncio.wait_for(asyncio.shield(job['future']),2)
                self.assertTrue(cancelled.is_set());self.assertEqual(list(folder.iterdir()),[])
        finally:self.root_patch.stop()

    async def test_all_validated_outputs_are_kept_if_stopped_before_final_ack(self):
        self.root_patch.start();folder=self.folder/'data/downloads';folder.mkdir(parents=True)
        self.bridge.active['kind']='h264'
        metadata={'format':{'duration':'1'},'streams':[{'codec_type':'video','codec_name':'h264','pix_fmt':'yuv420p'},
                  {'codec_type':'audio','codec_name':'aac'}]}
        try:
            with patch.object(studio_bridge,'inspect_media',AsyncMock(return_value=metadata)):
                async with connect(self.url) as ws:
                    job=await self.start_job(ws)
                    await ws.send(json.dumps({'type':'downloaded','duration':1}))
                    for _ in range(100):
                        if job['stage']=='subtitle_choice':break
                        await asyncio.sleep(.01)
                    await self.bridge.choose_subtitle(identifier=job['id']);await ws.recv()
                    await ws.send(json.dumps({'type':'upload_begin','artifact':'mp4','size':3,'sha256':hashlib.sha256(b'abc').hexdigest()}))
                    await ws.recv();await ws.send(b'abc');await ws.recv()
                    self.assertEqual(json.loads(await ws.recv())['type'],'artifact_saved')
                    await ws.send(json.dumps({'type':'disconnect'}));await ws.wait_closed()
                    entry=await job['future']
                self.assertTrue(job['committed']);self.assertEqual(len(self.app.state['videos']),1)
                self.assertEqual((folder/entry['file']).read_bytes(),b'abc')
        finally:self.root_patch.stop()

class ConcurrentTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    async def test_forward_while_streaming_keeps_live_job_panel_and_position(self):
        a=self.app;a.phase='watch_together_hd';a.position=74.5;a.playback_id='live'
        a.stream_info={'file':'live.mkv'};a.status_message=test_bot.FakeMessage();panel=a.status_message
        a.job=asyncio.create_task(asyncio.Event().wait());stream=a.job
        future=asyncio.get_running_loop().create_future();job={'id':'prep','future':future,'committed':False}
        a.gpu.submit=AsyncMock(return_value=job)
        a.gpu.await_result=AsyncMock(side_effect=StudioCancelled('stopped'))
        document=bot.types.Document(id=1,access_hash=2,file_reference=b'',date=None,mime_type='video/mp4',size=100,dc_id=2,
            attributes=[bot.types.DocumentAttributeFilename('new.mp4')])
        await a.accept_video(NS(document=document));await a.preparation_task
        self.assertIs(a.job,stream);self.assertFalse(stream.done());self.assertIs(a.status_message,panel)
        self.assertEqual(a.position,74.5);self.assertEqual(a.phase,'watch_together_hd');self.assertEqual(a.playback_id,'live')

    async def test_owner_can_request_colab_connection_during_stream(self):
        a=self.app;a.phase='streaming';a.job=asyncio.create_task(asyncio.Event().wait());stream=a.job
        a.gpu.offer=AsyncMock()
        await a.callback(NS(sender_id=42,is_private=True,data=b'gpu_watch_hd',answer=AsyncMock()))
        a.gpu.offer.assert_awaited_once_with('both');self.assertIs(a.job,stream);self.assertFalse(stream.done())

class DownloadStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_flag_cancels_telegram_download_and_revokes_temporary_auth(self):
        started=asyncio.Event();cancelled=asyncio.Event();stop=threading.Event()
        message=NS(document=NS(id=2,size=100))
        client=NS(start=AsyncMock(),get_messages=AsyncMock(return_value=message),log_out=AsyncMock(),disconnect=AsyncMock(),is_connected=Mock(return_value=True))
        async def download(*args,**kwargs):
            started.set()
            try:await asyncio.Event().wait()
            finally:cancelled.set()
        job={'size':100,'message_id':1,'document_id':2,'peer':base64.b64encode(bytes(bot.types.InputPeerUser(42,99))).decode()}
        auth={'api_id':1,'api_hash':'fake','bot_token':'fake'}
        with tempfile.TemporaryDirectory() as folder,patch('telethon.TelegramClient',return_value=client),patch.object(studio_client,'download_video',side_effect=download):
            task=asyncio.create_task(studio_client.telegram_download(Mock(),job,auth,Path(folder)/'source',stop))
            await started.wait();stop.set()
            with self.assertRaisesRegex(RuntimeError,'cancelled'):await asyncio.wait_for(task,2)
        self.assertTrue(cancelled.is_set());client.log_out.assert_awaited_once();client.disconnect.assert_awaited_once();self.assertFalse(auth)
