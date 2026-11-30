import unittest,subprocess,tempfile,json
from pathlib import Path
import unified_media
from video_library import entry_label
from studio_client import install_bundled_fonts
from subtitle_tools import prepare_subtitle

class NativeTests(unittest.TestCase):
    def test_real_dimensions_subtitles_and_pairs(self):
        install_bundled_fonts()
        for width,height in [(1920,1080),(1280,720),(854,480)]:
            with self.subTest(resolution=(width,height)),tempfile.TemporaryDirectory() as directory:
                p=Path(directory);source=p/'source.mkv';out=p/'out.mkv'
                result=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'color=s={width}x{height}:r=30:d=0.5',
                    '-f','lavfi','-i','sine=duration=0.5','-map','0:v','-map','1:a','-c:v','libx264','-preset','ultrafast','-threads','2','-c:a','aac',str(source)],capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr.decode())
                srt=p/'sub.srt';srt.write_text('1\n00:00:00,000 --> 00:00:01,000\nසිංහල පිල්ලම් English\n',encoding='utf8')
                graph=prepare_subtitle(srt,p,width,height)
                self.assertIn(f'PlayResY: {height}',(p/'converted.ass').read_text())
                cmd=unified_media.command(source,out,[{'tags':{'language':'jpn'}}],graph,encoder='libx264',geometry=(width,height))
                self.assertNotIn('scale=',cmd[cmd.index('-filter_complex')+1])
                result=subprocess.run(cmd,capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr.decode())
                meta=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(out)]))
                self.assertEqual((meta['streams'][0]['width'],meta['streams'][0]['height']),(width,height))
                unified_media.validate(meta,.5,(width,height))
                with self.assertRaises(ValueError):unified_media.validate(meta,.5,(320,240))

    def test_size_quality_settings_and_budget(self):
        size=100*1024**2;duration=1200;plan=unified_media.size_budget(size,duration,2)
        projected=(plan['h264']+plan['audio']*4)*duration/8
        self.assertAlmostEqual(projected/size,.985,delta=.001)
        cmd=unified_media.command('source','out',[{},{}],plan=plan,geometry=(1920,1080))
        for flag in ('p7','fullres','-spatial-aq','-rc-lookahead'):self.assertIn(flag,cmd)
        self.assertNotIn('-level:v',cmd)
        self.assertEqual(cmd.count('-c:v'),1)

    def test_library_single_files_only(self):
        base={'name':'Movie','size':150*1024**2}
        self.assertIn('[150.0 MB]',entry_label(0,{**base,'unified':True,'watch_hd':{}}))
        self.assertNotIn(' MB',entry_label(0,{**base,'watch_hd':{'video':'old.ivf'}}))
        self.assertIn('[150.0 MB]',entry_label(0,{**base,'direct':True}))

    def test_rotation_and_odd_dimensions(self):
        meta={'streams':[{'codec_type':'video','width':1920,'height':1080,'side_data_list':[{'rotation':90}]}]}
        self.assertEqual(unified_media.source_geometry(meta),(1080,1920))
        meta['streams'][0]['width']=1919
        with self.assertRaises(ValueError):unified_media.source_geometry(meta)
