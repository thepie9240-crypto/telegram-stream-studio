"""Telegram signalling for a send-only, pre-encoded 720p/30 presentation."""
import asyncio
import contextlib
import json
import os
import sys
from telethon import functions, types, errors
from hd_cache import safe_cache_path
from watch_mode import WatchError
from playback_lifecycle import set_paused,position


def connection_params(updates, presentation):
    return next(u.params.data for u in updates.updates
                if isinstance(u, types.UpdateGroupCallConnection) and bool(u.presentation) == presentation)


async def publish_hd(app, client, entity, info, *, limit_seconds=0):
    from bot import ROOT, bar, clock, esc
    cache = info.get('watch_hd')
    if not cache:
        raise WatchError('720p HD cache එක මුලින් Colab Prepare → Watch 720p හරහා සකස් කරන්න.')
    if cache.get('source_file', info['file']) != info['file']:
        raise WatchError('මේ video එකට අදාළ HD cache එක නැවත සකස් කරන්න.')
    tracks = cache.get('audio_tracks', [])
    if not tracks and cache.get('audio_track', 0) != app.state['audio']:
        raise WatchError('තෝරාගත් Audio Track එකට HD cache එක නැවත සකස් කරන්න, හෝ කලින් audio track එක තෝරන්න.')
    folder = __import__('pathlib').Path(info['_watch_folder']) if info.get('_watch_folder') else app.video_path(info).parent
    video, audio = (safe_cache_path(folder, cache[key]) for key in ('video', 'audio'))
    if tracks:
        chosen=getattr(app,'stream_audio',app.state['audio'])
        if not 0 <= chosen < len(tracks):
            raise WatchError('Audio track එක මේ cache එකේ නැහැ.')
        audio = safe_cache_path(folder, tracks[chosen]['file'])
    import stat
    def readable(path):
        return path.exists() and (path.is_file() or stat.S_ISFIFO(path.stat().st_mode))
    if not readable(video) or not readable(audio):
        raise WatchError('HD cache files හමු වුණේ නැහැ. Colab Prepare → Watch 720p භාවිත කරන්න.')
    binary = ROOT / ('unified-publisher/packetizer-linux' if cache.get('codec') == 'h264' else 'hd-publisher/packetizer-linux')
    if not binary.is_file():
        raise WatchError('HD publisher එක install කර නැහැ.')
    await app.watch.prepare_call(client, entity, info)
    call = await app.existing_call(client, entity)
    source = None
    app.watch_call_ref=call
    presentation_joined = False
    ready = False
    ended = False
    started = None
    pending_audio = {}
    pending_control = {}
    command_id = 0
    monitor_task=None
    live_started=asyncio.Event()
    screen_source=None
    resolution=f'{cache.get("width",1280)}×{cache.get("height",720)}'
    try:
        app.phase = 'joining_video_chat'
        await app.panel(f'🎞 <b>JOINING · {resolution} / 30 fps</b>\nPre-encoded video frames සම්බන්ධ කරනවා…', force=True)
        app.proc = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / 'ffmpeg_runner.py'), str(binary),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, 'GOMAXPROCS': '1', 'GOMEMLIMIT': '96MiB', 'DIRECT_CODEC': cache.get('codec', 'vp8'), 'DIRECT_PROFILE': cache.get('profile','42e01f'), 'DIRECT_FPS': str(float(__import__('fractions').Fraction(cache.get('fps','30')))), 'CONTROLLED_PLAYBACK': '1' if info.get('_seek_prepare') else '0'})

        async def send(**fields):
            app.proc.stdin.write(json.dumps(fields).encode() + b'\n')
            await app.proc.stdin.drain()

        async def switch_audio(index):
            nonlocal command_id
            if not 0 <= index < len(tracks):
                raise WatchError('Audio track එක මේ cache එකේ නැහැ.')
            future = asyncio.get_running_loop().create_future()
            command_id+=1
            identifier=command_id if info.get('_seek_prepare') else index
            pending_audio[identifier] = future
            try:
                fields=await info['_audio_prepare'](index) if info.get('_audio_prepare') else {'audio':str(safe_cache_path(folder, tracks[index]['file']))}
                await send(type='audio', id=identifier, track=index, **fields)
                await asyncio.wait_for(future, 30)
                if info.get('_audio_selected'):await info['_audio_selected'](index)
            except asyncio.TimeoutError as exc:
                # Never allow a timed-out FIFO command to apply later unseen.
                await app.terminate_ffmpeg()
                raise WatchError('Audio change timeout. Sender එක නතර කළා; පසුව අහඹු track change එකක් යෙදෙන්නේ නැහැ. නැවත Stream කරන්න.') from exc
            finally:
                pending_audio.pop(identifier, None)

        async def control(action,value):
            nonlocal command_id
            command_id+=1;identifier=command_id
            future=asyncio.get_running_loop().create_future();pending_control[identifier]=future
            try:
                if action=='pause':await send(type='pause',id=identifier,paused=bool(value))
                else:
                    fields=await info['_seek_prepare'](value)
                    await send(type='seek',id=identifier,**fields)
                await asyncio.wait_for(future,15)
                if action=='seek':await info['_audio_selected'](app.stream_audio)
            except asyncio.TimeoutError as exc:
                await app.terminate_ffmpeg()
                raise WatchError('Playback control timeout. නැවත Stream කරන්න.') from exc
            finally:pending_control.pop(identifier,None)

        while True:
            line = await asyncio.wait_for(app.proc.stdout.readline(), 90)
            if not line:
                break
            if info.get('_watch_recovery') and getattr(app,'watch_interruption',None):break
            event = json.loads(line)
            kind = event['event']
            if kind == 'main_params':
                if info.get('_resume_guard'):await info['_resume_guard']()
                source = int(json.loads(event['params'])['ssrc'])
                if source >= 2**31:
                    source -= 2**32
                updates = await client(functions.phone.JoinGroupCallRequest(
                    call=call, join_as=types.InputPeerSelf(), params=types.DataJSON(event['params']),
                    muted=False, video_stopped=True))
                await send(type='main_remote', remote=connection_params(updates, False))
            elif kind == 'screen_params':
                screen_source=int(json.loads(event['params'])['ssrc'])
                if screen_source>=2**31:screen_source-=2**32
                updates = await client(functions.phone.JoinGroupCallPresentationRequest(
                    call=call, params=types.DataJSON(event['params'])))
                presentation_joined = True
                await send(type='screen_remote', remote=connection_params(updates, True))
            elif kind == 'ready':
                with contextlib.suppress(errors.GroupcallNotModifiedError):
                    await client(functions.phone.EditGroupCallParticipantRequest(
                        call=call, participant=types.InputPeerSelf(), muted=False,
                        video_stopped=True, presentation_paused=False))
                await send(type='play', audio=str(audio), video=str(video),timing=cache.get('timing',''),audio_timing=cache.get('audio_timing',''),track=getattr(app,'stream_audio',app.state['audio']),offset=info.get('_source_offset',0),start_at=info.get('_resume_position',0))
                started = asyncio.get_running_loop().time()
            elif kind in ('audio_changed', 'audio_error'):
                future = pending_audio.get(event.get('id',event.get('track')))
                if kind=='audio_changed':app.stream_audio=int(event['track'])
                if future and not future.done():
                    if kind == 'audio_changed': future.set_result(True)
                    else: future.set_exception(WatchError('Audio track එක මාරු කළ නොහැකි වුණා. කලින් track එක දිගටම යනවා.'))
            elif kind in ('control_ack','control_error'):
                future=pending_control.get(event.get('id'))
                if kind=='control_ack':
                    set_paused(app,event.get('paused',False))
                    app.position=float(event.get('position',app.position))
                    app.position_updated=__import__('time').monotonic()
                if future and not future.done():
                    if kind=='control_ack':future.set_result(True)
                    else:future.set_exception(WatchError('Playback control failed; previous stream retained.'))
            elif kind == 'video_codec':
                app.watch_video_payload_type = event.get('payload_type')
            elif kind == 'error':
                raise WatchError('HD publisher connection එක නතර වුණා. නැවත Stream ඔබන්න.')
            elif kind == 'ended':
                ended = True
            elif kind == 'live':
                if not ready and info.get('_watch_recovery'):
                    from watch_recovery import monitor
                    app.watch_joined_once=True;app.watch_cycle_live=True
                    app.watch_confirmed_position=float(event.get('position',0))
                    app.watch_recovery_state=None
                    app.watch_join_sources=tuple(s for s in (source,screen_source) if s is not None)
                    live_started.set()
                    monitor_task=asyncio.create_task(monitor(app,client,call,app.watch_join_sources,live_started))
                    pending=getattr(app,'watch_resume_future',None)
                    if pending and not pending.done():pending.set_result(True)
                app.phase = 'watch_together_hd'
                if tracks: app.audio_switch = switch_audio
                if info.get('_seek_prepare'):app.playback_ctl=control
                set_paused(app,event.get('paused',False))
                if 'track' in event:app.stream_audio=int(event['track'])
                app.position_updated=__import__('time').monotonic()
                app.position = float(event.get('position', 0))
                app.watch_confirmed_position=app.position
                app.watch_av_delta = abs(float(event.get('audio_position', app.position)) - app.position)
                duration = cache['duration']
                fraction = app.position / duration
                await app.panel(
                    f'🎞 <b>WATCH TOGETHER · {resolution} / 30 fps</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                    f'👥 {esc(entity.title)}\n🎬 {esc(info["name"])}\n\n'
                    f'<code>{bar(fraction)}</code> {min(1, fraction):.1%}\n'
                    f'⏱ {clock(app.position)} / {clock(duration)}\n'
                    f'🔊 Audio track {getattr(app,"stream_audio",app.state["audio"]) + 1}\n'
                    f'📺 {cache.get("codec","vp8").upper()} {resolution} · 30 fps · Opus audio\n'
                    '🎤 Group Video Chat එකට join වී screen share තෝරා Unmute කරන්න.\n'
                    '⏹ Stop: වීඩියෝව නවතී; කතාබහ දිගටම තියෙනවා.', force=not ready)
                ready = True
                if limit_seconds and started and asyncio.get_running_loop().time() - started >= limit_seconds:
                    await send(type='stop')
        code = await app.proc.wait()
        if info.get('_watch_recovery') and getattr(app,'watch_interruption',None):raise app.watch_interruption
        if info.get('_watch_recovery') and ready and not app.stop_requested and not limit_seconds:
            unexpected_end=not ended or app.position<cache['duration']-max(2,cache['duration']*.005)
            if unexpected_end:
                from watch_recovery import WatchInterrupted
                app.watch_interruption=WatchInterrupted(position(app),call,
                    tuple(s for s in (source,screen_source) if s is not None))
                raise app.watch_interruption
        if code and not app.stop_requested:
            raise WatchError('HD publisher stopped. නැවත Stream ඔබන්න.')
        if not ready and not app.stop_requested:
            raise WatchError('Screen share එකට සම්බන්ධ වෙන්න බැරි වුණා.')
        if ended and not app.stop_requested:
            await app.send('✅ <b>Video finished</b>\nScreen share අවසන්. Group කතාබහ දිගටම කරගෙන යන්න පුළුවන්.')
    except Exception as exc:
        if info.get('_watch_recovery') and getattr(app,'watch_joined_once',False) and not ended and not app.stop_requested:
            if not getattr(app,'watch_interruption',None):
                from watch_recovery import WatchInterrupted
                app.watch_interruption=WatchInterrupted(position(app),call,
                    tuple(s for s in (source,screen_source) if s is not None))
            raise app.watch_interruption from exc
        raise
    finally:
        if monitor_task:
            monitor_task.cancel();await asyncio.gather(monitor_task,return_exceptions=True)
        interrupted=bool(info.get('_watch_recovery') and getattr(app,'watch_interruption',None))
        app.audio_switch = None
        app.playback_ctl = None
        for future in pending_control.values():
            if not future.done():future.set_exception(WatchError('Stream ended.'))
        for future in pending_audio.values():
            if not future.done(): future.set_exception(WatchError('Stream එක අවසන් වුණා.'))
        await app.terminate_ffmpeg()
        if presentation_joined and not interrupted:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client(functions.phone.LeaveGroupCallPresentationRequest(call)), 10)
        if source is not None and not interrupted:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client(functions.phone.LeaveGroupCallRequest(call=call, source=source)), 10)
