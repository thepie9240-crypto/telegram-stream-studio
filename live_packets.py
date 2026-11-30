"""Bounded packet pipes: no whole-video disk copy and only selected Opus input."""
import asyncio,os,sys,signal,tempfile,re,time
from pathlib import Path

async def publish(app,client,entity,info,opus,*,limit_seconds=0):
    from bot import ROOT
    from watch_hd import publish_hd
    from watch_mode import WatchError
    source=app.video_path(info);began=time.monotonic()
    await app.panel('🎞 Watch Together · H.264 / Opus\nPreparing live packet pipes · මුළු video එකම කලින් copy කරන්නේ නැහැ.',force=True)
    cmd=['ffmpeg','-v','error','-nostdin','-i',str(source),'-map','0:v:0','-frames:v','1','-an','-c:v','copy',
         '-bsf:v','h264_mp4toannexb,h264_metadata=aud=insert','-f','h264','pipe:1']
    app.proc=await asyncio.create_subprocess_exec(*cmd,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,start_new_session=True)
    try:
        data,error=await asyncio.wait_for(app.proc.communicate(),25)
        if app.proc.returncode:raise WatchError('H.264 header probe failed.')
    finally:await app.terminate_ffmpeg()
    match=re.search(b'\x00\x00\x01\x67(...)',data,re.S)
    if not match:raise WatchError('H.264 profile missing.')
    with tempfile.TemporaryDirectory(prefix='watch-unified-',dir=source.parent) as directory:
        folder=Path(directory);video=folder/'video.h264';os.mkfifo(video,0o600)
        tracks=[];producers={};serial=0;audio_key=None;video_key=None;timing_path=None
        for i in range(len(opus)):
            tracks.append({'file':f'initial-audio-{i}.ogg'})
        async def spawn(key,command):
            producers[key]=await asyncio.create_subprocess_exec(sys.executable,str(ROOT/'ffmpeg_runner.py'),*command,
                stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,start_new_session=True)
        async def terminate(proc):
            if proc.returncode is None:
                try:os.killpg(proc.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:await asyncio.wait_for(proc.wait(),2)
                except asyncio.TimeoutError:
                    try:os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    await proc.wait()
        async def audio_input(index,offset):
            nonlocal serial,audio_key
            serial+=1;key=('audio',serial);path=folder/f'audio-{serial}.ogg';os.mkfifo(path,0o600)
            clock=folder/f'audio-clock-{serial}.crc';os.mkfifo(clock,0o600)
            await spawn(key,['ffmpeg','-y','-v','error','-nostdin','-copyts','-ss',f'{offset:.6f}','-i',str(source),'-map',f'0:{opus[index]["index"]}',
                '-vn','-c:a','copy','-f','tee',f'[f=ogg:page_duration=20000:flush_packets=1]{path}|[f=framecrc:flush_packets=1]{clock}'])
            audio_key=key
            return {'audio':str(path),'audio_timing':str(clock),'offset':offset}
        async def video_input(offset):
            nonlocal serial,video_key,timing_path
            serial+=1;key=('video',serial);path=folder/f'video-{serial}.h264';os.mkfifo(path,0o600)
            timing_path=folder/f'timing-{serial}.crc';os.mkfifo(timing_path,0o600)
            await spawn(key,['ffmpeg','-y','-v','error','-nostdin','-copyts','-ss',f'{offset:.6f}','-i',str(source),'-map','0:v:0','-an','-c:v','copy',
                '-bsf:v','h264_mp4toannexb,h264_metadata=aud=insert','-f','tee',f'[f=h264:flush_packets=1]{path}|[f=framecrc:flush_packets=1]{timing_path}'])
            video_key=key
            return str(path)
        async def prepare_audio(index):
            from playback_controls import estimate
            offset=max(0,estimate(app)-.3)
            return await audio_input(index,offset)
        async def selected(index):
            for key,proc in list(producers.items()):
                if key not in (audio_key,video_key):
                    await terminate(proc);producers.pop(key,None)
        async def seek(target):
            from playback_controls import keyframe
            offset=await keyframe(source,target,info['duration'])
            audio=await audio_input(app.stream_audio,offset)
            video=await video_input(offset)
            return {**audio,'video':video,'timing':str(timing_path),'track':app.stream_audio}
        try:
            offset=0
            if info.get('_resume_position'):
                from playback_controls import keyframe
                offset=await keyframe(source,info['_resume_position'],info['duration'])
            first=await audio_input(getattr(app,'stream_audio',app.state['audio']),offset)
            first_video=await video_input(offset)
            tracks[getattr(app,'stream_audio',app.state['audio'])]['file']=Path(first['audio']).name
            cache={'width': info.get('width',1280), 'height': info.get('height',720), 'video':Path(first_video).name,'audio':Path(first['audio']).name,'audio_tracks':tracks,'duration':info['duration'],
                   'source_file':info['file'],'codec':'h264','profile':match.group(1).hex(),'fps':info.get('fps','30'),'timing':str(timing_path),'audio_timing':first['audio_timing']}
            app.watch_preparation_seconds=time.monotonic()-began
            await publish_hd(app,client,entity,{**info,'watch_hd':cache,'_watch_folder':str(folder),'_source_offset':offset,
                '_audio_prepare':prepare_audio,'_audio_selected':selected,'_seek_prepare':seek},limit_seconds=limit_seconds)
        finally:
            await asyncio.gather(*(terminate(p) for p in producers.values()),return_exceptions=True)
