import asyncio,json,subprocess,tempfile,time,unittest,wave,struct
from pathlib import Path
from studio_client import encode_command,package_hd
from hd_cache import validate_package,remove_cache
from audio_controls import rtmp_filter,switch_rtmp,tracks_from_metadata

def run(*args):
    return subprocess.run(args,check=True,capture_output=True)

def metadata(path):
    return json.loads(run('ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)).stdout)

class MultiAudioTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserve_validate_and_live_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);source=p/'source.mkv';output=p/'prepared.mp4'
            run('ffmpeg','-v','error','-f','lavfi','-i','color=size=320x180:rate=30:duration=8',
                '-f','lavfi','-i','sine=frequency=440:duration=8','-f','lavfi','-i','sine=frequency=880:duration=8',
                '-map','0:v','-map','1:a','-map','2:a','-c:v','libx264','-preset','ultrafast','-c:a','aac',
                '-metadata:s:a:0','language=eng','-metadata:s:a:0','title=English',
                '-metadata:s:a:1','language=jpn','-metadata:s:a:1','title=Japanese',str(source))
            audios=[s for s in metadata(source)['streams'] if s['codec_type']=='audio']
            command=encode_command(source,output,p/'video.ivf',p/'audio.ogg',0,encoder='libx264',audio_tracks=audios)
            result=subprocess.run(command,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr.decode()[-2000:])
            meta=metadata(output);tracks=tracks_from_metadata(meta)
            self.assertEqual([t['language'] for t in tracks],['eng','jpn'])
            self.assertEqual([t['title'] for t in tracks],['English','Japanese'])
            cache=await validate_package(package_hd(p,audios),p,8)
            self.assertEqual(len(cache['audio_tracks']),2)
            self.assertTrue(all((p/t['file']).exists() for t in cache['audio_tracks']))
            selected=[s for s in meta['streams'] if s['codec_type']=='audio']
            endpoint,graph=rtmp_filter(selected,0)
            wav=p/'switch.wav';live=p/'live.mkv'
            proc=await asyncio.create_subprocess_exec('ffmpeg','-v','error','-re','-i',str(output),
                '-filter_complex',graph,'-map','0:v:0','-map','[selected_audio]','-c:v','copy','-c:a','pcm_s16le','-ac','1','-ar','48000',str(live),stderr=asyncio.subprocess.PIPE)
            await asyncio.sleep(2.2)
            await switch_rtmp(endpoint,1)
            self.assertIsNone(proc.returncode)
            _,error=await proc.communicate()
            self.assertEqual(proc.returncode,0,error.decode())
            frames=json.loads(run('ffprobe','-v','error','-select_streams','v','-count_packets','-show_entries','stream=nb_read_packets','-of','json',str(live)).stdout)
            original=json.loads(run('ffprobe','-v','error','-select_streams','v','-count_packets','-show_entries','stream=nb_read_packets','-of','json',str(output)).stdout)
            self.assertEqual(int(frames['streams'][0]['nb_read_packets']),int(original['streams'][0]['nb_read_packets']))
            run('ffmpeg','-v','error','-i',str(live),'-vn','-c:a','copy',str(wav))
            with wave.open(str(wav)) as reader:
                rate=reader.getframerate();data=struct.unpack('<'+'h'*reader.getnframes(),reader.readframes(reader.getnframes()))
            def frequency(second):
                values=data[int(second*rate):int((second+1)*rate)]
                return sum(a<=0<b for a,b in zip(values,values[1:]))
            self.assertAlmostEqual(frequency(.5),440,delta=5)
            self.assertAlmostEqual(frequency(5),880,delta=5)
            remove_cache(p,cache)
            self.assertTrue(all(not (p/t['file']).exists() for t in cache['audio_tracks']))

if __name__=='__main__':unittest.main()
