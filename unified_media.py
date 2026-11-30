"""One stored Matroska video stream, paired AAC/Opus tracks per language."""
from pathlib import Path
import asyncio,shutil,tempfile
from fractions import Fraction

def source_fps(meta):
    video=next(s for s in meta['streams'] if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic'))
    for key in ('avg_frame_rate','r_frame_rate'):
        try:
            value=Fraction(video.get(key,'0'))
            if 0<float(value)<=240:return str(value)
        except (ValueError,ZeroDivisionError):pass
    raise ValueError('Source frame rate is missing or unsupported; it was not changed.')

def paired_audio(meta):
    audio=[s for s in meta['streams'] if s.get('codec_type')=='audio'];n=len(audio)//2
    if not 1<=n<=32 or len(audio)!=n*2:return False
    return (all(s.get('codec_name')=='aac' for s in audio[:n]) and all(s.get('codec_name')=='opus' for s in audio[n:])
        and all(s.get('channels')==2 and str(s.get('sample_rate'))=='48000' for s in audio)
        and all(a.get('tags',{}).get('language','und')==o.get('tags',{}).get('language','und') for a,o in zip(audio[:n],audio[n:])))

def video_copy_compatible(meta):
    try:source_geometry(meta);source_fps(meta)
    except (ValueError,StopIteration,KeyError):return False
    videos=[s for s in meta['streams'] if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic')]
    return len(videos)==1 and videos[0].get('codec_name')=='h264' and videos[0].get('pix_fmt')=='yuv420p' and not videos[0].get('has_b_frames',0) and videos[0].get('profile') in ('Baseline','Constrained Baseline') and not any(float(s.get('rotation',0))%360 for s in videos[0].get('side_data_list',[]))

def audio_copy_compatible(meta,mode):
    from encode_profiles import PROFILES,canonical
    if not paired_audio(meta):return False
    audios=[s for s in meta['streams'] if s.get('codec_type')=='audio'];n=len(audios)//2
    floors=PROFILES[canonical(mode)][-2:]
    return all(int(s.get('bit_rate') or 0)>=floors[0 if i<n else 1] for i,s in enumerate(audios))

def size_budget(size,duration,count):
    from encode_profiles import quality_budget,LOW
    return quality_budget(size,duration,count,LOW)

def source_geometry(meta):
    video=next(s for s in meta['streams'] if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic'))
    width,height=int(video['width']),int(video['height'])
    rotation=next((float(s.get('rotation',0)) for s in video.get('side_data_list',[]) if 'rotation' in s),0)
    if abs(rotation)%180==90:width,height=height,width
    if min(width,height)<16 or max(width,height)>4096 or width%2 or height%2:
        raise ValueError('Original resolution must have even dimensions between 16 and 4096 for Telegram H.264 4:2:0. It was not resized.')
    return width,height

def command(source,output,audios,subtitle_filter=None,plan=None,*,encoder='h264_nvenc',gpu_decode=False,geometry=None,fps='30/1',copy_video=False,copy_audio=False):
    if subtitle_filter:copy_video=False
    graph='format=yuv420p'
    if subtitle_filter:graph+=','+subtitle_filter
    cmd=['ffmpeg','-y','-hide_banner','-nostdin','-loglevel','error','-threads','2']
    if gpu_decode and not copy_video:cmd+=['-hwaccel','cuda']
    cmd+=['-i',str(source)]
    if copy_video:cmd+=['-map','0:v:0']
    else:cmd+=['-filter_complex_threads','2','-filter_complex','[0:v:0]'+graph+'[v]','-map','[v]']
    cmd+=['-progress','pipe:1','-stats_period','1']
    if copy_audio:cmd+=sum((['-map',f'0:a:{i}'] for i in range(len(audios)*2)),[])
    else:cmd+=sum((['-map',f'0:{item["index"]}' if 'index' in item else f'0:a:{i}'] for i,item in enumerate(audios)),[])*2
    cmd+=['-sn','-dn','-c:v','copy' if copy_video else encoder]
    if not copy_video:cmd+=['-profile:v','baseline','-bf','0','-g',str(max(1,round(float(Fraction(fps))*2))),'-pix_fmt','yuv420p','-fps_mode:v','passthrough']
    if not copy_video and encoder=='h264_nvenc':
        cmd+=['-preset','p7' if plan else 'p6','-tune','hq','-rc','vbr',
              '-multipass','fullres','-spatial-aq','1','-aq-strength','8','-rc-lookahead','32']
        cap=max(8000000,int(8000000*((geometry[0]*geometry[1])/(1280*720))*max(1,float(Fraction(fps))/30))) if geometry else 8000000
        cmd+=['-b:v',str(plan['h264']),'-maxrate',str(plan['h264']*2),'-bufsize',str(plan['h264']*4)] if plan else ['-cq','18','-b:v','0','-maxrate',str(cap),'-bufsize',str(cap*2)]
    elif not copy_video:cmd+=['-preset','ultrafast','-threads:v','2']+(['-b:v',str(plan['h264'])] if plan else ['-crf','22'])
    for group,codec in enumerate(('aac','libopus')):
        for i,item in enumerate(audios):
            n=group*len(audios)+i;tags=item.get('tags',{})
            cmd += [f'-c:a:{n}','copy' if copy_audio else codec]
            if not copy_audio:cmd += [f'-b:a:{n}',str(plan.get('aac' if group==0 else 'opus',plan['audio'])) if plan else ('192k' if group==0 else '160k'),f'-ac:a:{n}','2',f'-ar:a:{n}','48000']
            if group and not copy_audio:cmd += [f'-compression_level:a:{n}','10',f'-application:a:{n}','audio']
            cmd += [
                    f'-metadata:s:a:{n}','language='+str(tags.get('language','und'))[:16],
                    f'-metadata:s:a:{n}','title='+str(tags.get('title') or tags.get('handler_name') or f'Audio {i+1}')[:128]]
            if group and not copy_audio:cmd += [f'-frame_duration:a:{n}','20']
    return cmd+['-f','matroska',str(output)]

def validate(meta,duration,geometry=None):
    videos=[s for s in meta['streams'] if s.get('codec_type')=='video']
    audio=[s for s in meta['streams'] if s.get('codec_type')=='audio']
    n=len(audio)//2
    if (len(videos)!=1 or videos[0].get('codec_name')!='h264' or videos[0].get('pix_fmt')!='yuv420p'
        or min(videos[0].get('width',0),videos[0].get('height',0))<16 or max(videos[0].get('width',0),videos[0].get('height',0))>4096 or videos[0].get('has_b_frames',0)
        or not 1<=n<=32 or len(audio)!=2*n
        or any(s.get('codec_name')!='aac' for s in audio[:n]) or any(s.get('codec_name')!='opus' for s in audio[n:])
        or any(s.get('channels')!=2 or str(s.get('sample_rate'))!='48000' for s in audio)):
        raise ValueError('Invalid unified H.264 + paired AAC/Opus media.')
    source_fps(meta)
    if geometry and (videos[0]['width'],videos[0]['height'])!=tuple(geometry):raise ValueError('Output resolution differs from original.')
    length=float(meta.get('format',{}).get('duration',0))
    import math
    if not math.isfinite(length) or abs(length-duration)>max(3,duration*.01):raise ValueError('Unified duration mismatch.')
    for a,o in zip(audio[:n],audio[n:]):
        if a.get('tags',{}).get('language','und')!=o.get('tags',{}).get('language','und'):raise ValueError('Audio language pairs differ.')
    return audio[:n],audio[n:]

async def publish(app,client,entity,info,*,limit_seconds=0):
    from gpu_bridge import inspect_media
    from watch_mode import WatchError
    from watch_hd import publish_hd
    if not getattr(app,'playback_id',None):
        app.playback_id=__import__('secrets').token_hex(4)
        app.stream_audio=app.state['audio']
    app.stream_duration=info['duration']
    source=app.video_path(info)
    meta=await inspect_media(source)
    aac,opus=validate(meta,info['duration'])
    info={**info,'fps':source_fps(meta)}
    if app.stream_info:app.stream_info['fps']=info['fps']
    from watch_recovery import publish as publish_packets
    return await publish_packets(app,client,entity,info,opus,limit_seconds=limit_seconds)
