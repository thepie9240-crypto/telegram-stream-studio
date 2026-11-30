import unittest,tempfile,subprocess,json,sys,asyncio
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock,AsyncMock
import encode_profiles as p,unified_media as media,studio_client
from colab_one_cell import EncodeSizeExceeded,run_encoder

class QualityTests(unittest.TestCase):
    def test_solo_leveling_ranges_and_audio_floors(self):
        size=345587212;duration=1420.027;plans=[p.quality_budget(size,duration,5,m) for m in (p.LOW,p.NORMAL,p.HIGH)]
        for mode,plan,maximum in zip((p.LOW,p.NORMAL,p.HIGH),plans,(size,int(size*1.5),size*2)):
            self.assertEqual(plan['max_bytes'],maximum)
            floor_aac,floor_opus=p.PROFILES[mode][-2:]
            self.assertGreaterEqual(plan['aac'],floor_aac);self.assertGreaterEqual(plan['opus'],floor_opus)
            self.assertLessEqual((plan['h264']+plan['audio_total'])*duration/8,plan['target_bytes'])
            command=media.command('in','out',[{}]*5,plan=plan,fps='24000/1001')
            self.assertEqual(command[command.index('-b:a:0')+1],str(plan['aac']))
            self.assertEqual(command[command.index('-b:a:5')+1],str(plan['opus']))
            self.assertNotIn('-r',command);self.assertEqual(command.count('-c:v'),1)
        self.assertLess(plans[0]['h264'],plans[1]['h264']);self.assertLess(plans[1]['h264'],plans[2]['h264'])
        self.assertGreater(plans[1]['aac'],100000)

    def test_telegram_and_disk_caps_override_percentage(self):
        for mode in p.PROFILES:
            plan=p.quality_budget(1800*1024**2,1200,2,mode)
            self.assertLessEqual(plan['max_bytes'],p.SAFE_FILE_LIMIT)
            self.assertLess(plan['target_bytes'],p.TELEGRAM_LIMIT)
        plan=p.quality_budget(800*1024**2,1200,2,p.HIGH,limit=900*1024**2)
        self.assertEqual(plan['max_bytes'],900*1024**2);self.assertTrue(plan['capped'])

    def test_impossible_budget_does_not_silently_starve_audio(self):
        with self.assertRaisesRegex(ValueError,'too small'):p.quality_budget(1024**2,3600,5,p.LOW)

    def test_default_migration_once_and_legacy_buttons(self):
        for old in ({},{'encode_mode':'same_size'},{'encode_mode':'normal'}):
            p.migrate(old);self.assertEqual(old['encode_mode'],p.NORMAL)
            old['encode_mode']=p.HIGH;p.migrate(old);self.assertEqual(old['encode_mode'],p.HIGH)
        self.assertEqual(p.canonical('same_size'),p.LOW)

    def test_format_match_alone_does_not_copy_starved_aac(self):
        a={'codec_type':'audio','channels':2,'sample_rate':'48000','tags':{'language':'jpn'}}
        meta={'streams':[{**a,'codec_name':'aac','bit_rate':'38000'},{**a,'codec_name':'opus','bit_rate':'160000'}]}
        self.assertFalse(media.audio_copy_compatible(meta,p.NORMAL))
        meta['streams'][0]['bit_rate']='192000'
        self.assertTrue(media.audio_copy_compatible(meta,p.NORMAL))
        del meta['streams'][0]['bit_rate']
        self.assertFalse(media.audio_copy_compatible(meta,p.NORMAL))

    def test_oversize_retry_removes_copy_and_keeps_audio_floors(self):
        plan=p.quality_budget(100*1024**2,1200,2);amount=[int(plan['max_bytes']*1.1),int(plan['max_bytes']*.9)];calls=[]
        out=NS(stat=lambda:NS(st_size=amount[len(calls)-1]))
        def run(*args):calls.append(args)
        with patch.object(studio_client,'run_encoder',side_effect=run):
            revised,total=studio_client.encode_bounded(NS(),{'duration':1200},'in',out,[{},{}],None,plan,copy_video=True,copy_audio=True)
        self.assertEqual(len(calls),2);self.assertLessEqual(total,plan['max_bytes'])
        self.assertLess(revised['h264'],plan['h264']);self.assertEqual(revised['aac'],plan['aac']);self.assertEqual(revised['opus'],plan['opus'])
        self.assertEqual(calls[0][2][calls[0][2].index('-c:v')+1],'copy')
        self.assertEqual(calls[1][2][calls[1][2].index('-c:v')+1],'h264_nvenc')
        self.assertEqual(calls[1][1]['output_limit'],plan['max_bytes'])

    def test_live_size_abort_is_corrected_and_persistent_oversize_fails(self):
        plan=p.quality_budget(100*1024**2,1200,2);out=NS(stat=lambda:NS(st_size=plan['max_bytes']-1))
        with patch.object(studio_client,'run_encoder',side_effect=[EncodeSizeExceeded(plan['max_bytes']+1,600),None]) as run:
            studio_client.encode_bounded(NS(),{'duration':1200},'in',out,[{},{}],None,plan)
            self.assertEqual(run.call_count,2)
        out.stat=lambda:NS(st_size=plan['max_bytes']+1)
        with patch.object(studio_client,'run_encoder') as run:
            with self.assertRaisesRegex(RuntimeError,'Nothing was uploaded'):studio_client.encode_bounded(NS(),{'duration':1200},'in',out,[{},{}],None,plan)
            self.assertEqual(run.call_count,3)

    def test_size_abort_terminates_real_encoder_child(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'out.mkv';out.write_bytes(b'x'*2000)
            command=[sys.executable,'-u','-c','import time;print("out_time_us=1000000\\nspeed=1.0x\\nprogress=continue",flush=True);time.sleep(30)']
            original=subprocess.Popen;children=[]
            def spawn(*args,**kwargs):child=original(*args,**kwargs);children.append(child);return child
            bar=NS(n=0,update=Mock(),set_postfix=Mock(),close=Mock())
            with patch('colab_one_cell.subprocess.Popen',side_effect=spawn),patch('tqdm.auto.tqdm',return_value=bar):
                with self.assertRaises(EncodeSizeExceeded):run_encoder(Mock(),{'duration':2,'output_limit':1000},command,out,'Size cap')
            self.assertIsNotNone(children[0].poll())

class ExportLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_worker_is_rejected_before_download(self):
        from studio_bridge import StudioBridge,GpuError
        app=NS(state={'videos':[]})
        bridge=StudioBridge(app);bridge.active={'ready':True,'job':None,'quality_profiles':0}
        with self.assertRaisesRegex(GpuError,'reconnect'):await bridge.submit(NS(),'old.mkv')

    async def test_old_oversize_library_file_is_not_sent(self):
        import database_export
        app=NS(video_path=lambda info:NS(stat=lambda:NS(st_size=p.TELEGRAM_LIMIT+1)),bot=NS(send_file=AsyncMock()))
        panel=NS(edit=AsyncMock())
        await database_export.upload(app,{'name':'old-big.mkv'},panel,'token')
        app.bot.send_file.assert_not_awaited();self.assertIn('2 GB',panel.edit.call_args.args[0])

class ConnectedModeTests(unittest.IsolatedAsyncioTestCase):
    import test_studio
    asyncSetUp=test_studio.BridgeTests.asyncSetUp
    asyncTearDown=test_studio.BridgeTests.asyncTearDown
    async def test_idle_socket_receives_new_mode_and_busy_change_is_rejected(self):
        from websockets.asyncio.client import connect
        self.root_patch.start();(self.folder/'data/downloads').mkdir(parents=True)
        self.app.gpu=self.bridge;self.app.accept_lock=asyncio.Lock()
        try:
            async with connect(self.url) as ws:
                await self.test_studio.BridgeTests.handshake(self,ws)
                self.bridge.active['unified']=True
                session=self.bridge.active
                await p.select(self.app,p.HIGH)
                job=await self.bridge.submit(NS(id=1,document=NS(size=100,id=2)),'clip.mkv')
                request=json.loads(await ws.recv())
                self.assertIs(self.bridge.active,session)
                self.assertEqual(request['encode_mode'],p.HIGH);self.assertEqual(request['output_limit'],200)
                with self.assertRaises(Exception):await p.select(self.app,p.LOW)
                self.assertEqual(self.app.state['encode_mode'],p.HIGH)
                await self.bridge.cancel()
                await asyncio.gather(job['future'],return_exceptions=True)
        finally:self.root_patch.stop()
