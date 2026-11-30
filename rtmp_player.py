"""Live RTMP controls retain the Telegram call; seeking reconnects the publisher."""
import asyncio,contextlib,os,signal,sys,time
from playback_controls import keyframe
from playback_lifecycle import set_paused,check_resume

async def publish(app,info,entity,video,audios,duration,destination,secret):
    from bot import ROOT,UserError,bar,clock,esc
    from audio_controls import rtmp_filter,switch_rtmp
    offset=0.;restart=None;ready=None;endpoint=None;selected=0 if info.get("direct") and not info.get('unified') else app.stream_audio
    # Prepared AAC is already suitable for RTMP. Decoding every language and
    # re-encoding the selection used extra CPU and another lossy generation.
    copy_audio=bool(info.get('direct')) or all(a.get('codec_name')=='aac' and a.get('channels',2)<=2 for a in audios)
    app.stream_audio=selected
    app.playback_paused=False;app.stream_duration=duration
    async def audio(index):
        nonlocal selected
        if copy_audio:
            selected=index;app.stream_audio=index
            await control('seek',app.position)
            return
        if not app.playback_paused and endpoint:
            try:await switch_rtmp(endpoint,index)
            except Exception:
                with contextlib.suppress(Exception):await switch_rtmp(endpoint,selected)
                raise
        selected=index;app.stream_audio=index
    async def control(action,value):
        nonlocal restart,ready
        if action=='pause':
            if not value:check_resume(app)
            if app.playback_paused==bool(value):return
            if value:
                os.killpg(app.proc.pid,signal.SIGSTOP);set_paused(app,True)
            else:
                set_paused(app,False)
                restart=app.position
                ready=asyncio.get_running_loop().create_future()
                os.killpg(app.proc.pid,signal.SIGCONT);os.killpg(app.proc.pid,signal.SIGTERM)
                await asyncio.wait_for(ready,20)
            app.position_updated=time.monotonic()
        else:
            restart=await keyframe(app.video_path(info),value,duration)
            ready=asyncio.get_running_loop().create_future()
            os.killpg(app.proc.pid,signal.SIGCONT)
            os.killpg(app.proc.pid,signal.SIGTERM)
            await asyncio.wait_for(ready,20)
    app.playback_ctl=control
    try:
        while True:
            command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error','-readrate','1']
            if offset>0:command+=['-ss',f'{offset:.3f}']
            command+=['-i',str(app.video_path(info))]
            endpoint=None
            if len(audios)>1 and not copy_audio:
                endpoint,graph=rtmp_filter(audios,selected)
                command+=['-filter_complex',graph,'-map',f'0:{video["index"]}','-map','[selected_audio]']
            else:command+=['-map',f'0:{video["index"]}','-map',f'0:{audios[selected]["index"]}']
            command+=['-sn','-dn','-c:v','copy']
            command+=['-c:a','copy'] if copy_audio else ['-c:a','aac','-b:a','192k','-ac','2','-ar','48000']
            command+=['-threads','1','-max_muxing_queue_size','512','-progress','pipe:1','-stats_period','0.5',
                      '-f','flv','-flvflags','no_duration_filesize',destination]
            app.proc=await asyncio.create_subprocess_exec(sys.executable,str(ROOT/'ffmpeg_runner.py'),*command,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,start_new_session=True)
            app.audio_switch=audio;app.position=offset;app.position_updated=time.monotonic()
            errors=[]
            async def read_errors(proc):
                async for line in proc.stderr:
                    errors.append(line.decode(errors='replace').replace(destination,'[destination]').replace(secret,'[hidden]')[:300]);del errors[:-5]
            reader=asyncio.create_task(read_errors(app.proc));last_progress=time.monotonic();startup=True
            try:
                while True:
                    try:line=await asyncio.wait_for(app.proc.stdout.readline(),1)
                    except asyncio.TimeoutError:
                        if app.playback_paused:continue
                        if time.monotonic()-last_progress>90:raise UserError('RTMP sender progress timeout.')
                        continue
                    if not line:break
                    k,_,v=line.decode(errors='replace').strip().partition('=')
                    if k=='out_time_us':
                        with contextlib.suppress(ValueError):app.position=offset+max(0,int(v)/1e6);app.position_updated=time.monotonic()
                    if k=='progress':
                        last_progress=time.monotonic();app.phase='streaming'
                        first_progress=startup
                        if startup:
                            startup=False
                            if app.playback_paused:os.killpg(app.proc.pid,signal.SIGSTOP)
                            if ready and not ready.done():ready.set_result(True)
                        fraction=min(1,app.position/duration) if duration else 0
                        await app.panel(f'🔴 <b>RTMP · LIVE</b>\n{esc(entity.title)}\n{esc(info["name"])}\n'
                            f'<code>{bar(fraction)}</code> {fraction:.1%}\n⏱ {clock(app.position)} / {clock(duration)}\n'
                            f'🔊 Audio track {app.stream_audio+1}\nH.264 copy · AAC\nRTMP seek/pause may take time to appear through the Telegram buffer.',force=first_progress)
                code=await app.proc.wait();await reader
                if restart is not None:
                    offset=restart;restart=None;continue
                if code and not app.stop_requested:
                    __import__('logging').getLogger('streambot').warning('RTMP diagnostic: %s',''.join(errors))
                    raise UserError('RTMP publisher stopped. නැවත Stream කරන්න.')
                if not app.stop_requested:await app.send('✅ <b>Video finished</b>\n'+esc(info['name']))
                break
            finally:
                await app.terminate_ffmpeg();await asyncio.gather(reader,return_exceptions=True)
    finally:
        app.playback_ctl=None;app.audio_switch=None
        if ready and not ready.done():ready.set_exception(UserError('RTMP stream ended.'))
