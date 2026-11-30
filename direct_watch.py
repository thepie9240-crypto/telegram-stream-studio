"""Telegram signalling for a send-only, pre-encoded 720p/30 presentation."""
import asyncio
import contextlib
import json
import os
import sys
from telethon import functions, types, errors
from hd_cache import safe_cache_path
from watch_mode import WatchError


def connection_params(updates, presentation):
    return next(u.params.data for u in updates.updates
                if isinstance(u, types.UpdateGroupCallConnection) and bool(u.presentation) == presentation)


async def publish_direct(app, client, entity, info, *, limit_seconds=0):
    from bot import ROOT, bar, clock, esc
    cache = info.get('_direct_cache')
    if not cache:
        raise WatchError('Direct remux output එක සූදානම් නැහැ.')
    folder = app.video_path(info).parent
    from pathlib import Path
    video, audio = (Path(cache[key]) for key in ('video', 'audio'))
    if not video.is_file() or not audio.is_file():
        raise WatchError('Direct remux files හමු වුණේ නැහැ.')
    binary = ROOT / 'direct-publisher/packetizer-linux'
    if not binary.is_file():
        raise WatchError('HD publisher එක install කර නැහැ.')
    await app.watch.prepare_call(client, entity, info)
    call = await app.existing_call(client, entity)
    source = None
    presentation_joined = False
    ready = False
    ended = False
    started = None
    try:
        app.phase = 'joining_video_chat'
        await app.panel('🎞 <b>JOINING · DIRECT · COPY ONLY</b>\nPre-encoded video frames සම්බන්ධ කරනවා…', force=True)
        app.proc = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / 'ffmpeg_runner.py'), str(binary),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, 'GOMAXPROCS': '1', 'GOMEMLIMIT': '96MiB', 'DIRECT_CODEC': cache['codec'], 'DIRECT_PROFILE': cache['profile'], 'DIRECT_FPS': str(cache['fps']), 'DIRECT_FPS_INT': str(round(cache['fps']))})

        async def send(**fields):
            app.proc.stdin.write(json.dumps(fields).encode() + b'\n')
            await app.proc.stdin.drain()

        while True:
            line = await asyncio.wait_for(app.proc.stdout.readline(), 90)
            if not line:
                break
            event = json.loads(line)
            kind = event['event']
            if kind == 'main_params':
                source = int(json.loads(event['params'])['ssrc'])
                if source >= 2**31:
                    source -= 2**32
                updates = await client(functions.phone.JoinGroupCallRequest(
                    call=call, join_as=types.InputPeerSelf(), params=types.DataJSON(event['params']),
                    muted=False, video_stopped=True))
                await send(type='main_remote', remote=connection_params(updates, False))
            elif kind == 'screen_params':
                updates = await client(functions.phone.JoinGroupCallPresentationRequest(
                    call=call, params=types.DataJSON(event['params'])))
                presentation_joined = True
                await send(type='screen_remote', remote=connection_params(updates, True))
            elif kind == 'ready':
                with contextlib.suppress(errors.GroupcallNotModifiedError):
                    await client(functions.phone.EditGroupCallParticipantRequest(
                        call=call, participant=types.InputPeerSelf(), muted=False,
                        video_stopped=True, presentation_paused=False))
                await send(type='play', audio=str(audio), video=str(video))
                started = asyncio.get_running_loop().time()
            elif kind == 'error':
                raise WatchError('HD publisher connection එක නතර වුණා. නැවත Stream ඔබන්න.')
            elif kind == 'ended':
                ended = True
            elif kind == 'live':
                app.phase = 'watch_together_hd'
                app.position = float(event.get('position', 0))
                app.watch_av_delta = abs(float(event.get('audio_position', app.position)) - app.position)
                duration = cache['duration']
                fraction = app.position / duration
                await app.panel(
                    '🎞 <b>WATCH TOGETHER · DIRECT · COPY ONLY</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                    f'👥 {esc(entity.title)}\n🎬 {esc(info["name"])}\n\n'
                    f'<code>{bar(fraction)}</code> {min(1, fraction):.1%}\n'
                    f'⏱ {clock(app.position)} / {clock(duration)}\n'
                    f'📺 {cache["codec"].upper()} · {cache["fps"]:g} fps · Opus COPY\n'
                    '🎤 Group Video Chat එකට join වී screen share තෝරා Unmute කරන්න.\n'
                    '⏹ Stop: වීඩියෝව නවතී; කතාබහ දිගටම තියෙනවා.', force=not ready)
                ready = True
                if limit_seconds and started and asyncio.get_running_loop().time() - started >= limit_seconds:
                    await send(type='stop')
        code = await app.proc.wait()
        if code and not app.stop_requested:
            raise WatchError('HD publisher stopped. නැවත Stream ඔබන්න.')
        if not ready and not app.stop_requested:
            raise WatchError('Direct screen share එකට සම්බන්ධ වෙන්න බැරි වුණා.')
        if ended and not app.stop_requested:
            await app.send('✅ <b>Video finished</b>\nDirect screen share අවසන්. Group කතාබහ දිගටම කරගෙන යන්න පුළුවන්.')
    finally:
        await app.terminate_ffmpeg()
        if presentation_joined:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client(functions.phone.LeaveGroupCallPresentationRequest(call)), 10)
        if source is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client(functions.phone.LeaveGroupCallRequest(call=call, source=source)), 10)
