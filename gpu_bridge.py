"""One explicitly requested notebook encode; no background worker queue.

The WebSocket listens on localhost only. Colab accesses it through a restricted
SSH forwarding account and a per-video, one-use ticket. No Telegram credentials
or general-purpose VPS SSH credentials are sent to the notebook.
"""
import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import time

from websockets.asyncio.server import serve
from hd_cache import validate_package, remove_cache, CacheError

BLOCK = 512 * 1024


class GpuError(Exception):
    pass


async def inspect_media(path):
    process = await asyncio.create_subprocess_exec(
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 40)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise GpuError('Video file එක කියවන්න බැහැ.')
    return json.loads(output)


class GpuBridge:
    def __init__(self, app, *, port=8768):
        self.app = app
        self.port = port
        self.server = None
        self.active = None

    async def start(self):
        self.server = await serve(self.handle, '127.0.0.1', self.port, compression=None,
                                  max_size=BLOCK + 32768, max_queue=4,
                                  ping_interval=None, close_timeout=3)
        if self.port == 0:
            self.port = self.server.sockets[0].getsockname()[1]

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def ticket(self, token, *, kind='h264'):
        root = Path(__file__).resolve().parent
        key = root / 'data' / 'colab_transfer_key'
        host_key = root / 'data' / 'colab_host_key.pub'
        if not key.is_file() or not host_key.is_file():
            raise GpuError('Colab transfer key එක VPS එකේ සකස් කර නැහැ.')
        if not os.environ.get('COLAB_VPS_HOST', '').strip():
            raise GpuError('Set COLAB_VPS_HOST in your private .env before connecting Colab.')
        config = {'v': 1, 'host': os.environ.get('COLAB_VPS_HOST', '').strip(),
                  'port': 22, 'user': 'colab-encode', 'host_key': host_key.read_text().strip(),
                  'key': key.read_text(), 'ws_port': self.port, 'token': token, 'kind': kind}
        return base64.urlsafe_b64encode(json.dumps(config, separators=(',', ':')).encode()).decode().rstrip('=')

    async def encode(self, info):
        if self.active:
            raise GpuError('GPU job එකක් දැනටමත් තියෙනවා.')
        path = self.app.video_path(info)
        kind = info.get('_gpu_kind', 'h264')
        metadata = await inspect_media(path)
        videos = [s for s in metadata['streams'] if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')]
        audio = [s for s in metadata['streams'] if s.get('codec_type') == 'audio']
        if not videos:
            raise GpuError('Video stream එකක් හමු වුණේ නැහැ.')
        selected_audio = self.app.state['audio']
        if selected_audio >= len(audio):
            raise GpuError('Settings වලින් තිබෙන Audio Track එකක් තෝරන්න.')
        token = secrets.token_urlsafe(32)
        ticket = self.ticket(token, kind=kind)
        future = asyncio.get_running_loop().create_future()
        output = path.parent / (secrets.token_hex(12) + ('.tar' if kind == 'watch_hd' else '.mp4'))
        partial = output.with_suffix(output.suffix + '.part')
        source_duration = float(metadata.get('format', {}).get('duration', 0) or 0)
        limit = min(shutil.disk_usage(path.parent).free - 512 * 1024**2, 16 * 1024**3)
        if limit < 32 * 1024**2:
            raise GpuError('Encoded video එකට ප්‍රමාණවත් disk ඉඩ නැහැ.')
        job = {'kind': kind, 'token': token, 'future': future, 'source': path, 'output': output, 'partial': partial,
               'expires': time.monotonic() + 3600, 'connected': False, 'ws': None,
               'name': info['name'], 'size': path.stat().st_size, 'duration': source_duration,
               'audio': selected_audio, 'limit': limit, 'stage': 'waiting', 'current': 0,
               'total': path.stat().st_size, 'seconds': 0, 'speed': '—'}
        self.active = job
        reporter = None
        ticket_message = None
        try:
            ticket_message = await self.app.send(
                '⚡ <b>COLAB PREPARE · ONE VIDEO</b>\n\n'
                + ('Watch HD: VP8 720p/30 + Opus. CPU runtime එකකත් වැඩ කරනවා.\n' if kind == 'watch_hd' else 'RTMP H.264: T4 GPU runtime එක තෝරන්න.\n') +
                '1. ලබාදුන් one-cell script එක paste කර Run කරන්න.\n'
                '2. Cell එක අහන තැනට පහළ ticket එක copy කරන්න.\n\n'
                '<b>Ticket එක රහසිගතයි. වලංගු කාලය පැය 1යි.</b>\n'
                'මේ ticket එකට Telegram session / Bot Token / ප්‍රධාන SSH key එක ඇතුළත් නැහැ.\n\n'
                '<code>' + ticket + '</code>')
            self.app.phase = 'waiting_for_colab'
            reporter = asyncio.create_task(self.report(job))
            result = await asyncio.wait_for(future, 7200)
            if kind == 'watch_hd':
                new_info = {k: v for k, v in info.items() if k != '_gpu_kind'}
                previous_cache = new_info.get('watch_hd')
                result['audio_track'] = selected_audio
                result['source_file'] = info['file']
                new_info['watch_hd'] = result
                self.app.state['last'] = new_info
                self.app.state['stream_mode'] = 'watch'
                self.app.state['watch_quality'] = '720p'
                self.app.persist()
                job['cache_committed'] = True
                remove_cache(path.parent, previous_cache)
                return new_info
            new_info = {'name': Path(info['name']).stem + ' [H264].mp4', 'file': output.name,
                        'size': output.stat().st_size, 'original': info.get('original', info['file'])}
            old_converted = info['file'] if info.get('original') else None
            self.app.state['last'] = new_info
            self.app.state['audio'] = 0  # Output contains just the selected audio track.
            self.app.state['stream_mode'] = 'rtmp'
            self.app.persist()
            if old_converted:
                self.app.video_path({'file': old_converted}).unlink(missing_ok=True)
            remove_cache(path.parent, info.get('watch_hd'))
            return new_info
        finally:
            if reporter:
                reporter.cancel()
                await asyncio.gather(reporter, return_exceptions=True)
            self.active = None
            if job['ws']:
                with contextlib.suppress(Exception):
                    await job['ws'].close()
            partial.unlink(missing_ok=True)
            if job.get('prepared_cache') and not job.get('cache_committed'):
                remove_cache(path.parent, job['prepared_cache'])
            if self.app.state.get('last', {}).get('file') != output.name:
                output.unlink(missing_ok=True)
            if ticket_message:
                with contextlib.suppress(Exception):
                    await ticket_message.edit('🔐 Colab ticket අවසන් / අවලංගුයි. අලුත් job එකකට 🎞 Colab Prepare නැවත ඔබන්න.')

    async def report(self, job):
        from bot import bar, clock, esc, size
        while True:
            stage = job['stage']
            if stage == 'waiting':
                text = '⏳ <b>WAITING FOR COLAB</b>\nOne-cell script එක Run කර GPU ticket එක දෙන්න.'
            elif stage == 'encoding':
                fraction = job['seconds'] / job['duration'] if job['duration'] else 0
                text = (f'⚡ <b>VIDEO PREPARATION</b>\n{esc(job["name"])}\n\n'
                        f'<code>{bar(fraction)}</code> {min(1, fraction):.1%}\n'
                        f'⏱ {clock(job["seconds"])} / {clock(job["duration"])}\n'
                        f'🚀 Speed {esc(job["speed"])}\n' +
                        ('VP8 720p/30 + Opus → VPS' if job['kind'] == 'watch_hd' else 'H.264 + AAC → VPS'))
            elif stage == 'validating':
                text = '🔎 <b>Checking encoded video…</b>\nHash, codec සහ duration පරීක්ෂා කරනවා.'
            else:
                fraction = job['current'] / job['total'] if job['total'] else 0
                label = 'VPS → COLAB' if stage == 'downloading' else 'COLAB → VPS'
                text = (f'📦 <b>{label}</b>\n{esc(job["name"])}\n\n'
                        f'<code>{bar(fraction)}</code> {fraction:.1%}\n'
                        f'{size(job["current"])} / {size(job["total"])}')
            with contextlib.suppress(Exception):
                await self.app.panel(text)
            await asyncio.sleep(5)

    async def receive_json(self, ws, timeout=600):
        raw = await asyncio.wait_for(ws.recv(), timeout)
        if not isinstance(raw, str) or len(raw) > 16384:
            raise GpuError('Invalid Colab protocol message.')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise GpuError('Invalid Colab command.')
        return result

    async def handle(self, ws):
        job = None
        try:
            hello = await self.receive_json(ws, 15)
            candidate = self.active
            token = hello.get('token', '')
            if (not candidate or not isinstance(token, str) or candidate['connected'] or
                    time.monotonic() > candidate['expires'] or
                    not hmac.compare_digest(token.encode(), candidate['token'].encode())):
                await ws.close(1008, 'Invalid, used, or expired ticket')
                return
            job = candidate
            job['connected'] = True
            job['ws'] = ws
            await ws.send(json.dumps({'type': 'job', 'name': job['name'], 'size': job['size'],
                                      'duration': job['duration'], 'audio': job['audio'],
                                      'output_limit': job['limit'], 'kind': job['kind']}))
            downloaded = False
            while True:
                command = await self.receive_json(ws)
                action = command.get('type')
                if action == 'download' and not downloaded:
                    job.update(stage='downloading', current=0, total=job['size'])
                    self.app.phase = 'colab_transfer'
                    digest = hashlib.sha256()
                    await ws.send(json.dumps({'type': 'download_begin', 'size': job['size']}))
                    with job['source'].open('rb') as source:
                        while data := source.read(BLOCK):
                            digest.update(data)
                            await ws.send(data)
                            job['current'] += len(data)
                    await ws.send(json.dumps({'type': 'download_end', 'sha256': digest.hexdigest()}))
                    downloaded = True
                    job['stage'] = 'encoding'
                    self.app.phase = 'gpu_encoding'
                elif action == 'progress' and downloaded:
                    seconds = float(command.get('seconds', 0))
                    if not math.isfinite(seconds) or seconds < 0:
                        raise GpuError('Invalid encoding progress.')
                    job.update(stage='encoding', seconds=seconds, speed=str(command.get('speed', '—'))[:24])
                elif action == 'error':
                    # The cell reports no arbitrary exception/command text to Telegram.
                    raise GpuError('Colab encoding එක අසාර්ථකයි. Cell එකේ error එක බලලා T4 GPU තෝරා අලුත් ticket එකක් ගන්න.')
                elif action == 'upload_begin' and downloaded:
                    amount = command.get('size')
                    checksum = command.get('sha256', '')
                    if (not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0 or amount > job['limit'] or
                            not isinstance(checksum, str) or len(checksum) != 64):
                        raise GpuError('Invalid output size or checksum.')
                    if amount + 256 * 1024**2 > shutil.disk_usage(job['source'].parent).free:
                        raise GpuError('Encoded file එකට disk ඉඩ ප්‍රමාණවත් නැහැ.')
                    job.update(stage='uploading', current=0, total=amount)
                    self.app.phase = 'receiving_encoded_video'
                    await ws.send(json.dumps({'type': 'upload_ready'}))
                    digest = hashlib.sha256()
                    with job['partial'].open('wb') as output:
                        while job['current'] < amount:
                            data = await asyncio.wait_for(ws.recv(), 120)
                            if not isinstance(data, bytes) or not data or job['current'] + len(data) > amount:
                                raise GpuError('Invalid upload data.')
                            output.write(data)
                            digest.update(data)
                            job['current'] += len(data)
                    if not hmac.compare_digest(digest.hexdigest(), checksum):
                        raise GpuError('Encoded video hash එක වැරදියි. නැවත උත්සාහ කරන්න.')
                    job['stage'] = 'validating'
                    await ws.send(json.dumps({'type': 'validating'}))
                    if job['kind'] == 'watch_hd':
                        cache = await validate_package(job['partial'], job['source'].parent, job['duration'])
                        job['prepared_cache'] = cache
                        try:
                            await ws.send(json.dumps({'type': 'complete', 'size': amount, 'sha256': checksum}))
                            if job['future'].done():
                                remove_cache(job['source'].parent, cache)
                            else:
                                job['future'].set_result(cache)
                        except BaseException:
                            remove_cache(job['source'].parent, cache)
                            raise
                        return
                    metadata = await inspect_media(job['partial'])
                    videos = [s for s in metadata['streams'] if s.get('codec_type') == 'video']
                    audios = [s for s in metadata['streams'] if s.get('codec_type') == 'audio']
                    duration = float(metadata.get('format', {}).get('duration', 0) or 0)
                    if (len(videos) != 1 or videos[0].get('codec_name') != 'h264' or
                            videos[0].get('pix_fmt') != 'yuv420p' or not audios or audios[0].get('codec_name') != 'aac'):
                        raise GpuError('Output එක H.264 8-bit + AAC විය යුතුයි.')
                    if job['duration'] and abs(duration - job['duration']) > max(3, job['duration'] * 0.01):
                        raise GpuError('Encoded video එකේ duration එක ගැළපෙන්නේ නැහැ.')
                    job['partial'].replace(job['output'])
                    # Send the acknowledgement before resolving the future and closing.
                    await ws.send(json.dumps({'type': 'complete', 'size': amount, 'sha256': checksum}))
                    if not job['future'].done():
                        job['future'].set_result(True)
                    return
                else:
                    raise GpuError('Unexpected Colab command.')
        except Exception as exc:
            if job and not job['future'].done():
                safe = exc if isinstance(exc, (GpuError, CacheError)) else GpuError('Colab connection එක නතර වුණා. අලුත් GPU ticket එකක් ගෙන නැවත Run කරන්න.')
                job['future'].set_exception(safe)
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({'type': 'error', 'message': 'Transfer failed; check the bot and create a new ticket.'}))
