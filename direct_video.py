"""Isolated experimental original-media flow. No encoder or Colab fallback."""
import asyncio
import contextlib
from fractions import Fraction
from pathlib import Path
import secrets
import shutil
import tempfile
import time
from telethon import Button, types
from downloader import download_video
from gpu_bridge import inspect_media
from video_library import add, find, MAX_VIDEOS


async def prompt(app):
    app.direct_input='await_video'
    await app.send('🧪 <b>DIRECT VIDEO · EXPERIMENTAL</b>\n\nOriginal video/audio encode නොකර යැවීම පරීක්ෂා කරයි.\n'
                   'මුලින් වීඩියෝව forward කරන්න. Download අවසන් වූ පසු RTMP / Watch Together තෝරන්න.\n'
                   'Colab අවශ්‍ය නැහැ · /menu හරහා ඉවත් වන්න.',
                   [[Button.inline('🏠 Menu',b'home')]])


async def accept(app,message):
    from bot import UserError,DOWNLOADS,esc
    async with app.accept_lock:
        if not app.direct_input:raise UserError('මුලින් /direct_video යවන්න.')
        if app.busy:raise UserError('දැනට වැඩක් ක්‍රියාත්මකයි. එය අවසන් වූ පසු direct video එක එවන්න.')
        if (getattr(app,'preparation_task',None) and not app.preparation_task.done()) or (getattr(app.gpu,'active',None) or {}).get('job'):
            raise UserError('Colab preparation එක අවසන් වූ පසු Direct video එක එවන්න.')
        if len(app.state['videos'])>=MAX_VIDEOS:raise UserError(f'Library එක පිරී ඇත ({MAX_VIDEOS}/{MAX_VIDEOS}). මුලින් වීඩියෝවක් delete කරන්න.')
        doc=message.document
        name=next((a.file_name for a in doc.attributes if isinstance(a,types.DocumentAttributeFilename)),'video.mkv')
        extension=Path(name).suffix.lower()
        if not (doc.mime_type or '').startswith('video/') and extension not in ('.mkv','.mp4','.webm','.mov','.avi','.ts','.m4v','.flv','.wmv','.mpg','.mpeg','.m2ts','.mts','.vob','.ogv','.3gp','.mxf','.h264','.hevc'):
            raise UserError('වීඩියෝ file එකක් පමණක් එවන්න.')
        if doc.size+768*1024**2>shutil.disk_usage(DOWNLOADS).free:raise UserError('Original file එකට VPS disk ඉඩ ප්‍රමාණවත් නැහැ.')
        info={'name':name,'file':secrets.token_hex(12)+(extension or '.mkv'),'size':doc.size,'direct':True}
        from source_metadata import capture
        info.update(await capture(app.bot,message))
        app.stop_requested=False
        app.status_message=await app.send('📥 <b>DIRECT DOWNLOAD · TELEGRAM → VPS</b>\n'+esc(name))
        app.job=asyncio.create_task(download(app,message,info))


async def download(app,message,info):
    from bot import esc,size,bar
    path=app.video_path(info);partial=path.with_suffix(path.suffix+'.part')
    saved=False;started=time.monotonic()
    try:
        app.phase='direct_downloading'
        async def progress(current,total):
            rate=current/max(.01,time.monotonic()-started)
            await app.panel(f'📥 <b>DIRECT · ORIGINAL DOWNLOAD</b>\n{esc(info["name"])}\n\n'
                            f'<code>{bar(current/total)}</code> {current/total:.1%}\n{size(current)} / {size(total)} · {size(rate)}/s')
        await download_video(app.bot,message,partial,progress)
        if partial.stat().st_size!=info['size']:raise IOError('Incomplete direct download')
        partial.replace(path)
        try:
            metadata=await inspect_media(path)
            from unified_media import validate,source_fps
            duration=float(metadata.get('format',{}).get('duration',0))
            aac,opus=validate(metadata,duration)
            video=next(s for s in metadata['streams'] if s.get('codec_type')=='video')
            info.update(unified=True,duration=duration,width=video['width'],height=video['height'],fps=source_fps(metadata),
                audio_tracks=[{'index':i,'language':a.get('tags',{}).get('language','und'),'title':a.get('tags',{}).get('title',f'Audio {i+1}')} for i,a in enumerate(aac)],default_audio=0)
            info['watch_hd']={'unified':True,'source_file':info['file'],'width':video['width'],'height':video['height'],'duration':duration}
        except Exception:pass
        previous_last=app.state.get('last')
        entry=add(app.state,info)
        try:app.persist()
        except BaseException:
            app.state['videos'].remove(entry)
            app.state['last']=previous_last
            raise
        saved=True
        await menu(app,entry,message=app.status_message)
    except asyncio.CancelledError:pass
    except Exception as exc:await app.report_error(exc)
    finally:
        partial.unlink(missing_ok=True)
        if not saved:path.unlink(missing_ok=True)
        app.phase='idle'


async def menu(app,info,message=None):
    from bot import esc,size
    identifier=info['id']
    sender=(lambda text,buttons:app.edit(message,text,buttons)) if message is not None else app.send
    await sender('🧪 <b>[direct] '+esc(info['name'])+'</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                   f'💾 {size(info["size"])} · Original file\n'
                   'Video/audio copy only. No Colab / subtitle burn / automatic conversion.\n'
                   '✅ Download complete. දැන් RTMP හෝ Watch Together තෝරන්න.\n'
                   'තෝරන තුරු stream එකක් ආරම්භ වෙන්නේ නැහැ.\n'
                   '🔁 Stream කළොත් තිබෙන group call එක අවසන් කරයි.',
                   [[Button.inline('📡 Direct RTMP',('direct_stream:rtmp:'+identifier).encode())],
                    [Button.inline('🗣 Direct Watch Together',('direct_stream:watch:'+identifier).encode())],
                    [Button.inline('🗑 Delete',('erase:'+identifier).encode()),Button.inline('↩ Library',b'library')]])


async def launch(app,identifier,mode):
    from bot import UserError
    async with app.accept_lock:
        info=find(app.state,identifier)
        if not info or not info.get('direct') or mode not in ('rtmp','watch'):raise UserError('Direct video එක හමු වුණේ නැහැ.')
        if not app.video_path(info).is_file():raise UserError('Direct video file එක library එකේ නැහැ.')
        await app.replace_current_stream()
        app.state['audio']=info.get('default_audio',0)
        app.stop_requested=False
        app.status_message=await app.send('🧪 DIRECT '+mode.upper()+' · checking original codecs…')
        app.job=asyncio.create_task(app.run_job(None,{**info,'_direct_mode':mode}))


async def prepare(app,info,mode):
    from bot import UserError,DOWNLOADS
    metadata=await inspect_media(app.video_path(info))
    video=next((s for s in metadata['streams'] if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic')),None)
    audio=next((s for s in metadata['streams'] if s.get('codec_type')=='audio'),None)
    if not video or not audio:raise UserError('Direct stream සඳහා video සහ audio tracks දෙකම අවශ්‍යයි.')
    vc,ac=video.get('codec_name'),audio.get('codec_name')
    if info.get('unified'):
        from unified_media import validate
        duration=float(metadata.get('format',{}).get('duration',0))
        aac,opus=validate(metadata,duration)
        app.stream_audios=aac
        return video,aac[0],duration,None,None
    if mode=='rtmp' and (vc!='h264' or ac not in ('aac','mp3')):
        raise UserError(f'Direct RTMP: original codecs {vc} / {ac} නොගැළපේ. H.264 + AAC/MP3 අවශ්‍යයි. Original එක [direct] Library එකේ තියෙනවා; convert කළේ නැහැ.')
    duration=float(metadata.get('format',{}).get('duration',0) or 0)
    if mode=='rtmp':
        if video.get('pix_fmt') not in ('yuv420p','yuvj420p'):
            raise UserError('Direct RTMP සඳහා 8-bit 4:2:0 H.264 video අවශ්‍යයි. Re-encode fallback කළේ නැහැ.')
        return video,audio,duration,None,None
    if vc not in ('h264','vp8') or ac!='opus':
        raise UserError(f'Direct Watch: original codecs {vc} / {ac}. මේ experiment එක H.264 හෝ VP8 + Opus සඳහායි. Audio එකත් re-encode නොකරන නිසා Opus අවශ්‍යයි. Original එක Library එකේ සුරැකී ඇත.')
    fps=float(Fraction(video.get('avg_frame_rate') or video.get('r_frame_rate') or '0'))
    nominal=float(Fraction(video.get('r_frame_rate') or '0'))
    if abs(nominal-fps)>max(.001,fps*.001):raise UserError('Variable frame rate source එකක් මේ Direct Watch experiment එකට නොගැළපේ. Re-encode කළේ නැහැ.')
    if fps<=0 or fps>60 or (vc=='h264' and video.get('has_b_frames',0)):
        raise UserError('Direct Watch experimental reader: stable frame rate සහ B-frames නැති වීඩියෝවක් අවශ්‍යයි. Re-encode කළේ නැහැ.')
    if video.get('pix_fmt') not in ('yuv420p','yuvj420p'):raise UserError('Direct Watch සඳහා 8-bit 4:2:0 video අවශ්‍යයි. Original එක convert කළේ නැහැ.')
    if vc=='vp8' and abs(fps-round(fps))>.001:raise UserError('Direct VP8 සඳහා මේ reader එකට integer frame rate එකක් අවශ්‍යයි.')
    if app.video_path(info).stat().st_size+512*1024**2>shutil.disk_usage(DOWNLOADS).free:raise UserError('Lossless remux temporary files සඳහා disk ඉඩ මදි.')
    temporary=tempfile.TemporaryDirectory(prefix='direct-remux-',dir=DOWNLOADS)
    folder=Path(temporary.name);v=folder/('video.h264' if vc=='h264' else 'video.ivf');a=folder/'audio.ogg'
    command=['ffmpeg','-y','-v','error','-nostdin','-i',str(app.video_path(info)),'-map',f'0:{video["index"]}','-an','-c:v','copy']
    if vc=='h264':command+=['-bsf:v','h264_mp4toannexb,h264_metadata=aud=insert','-f','h264']
    else:command+=['-f','ivf']
    command+=[str(v),'-map',f'0:{audio["index"]}','-vn','-c:a','copy','-f','ogg',str(a)]
    try:
        app.phase='direct_remux'
        await app.panel('🧪 <b>DIRECT · LOSSLESS REMUX</b>\nVideo/audio copy only; encoder එකක් ක්‍රියාත්මක නැහැ.',force=True)
        app.proc=await asyncio.create_subprocess_exec(*command,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,start_new_session=True)
        code=await asyncio.wait_for(app.proc.wait(),180)
        if code:raise UserError('Original stream එක lossless remux කළ නොහැකියි. Re-encode fallback එකක් කළේ නැහැ.')
        profile='42e01f'
        if vc=='h264':
            with v.open('rb') as source:
                data=source.read(1024*1024)
            import re
            match=re.search(b'\x00\x00\x01\x67(...)',data,re.S)
            if not match:raise UserError('H.264 SPS profile එක කියවන්න බැහැ.')
            profile=match.group(1).hex()
        cache={'video':str(v),'audio':str(a),'duration':duration,'fps':fps,'codec':vc,'profile':profile}
        return video,audio,duration,temporary,cache
    except BaseException:
        await app.terminate_ffmpeg();temporary.cleanup();raise
