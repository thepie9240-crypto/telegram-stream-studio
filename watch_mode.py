"""Controller for an isolated screen-share publisher in a normal group call."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import sys

from telethon import functions, types, utils, errors


class WatchError(Exception):
    pass


class WatchPublisher:
    def __init__(self, app):
        self.app = app

    async def prepare_call(self, client, entity, info):
        # Joining an existing normal call is safe; RTMP calls cannot be converted.
        existing = await self.app.existing_call(client, entity)
        if existing:
            full = await client(functions.phone.GetGroupCallRequest(existing, limit=1))
            if getattr(full.call, 'rtmp_stream', False):
                raise WatchError('Group එකේ RTMP live එකක් තියෙනවා. එය අවසන් කර Watch Together නැවත ආරම්භ කරන්න.')
            if getattr(full.call, 'schedule_date', None):
                raise WatchError('Scheduled Video Chat එක මුලින් ආරම්භ කරන්න.')
            return False
        await self.app.create_owned_call(client, entity, '🎬 Watch Together · ' + info['name'][:70], rtmp=False)
        call = types.InputGroupCall(self.app.call['id'], self.app.call['access_hash'])
        with contextlib.suppress(errors.GroupcallNotModifiedError):
            await client(functions.phone.ToggleGroupCallSettingsRequest(call=call, join_muted=False))
        return True

    async def publish(self, client, entity, info, duration, *, limit_seconds=0):
        if info.get('unified'):
            from unified_media import publish
            return await publish(self.app, client, entity, info, limit_seconds=limit_seconds)
        if self.app.state.get('watch_quality') == '720p':
            from watch_hd import publish_hd
            return await publish_hd(self.app, client, entity, info, limit_seconds=limit_seconds)
        from bot import ROOT, bar, clock, esc
        interpreter = ROOT / '.calls-venv/bin/python'
        if not interpreter.is_file():
            raise WatchError('Watch Together publisher එක VPS එකේ install කර නැහැ.')
        await self.prepare_call(client, entity, info)
        job = {'file': info['file'], 'group': utils.get_peer_id(entity), 'audio': self.app.state['audio'],
               'quality': self.app.state.get('watch_quality', '180p'), 'limit_seconds': limit_seconds}
        self.app.phase = 'joining_video_chat'
        await self.app.panel('🗣 <b>JOINING GROUP VIDEO CHAT</b>\n' + esc(entity.title) +
                             '\nScreen share සහ video audio සම්බන්ධ කරනවා…', force=True)
        self.app.proc = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / 'ffmpeg_runner.py'), str(interpreter), str(ROOT / 'watch_worker.py'),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1'})
        self.app.proc.stdin.write(json.dumps(job).encode() + b'\n')
        await self.app.proc.stdin.drain()
        self.app.proc.stdin.close()
        ready = False
        ended = False
        while True:
            try:
                line = await asyncio.wait_for(self.app.proc.stdout.readline(), 100)
            except asyncio.TimeoutError:
                raise WatchError('Video Chat connection එක ප්‍රතිචාර දක්වන්නේ නැහැ. Stop කර නැවත උත්සාහ කරන්න.')
            if not line:
                break
            try:
                event = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue  # Ignore native library banners; never log raw native payloads.
            if event.get('event') == 'error':
                raise WatchError('Watch Together publisher නතර වුණා: <code>' + esc(event.get('kind', 'Error')) +
                                 '</code>. 180p quality එකෙන් නැවත උත්සාහ කරන්න; RTMP mode එකත් භාවිත කළ හැකියි.')
            if event.get('event') == 'ended':
                ended = True
            if event.get('event') != 'live':
                continue
            self.app.phase = 'watch_together'
            self.app.position = float(event.get('position', 0))
            fraction = self.app.position / duration if duration else 0
            await self.app.panel(
                f'🗣 <b>WATCH TOGETHER · SCREEN SHARE</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                f'👥 {esc(entity.title)}\n🎬 {esc(info["name"])}\n\n'
                f'<code>{bar(fraction)}</code> {min(1, fraction):.1%}\n'
                f'⏱ {clock(self.app.position)} / {clock(duration)}\n'
                f'📺 {event.get("height")}p · {event.get("fps")} fps\n'
                f'💾 Publisher RAM {event.get("rss_mb")} MB\n\n'
                'Group Video Chat එකට join වෙලා screen share එක තෝරන්න.\n'
                '🎤 Unmute කරලා එකිනෙකා සමඟ කතා කරන්න පුළුවන්.\n'
                '⏹ Stop කළාම වීඩියෝව නවතී; group කතාබහ දිගටම තියෙනවා.', force=not ready)
            ready = True
        code = await self.app.proc.wait()
        if code and not self.app.stop_requested:
            raise WatchError(f'Watch Together sender exited ({code}). නැවත උත්සාහ කරන්න හෝ 180p quality තෝරන්න.')
        if not ready and not self.app.stop_requested:
            raise WatchError('Video Chat එකට සම්බන්ධ වෙන්න බැරි වුණා.')
        if ended and not self.app.stop_requested:
            await self.app.send('✅ <b>Video finished</b>\nScreen share අවසන්. Group Video Chat එකේ කතාබහ දිගටම කරගෙන යන්න පුළුවන්.')
