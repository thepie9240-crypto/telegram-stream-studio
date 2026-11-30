import unittest,subprocess,json,tempfile,os
from pathlib import Path
from unittest.mock import patch,AsyncMock
import unified_media,studio_bridge,test_studio
from studio_client import install_bundled_fonts
from subtitle_tools import prepare_subtitle
from websockets.asyncio.client import connect

def fixture(folder,seconds=4):
    source=folder/'source.mkv';output=folder/'unified.mkv'
    r=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'testsrc2=s=320x180:r=30:d={seconds}',
        '-f','lavfi','-i',f'sine=frequency=440:duration={seconds}','-f','lavfi','-i',f'sine=frequency=880:duration={seconds}',
        '-map','0:v','-map','1:a','-map','2:a','-c:v','libx264','-preset','ultrafast','-threads','1','-c:a','aac',str(source)],capture_output=True)
    assert r.returncode==0,r.stderr
    audios=[{'tags':{'language':'jpn','title':'Japanese'}},{'tags':{'language':'eng','title':'English'}}]
    install_bundled_fonts();srt=folder/'sub.srt';srt.write_text('1\n00:00:00,000 --> 00:00:03,000\nසිංහල පිල්ලම් English\n',encoding='utf8')
    graph=prepare_subtitle(srt,folder)
    cmd=unified_media.command(source,output,audios,graph,encoder='libx264')
    r=subprocess.run(cmd,capture_output=True);assert r.returncode==0,r.stderr.decode()
    meta=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(output)]))
    return output,meta

class MediaTests(unittest.TestCase):
    def test_single_video_all_languages_and_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);output,meta=fixture(p)
            aac,opus=unified_media.validate(meta,4)
            self.assertEqual([s['tags']['language'] for s in aac],['jpn','eng'])
            self.assertEqual([s['codec_name'] for s in opus],['opus','opus'])
            plan=unified_media.size_budget(20*1024**2,120,2)
            self.assertEqual(plan['vp8'],0);self.assertEqual(plan['audio_streams'],4)
            cmd=unified_media.command(p/'source.mkv',p/'sized.mkv',[{},{}],plan=plan,encoder='libx264')
            self.assertEqual(cmd.count('-c:v'),1);self.assertNotIn('libvpx',cmd)
            r=subprocess.run(cmd,capture_output=True);self.assertEqual(r.returncode,0,r.stderr.decode())
            broken=json.loads(json.dumps(meta));broken['streams'][-1]['tags']['language']='fra'
            with self.assertRaises(ValueError):unified_media.validate(broken,4)

class BridgeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_studio.BridgeTests.asyncSetUp
    asyncTearDown=test_studio.BridgeTests.asyncTearDown
    async def test_single_artifact_upload_commits_paired_audio(self):
        import asyncio,hashlib
        from types import SimpleNamespace
        output,meta=fixture(self.folder)
        self.root_patch.start();(self.folder/'data/downloads').mkdir(parents=True)
        try:
            with patch.dict(os.environ,{'API_ID':'1','API_HASH':'fake','BOT_TOKEN':'fake'}):
                async with connect(self.url) as ws:
                    await ws.send(json.dumps({'token':'test-token'}));await ws.recv()
                    await ws.send(json.dumps({'type':'ready','gpu':'Tesla T4','encode_profiles':1,'quality_profiles':3,'unified':1}));await ws.recv()
                    job=await self.bridge.submit(SimpleNamespace(id=1,document=SimpleNamespace(size=output.stat().st_size,id=2)),'test.mkv')
                    request=json.loads(await ws.recv());self.assertTrue(request['unified'])
                    await ws.send(json.dumps({'type':'approve'}));await ws.recv()
                    await ws.send(json.dumps({'type':'downloaded','duration':4,'width':320,'height':180}))
                    for _ in range(100):
                        if job['stage']=='subtitle_choice':break
                        await asyncio.sleep(.01)
                    await self.bridge.choose_subtitle(identifier=job['id']);await ws.recv()
                    content=output.read_bytes()
                    await ws.send(json.dumps({'type':'upload_begin','artifact':'mp4','size':len(content),'sha256':hashlib.sha256(content).hexdigest()}));await ws.recv()
                    for i in range(0,len(content),512*1024):await ws.send(content[i:i+512*1024])
                    await ws.recv();ack=json.loads(await ws.recv());self.assertEqual(ack['type'],'artifact_saved')
                    await ws.send(json.dumps({'type':'finish'}));self.assertEqual(json.loads(await ws.recv())['type'],'complete')
                    info=await job['future'];self.assertTrue(info['unified']);self.assertEqual(len(info['audio_tracks']),2);self.assertEqual((info['width'],info['height']),(320,180))
                    self.assertEqual(len(list((self.folder/'data/downloads').iterdir())),1)
        finally:self.root_patch.stop()

class RtmpTests(unittest.IsolatedAsyncioTestCase):
    import test_bot
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    async def test_single_mkv_rtmp_preserves_aac_packets(self):
        import asyncio,socket,bot,test_bot
        from types import SimpleNamespace
        path,meta=fixture(self.downloads,8)
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        url=f'rtmp://127.0.0.1:{port}/live'
        received=self.downloads/'received.flv'
        listener=await asyncio.create_subprocess_exec('ffmpeg','-v','error','-listen','1','-i',url+'/test',
            '-c','copy','-f','flv',str(received),stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        async def client(request):
            if isinstance(request,bot.functions.phone.GetGroupCallStreamRtmpUrlRequest):return SimpleNamespace(url=url,key='test')
            if isinstance(request,bot.functions.phone.CreateGroupCallRequest):
                call=bot.types.GroupCall(id=77,access_hash=88,participants_count=0,unmuted_video_limit=0,version=1,rtmp_stream=True)
                return SimpleNamespace(updates=[bot.types.UpdateGroupCall(call)])
            return True
        self.app.resolve_group=AsyncMock(return_value=(client,SimpleNamespace(title='Local test')))
        self.app.connect_user=AsyncMock(return_value=client);self.app.existing_call=AsyncMock(return_value=None)
        self.app.status_message=test_bot.FakeMessage();await asyncio.sleep(.5)
        try:
            self.app.state['stream_mode']='rtmp'
            self.app.job=asyncio.create_task(self.app.run_job(None,{'file':path.name,'name':'Unified test','size':path.stat().st_size,'unified':True}))
            for _ in range(200):
                if self.app.audio_switch and self.app.phase=='streaming':break
                if self.app.job.done():break
                await asyncio.sleep(.1)
            self.assertIsNotNone(self.app.audio_switch,self.app.bot.messages)
            await asyncio.wait_for(self.app.job,30);await asyncio.wait_for(listener.communicate(),10)
            self.assertTrue(any('Video finished' in m for m in self.app.bot.messages),self.app.bot.messages)
            r=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(received)]))
            self.assertEqual([s['codec_name'] for s in r['streams']],['h264','aac'])
            def hashes(path):
                data=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','a:0','-show_packets','-show_data_hash','sha256','-show_entries','packet=data_hash','-of','json',str(path)]))
                return [p['data_hash'] for p in data['packets']]
            self.assertEqual(hashes(path),hashes(received),'RTMP must not re-encode prepared AAC')
        finally:
            if listener.returncode is None:listener.kill();await listener.communicate()
