import asyncio,hashlib,json,subprocess,socket
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
from pathlib import Path
import unittest
import bot,direct_video
from test_bot import Tests as BaseFixtures

class Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=BaseFixtures.asyncSetUp
    asyncTearDown=BaseFixtures.asyncTearDown

    async def test_command_and_normal_menu_exit(self):
        e=NS(is_private=True,sender_id=42,raw_text='/direct_video')
        await self.app.handle_message(e)
        self.assertEqual(self.app.direct_input,'await_video')
        self.assertIn('DIRECT VIDEO',self.app.bot.messages[-1])
        e.raw_text='/menu';await self.app.handle_message(e)
        self.assertIsNone(self.app.direct_input)

    async def test_normal_video_route_unchanged(self):
        self.app.accept_video=AsyncMock()
        message=NS(document=True,file=NS(name='clip.mp4'))
        event=NS(is_private=True,sender_id=42,raw_text='',message=message)
        await self.app.handle_message(event)
        self.app.accept_video.assert_awaited_once_with(message)

    async def test_direct_download_preserves_original_and_library_tag(self):
        content=b'original-data';doc=bot.types.Document(id=1,access_hash=2,file_reference=b'',date=None,
                mime_type='video/mp4',size=len(content),dc_id=2,attributes=[bot.types.DocumentAttributeFilename('../clip.mp4')])
        async def transfer(client,message,path,callback):
            path.write_bytes(content);await callback(len(content),len(content))
        self.app.direct_input='await_video';self.app.run_job=AsyncMock()
        with patch.object(direct_video,'download_video',side_effect=transfer):
            await direct_video.accept(self.app,NS(document=doc))
            await self.app.job
        entry=self.app.state['videos'][0]
        self.app.run_job.assert_not_awaited()
        self.assertIn('Download complete',self.app.status_message.text)
        self.assertTrue(entry['direct']);self.assertEqual(self.app.video_path(entry).read_bytes(),content)
        self.assertEqual(self.app.state['stream_mode'],'rtmp')
        with patch.object(self.app.bot,'send_message',wraps=self.app.bot.send_message) as send:
            await self.app.library_menu()
            self.assertIn('[direct]',send.call_args.kwargs['buttons'][0][0].text)
        # Display function and separate mode menu must not silently encode.
        await self.app.movie_menu(entry['id'])
        self.assertIn('[direct]',self.app.bot.messages[-1])
        self.app.state['stream_mode']='watch'
        await direct_video.launch(self.app,entry['id'],'rtmp')
        await self.app.job
        self.app.run_job.assert_awaited_once()
        self.assertEqual(self.app.run_job.call_args.args[1]['_direct_mode'],'rtmp')
        self.assertEqual(self.app.state['stream_mode'],'watch')

    async def test_unsupported_codec_retained_without_encoder_or_call(self):
        path=self.downloads/'source.mkv';path.write_bytes(b'data')
        metadata={'streams':[{'codec_type':'video','codec_name':'hevc'},{'codec_type':'audio','codec_name':'aac'}]}
        with patch.object(direct_video,'inspect_media',AsyncMock(return_value=metadata)),patch.object(asyncio,'create_subprocess_exec',new_callable=AsyncMock) as spawn:
            with self.assertRaises(bot.UserError):await direct_video.prepare(self.app,{'file':'source.mkv'},'watch')
            spawn.assert_not_awaited()
        self.assertTrue(path.exists())

    async def test_direct_rtmp_copies_both_streams_and_keeps_global_mode(self):
        source=self.downloads/'source.mp4';received=self.downloads/'received.flv'
        result=await asyncio.to_thread(subprocess.run,['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=30',
            '-f','lavfi','-i','sine=frequency=440','-t','2','-c:v','libx264','-preset','ultrafast','-bf','0','-c:a','aac',str(source)],capture_output=True)
        self.assertEqual(result.returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'rtmp://127.0.0.1:{port}/live'
        listener=await asyncio.create_subprocess_exec('ffmpeg','-v','error','-listen','1','-i',url+'/test',
                         '-c','copy','-f','flv',str(received),stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        await asyncio.sleep(.5)
        async def client(request):
            if isinstance(request,bot.functions.phone.GetGroupCallStreamRtmpUrlRequest):return NS(url=url,key='test')
            if isinstance(request,bot.functions.phone.CreateGroupCallRequest):
                call=bot.types.GroupCall(id=1,access_hash=2,participants_count=0,unmuted_video_limit=0,version=1,rtmp_stream=True)
                return NS(updates=[bot.types.UpdateGroupCall(call)])
            return True
        self.app.resolve_group=AsyncMock(return_value=(client,NS(title='Test')))
        self.app.connect_user=AsyncMock(return_value=client)
        self.app.existing_call=AsyncMock(return_value=None)
        self.app.state['stream_mode']='watch'
        original_spawn=asyncio.create_subprocess_exec
        try:
            with patch.object(asyncio,'create_subprocess_exec',wraps=original_spawn) as spawn:
                await asyncio.wait_for(self.app.run_job(None,{'name':'clip','file':source.name,'direct':True,'_direct_mode':'rtmp'}),30)
            await asyncio.wait_for(listener.communicate(),10)
            sender=next(c.args for c in spawn.call_args_list if '-c:v' in c.args)
            self.assertEqual(sender[sender.index('-c:v')+1],'copy')
            self.assertEqual(sender[sender.index('-c:a')+1],'copy')
            self.assertTrue(received.exists())
            self.assertEqual(self.app.state['stream_mode'],'watch')
        finally:
            if listener.returncode is None:listener.kill();await listener.communicate()

    async def test_lossless_h264_opus_remux(self):
        source=self.downloads/'source.mkv'
        result=await asyncio.to_thread(subprocess.run,['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=30',
            '-f','lavfi','-i','sine=frequency=440','-t','2','-c:v','libx264','-preset','ultrafast','-bf','0','-c:a','libopus',str(source)],capture_output=True)
        self.assertEqual(result.returncode,0)
        before=hashlib.sha256(source.read_bytes()).digest()
        video,audio,duration,temp,cache=await direct_video.prepare(self.app,{'file':'source.mkv'},'watch')
        try:
            self.assertEqual(cache['codec'],'h264');self.assertEqual(cache['fps'],30)
            self.assertGreater(Path(cache['video']).stat().st_size,0)
            self.assertEqual(hashlib.sha256(source.read_bytes()).digest(),before)
            # Decoded frame hashes prove the packet preparation did not encode video.
            def hashes(path):
                return subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-map','0:v:0','-f','framemd5','-']).decode().split('#')[-1]
            original=await asyncio.to_thread(hashes,source);remux=await asyncio.to_thread(hashes,cache['video'])
            def values(text):return [line.rsplit(',',1)[-1].strip() for line in text.splitlines() if line and not line.startswith('#') and ',' in line]
            self.assertEqual(values(original),values(remux))
        finally:temp.cleanup()
