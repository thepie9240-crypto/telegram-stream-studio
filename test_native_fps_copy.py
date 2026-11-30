import unittest,subprocess,json,tempfile,asyncio,time,os
from pathlib import Path
from fractions import Fraction
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace as NS
import unified_media,database_export,bot,test_bot

def inspect(path):return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)]))
def packet_hashes(path):return json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_packets','-show_data_hash','sha256','-show_entries','packet=data_hash','-of','json',str(path)]))

class MediaTests(unittest.TestCase):
    def test_real_packet_clock_keeps_24fps_and_variable_timing(self):
        import threading
        for variable in (False,True):
            with tempfile.TemporaryDirectory() as d:
                p=Path(d);source=p/'source.mkv';output=p/'output.mkv'
                cmd=['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=128x96:r=24:d=2','-f','lavfi','-i','sine=duration=3',
                    '-map','0:v','-map','1:a','-c:v','libx264','-preset','ultrafast','-bf','0','-threads','1','-c:a','aac','-shortest']
                if variable:cmd+=['-vf',"setpts=if(lt(N\\,24)\\,N/(24*TB)\\,(1+(N-24)/12)/TB)",'-fps_mode','passthrough']
                r=subprocess.run(cmd+[str(source)],capture_output=True);self.assertEqual(r.returncode,0,r.stderr)
                r=subprocess.run(unified_media.command(source,output,[{}],encoder='libx264'),capture_output=True);self.assertEqual(r.returncode,0,r.stderr)
                v=p/'video.h264';a=p/'audio.ogg';clock=p/'clock.csv'
                r=subprocess.run(['ffmpeg','-v','error','-i',str(output),'-map','0:v:0','-an','-c:v','copy','-bsf:v','h264_mp4toannexb,h264_metadata=aud=insert','-f','h264',str(v),
                    '-map','0:a:1','-vn','-c:a','copy','-page_duration','20000','-f','ogg',str(a)],capture_output=True);self.assertEqual(r.returncode,0,r.stderr)
                clock.write_bytes(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_packets','-show_entries','packet=pts_time,duration_time','-of','csv=p=0',str(output)]))
                process=subprocess.Popen([str(bot.ROOT/'control-test-linux'),'-test.run=TestPipeHarness'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                    env={**os.environ,'WATCH_PIPE_TEST':'1','DIRECT_CODEC':'h264','DIRECT_FPS':'24'})
                elapsed=None;start=None
                try:
                    for line in process.stdout:
                        if not line.startswith('{'):continue
                        event=json.loads(line)
                        if event['event']=='ready':
                            process.stdin.write(json.dumps({'type':'play','video':str(v),'audio':str(a),'timing':str(clock)})+'\n');process.stdin.flush()
                        elif event['event']=='live' and start is None:start=time.monotonic()
                        elif event['event']=='ended':elapsed=time.monotonic()-start;break
                    process.stdin.close();process.wait(timeout=5)
                    self.assertEqual(process.returncode,0,process.stderr.read())
                    self.assertIsNotNone(elapsed);self.assertAlmostEqual(elapsed,3 if variable else 2,delta=.22)
                finally:
                    if process.poll() is None:process.kill();process.wait()

    def test_native_rates_and_lossless_ready_copy(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            for index,fps in enumerate(('24','24000/1001','25','30000/1001','60')):
                source=folder/f'source-{index}.mkv';output=folder/f'encoded-{index}.mkv';copied=folder/f'copy-{index}.mkv'
                r=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'testsrc2=s=128x96:r={fps}:d=1.2','-f','lavfi','-i','sine=duration=1.2',
                    '-map','0:v','-map','1:a','-c:v','libx264','-preset','ultrafast','-bf','0','-threads','1','-c:a','aac',str(source)],capture_output=True)
                self.assertEqual(r.returncode,0,r.stderr)
                cmd=unified_media.command(source,output,[{}],encoder='libx264',fps=fps)
                self.assertNotIn('fps=30',' '.join(cmd));self.assertNotIn('-r',cmd)
                r=subprocess.run(cmd,capture_output=True);self.assertEqual(r.returncode,0,r.stderr)
                meta=inspect(output);self.assertAlmostEqual(float(Fraction(unified_media.source_fps(meta))),float(Fraction(fps)),places=2)
                unified_media.validate(meta,float(meta['format']['duration']))
                self.assertTrue(unified_media.video_copy_compatible(meta));self.assertTrue(unified_media.paired_audio(meta))
                cmd=unified_media.command(output,copied,[meta['streams'][1]],fps=fps,copy_video=True,copy_audio=True)
                self.assertEqual(cmd[cmd.index('-c:v')+1],'copy')
                r=subprocess.run(cmd,capture_output=True);self.assertEqual(r.returncode,0,r.stderr)
                self.assertEqual(packet_hashes(output),packet_hashes(copied))

class ExportTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=test_bot.Tests.asyncSetUp
    asyncTearDown=test_bot.Tests.asyncTearDown
    async def test_command_is_silent_outside_database_and_for_non_owner(self):
        self.app.bot.send_message=AsyncMock()
        for private,gid,uid in ((True,42,42),(False,-100123,42),(False,database_export.DATABASE_GROUP,77)):
            self.assertTrue(await database_export.message(self.app,NS(raw_text='/vps_telegram',is_private=private,chat_id=gid,sender_id=uid)))
        self.app.bot.send_message.assert_not_awaited()

    async def test_document_upload_keeps_caption_thumbnail_and_live_state(self):
        import base64,io
        from PIL import Image
        image=io.BytesIO();Image.new('RGB',(160,90),'blue').save(image,'JPEG')
        path=self.downloads/'movie.mkv';path.write_bytes(b'video')
        a=self.app;a.phase='watch_together_hd';a.position=81;a.playback_id='live';a.bot.send_file=AsyncMock(return_value=NS(id=1))
        panel=NS(edit=AsyncMock());info={'file':path.name,'name':'movie.mkv','size':5,'source_caption':'Original caption සිංහල','source_entities':[],
            'source_thumb':base64.b64encode(image.getvalue()).decode()}
        await database_export.upload(a,info,panel,'token')
        call=a.bot.send_file.call_args;self.assertEqual(call.args[0],database_export.DATABASE_GROUP)
        self.assertTrue(call.kwargs['force_document']);self.assertEqual(call.kwargs['caption'],info['source_caption'])
        self.assertEqual(call.kwargs['thumb'].getvalue(),image.getvalue());self.assertEqual(a.phase,'watch_together_hd');self.assertEqual(a.position,81)

    async def test_prepared_document_direct_roundtrip_uses_unified_watch_without_remux(self):
        import direct_video
        source=self.downloads/'source.mkv';ready=self.downloads/'ready.mkv'
        r=await asyncio.to_thread(subprocess.run,['ffmpeg','-v','error','-f','lavfi','-i','color=s=128x96:r=24:d=1.2','-f','lavfi','-i','sine=duration=1.2',
            '-c:v','libx264','-preset','ultrafast','-threads','1','-c:a','aac',str(source)],capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        r=await asyncio.to_thread(subprocess.run,unified_media.command(source,ready,[{}],encoder='libx264',fps='24'),capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr);content=ready.read_bytes()
        doc=bot.types.Document(id=1,access_hash=2,file_reference=b'',date=None,mime_type='application/octet-stream',size=len(content),dc_id=2,
            attributes=[bot.types.DocumentAttributeFilename('ready.mkv')])
        async def transfer(client,message,path,callback):path.write_bytes(content);await callback(len(content),len(content))
        a=self.app;a.direct_input='await_video'
        with patch.object(direct_video,'download_video',side_effect=transfer):
            await direct_video.accept(a,NS(document=doc,raw_text='Original caption'));await a.job
        info=a.state['videos'][0];self.assertTrue(info['direct']);self.assertTrue(info['unified']);self.assertAlmostEqual(float(Fraction(info['fps'])),24,places=2)
        video,audio,duration,tmp,cache=await direct_video.prepare(a,info,'watch')
        self.assertIsNone(tmp);self.assertIsNone(cache);self.assertEqual(audio['codec_name'],'aac')
        a.state['stream_mode']='watch';a.status_message=test_bot.FakeMessage()
        a.resolve_group=AsyncMock(return_value=(AsyncMock(),NS(title='Local')));a.prepare_stream_slot=AsyncMock()
        a.watch.publish=AsyncMock()
        await a.run_job(None,info)
        a.watch.publish.assert_awaited_once()
