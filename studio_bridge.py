"""Finite, notebook-approved direct-download session over restricted SSH.

One connection accepts up to ten videos. Idle timeout is 15 minutes and the
whole session expires after 3 hours. No remote shell or unbounded work queue.
"""
import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
from pathlib import Path
import secrets
import shutil
import time
import zipfile
import zlib

from telethon import Button, types
from gpu_bridge import GpuBridge, GpuError, BLOCK, inspect_media
from hd_cache import validate_package, remove_cache, CacheError
from video_library import MAX_VIDEOS, add
from progress_eta import remaining,clock
from websockets.exceptions import ConnectionClosed

class StudioCancelled(Exception):
    pass

ROOT = Path(__file__).resolve().parent
RUNTIME_FILES = ('progress_eta.py','unified_media.py', 'encode_profiles.py', 'studio_client.py', 'colab_one_cell.py', 'downloader.py', 'subtitle_tools.py',
                 'assets/NotoSansSinhala-Regular.ttf', 'assets/NotoSansSinhala-Bold.ttf', 'assets/NOTO_LICENSE.txt')


def runtime_bundle():
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name in RUNTIME_FILES:
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, (ROOT / name).read_bytes())
    return output.getvalue()


def connection_script(config):
    template = (ROOT / 'studio_bootstrap.py').read_text(encoding='utf-8')
    embedded = base64.b64encode(zlib.compress(json.dumps(config, separators=(',', ':')).encode(), 9)).decode()
    return template.replace('__STUDIO_CONNECTION__', embedded)


class StudioBridge(GpuBridge):
    def outputs_complete(self,job):
        expected={'mp4','hd'} if job['kind']=='both' and not job.get('unified') else {'mp4'}
        return set(job.get('received',[]))==expected

    def commit_job(self,job):
        if not self.outputs_complete(job):raise GpuError('Required outputs are missing.')
        info={'name':Path(job['name']).stem+(f' [{job.get("resolution",(1280,720))[1]}p].mkv' if job.get('unified') else ' [720p].mp4'),
              'file':job['mp4'].name,'size':job['mp4'].stat().st_size,'duration':job['duration'],
              'width':job.get('resolution',(1280,720))[0],'height':job.get('resolution',(1280,720))[1],
              'unified':job.get('unified',False),'encode_mode':job.get('encode_mode','normal'),'original_size':job['size'],
              'subtitle_burned':bool(job['subtitle']),'audio_track':job['audio'],'audio_tracks':job.get('audio_tracks',[]),
              'default_audio':job['audio'] if job['audio']<len(job.get('audio_tracks',[0])) else 0}
        info.update(fps=job.get('fps','30'),source_caption=job.get('source_caption',''),source_entities=job.get('source_entities',[]),source_thumb=job.get('source_thumb'))
        if job.get('unified'):info['watch_hd']={'unified':True,'width':info['width'],'height':info['height'],'duration':job['duration'],'source_file':info['file']}
        if job['cache']:info['watch_hd']={**job['cache'],'source_file':info['file'],'audio_track':0}
        previous_last=self.app.state.get('last');previous_audio=self.app.state.get('audio')
        entry=add(self.app.state,info)
        try:
            if not getattr(self.app,'busy',False):self.app.state['audio']=entry.get('default_audio',0)
            self.app.persist()
        except BaseException:
            self.app.state['videos'].remove(entry);self.app.state['last']=previous_last;self.app.state['audio']=previous_audio
            raise
        job.update(committed=True,stage='saved')
        if not job['future'].done():job['future'].set_result(entry)
        return entry

    @property
    def ready(self):
        return bool(self.active and self.active.get('ready') and not self.active.get('job'))

    async def close(self):
        await self.cancel()
        await super().close()

    async def cancel(self):
        session = self.active
        if not session:
            return
        session['cancelled'] = True
        self.active = None
        job = session.get('job')
        if job and not job['future'].done():
            if self.outputs_complete(job):
                try:self.commit_job(job)
                except Exception:job['future'].set_exception(GpuError('Unable to save completed preparation. Please retry.'))
            else:job['future'].cancel()
        if session.get('ws'):
            await session['ws'].close()

    async def offer(self, kind='both'):
        if self.active and self.active.get('job'):
            raise GpuError('A Colab video is already processing. Finish or cancel that preparation first.')
        if len(self.app.state['videos']) >= MAX_VIDEOS:
            raise GpuError(f'Library එකේ වීඩියෝ {MAX_VIDEOS}ක් තියෙනවා. මුලින් එකක් delete කරන්න.')
        await self.cancel()
        bundle = runtime_bundle()
        token = secrets.token_urlsafe(32)
        old = self.ticket(token)
        config = json.loads(base64.urlsafe_b64decode(old + '=' * (-len(old) % 4)))
        config.update(v=2, runtime_sha256=hashlib.sha256(bundle).hexdigest())
        self.active = {'token': token, 'bundle': bundle, 'expires': time.monotonic() + 900,
                       'queue': asyncio.Queue(maxsize=1), 'used': False, 'ws': None,
                       'ready': False, 'job': None, 'kind': kind}
        code = connection_script(config)
        await self.app.send('🔌 <b>CONNECT COLAB · VIDEO SESSION</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                            '① Colab → Runtime → Change runtime type → T4 GPU\n'
                            '② පහළ කෙටි script එක code cell එකකට paste කර Run කරන්න.\n'
                            '③ වෙනම ticket paste කිරීමක් නැහැ. ස්වයංක්‍රීයව සම්බන්ධ වෙයි.\n'
                            '④ <b>CONNECTED</b> ලැබුණු පසු වීඩියෝව forward කරන්න.\n'
                            '⑤ ඊළඟ වීඩියෝවටත් session එක සූදානමින් තියෙනවා.\n\n'
                            + ('Watch + RTMP දෙකටම තනි H.264 + AAC/Opus ගොනුවක්. මුල් FPS/resolution රැකේ. ගැළපෙන video + subtitle Skip නම් copy; අවශ්‍ය විට T4 encode.\n' if kind == 'both' else 'RTMP සඳහා H.264 + AAC සකස් කරයි.\n') +
                            '\nScript එක මිනිත්තු 15ක් තුළ එක් වරක් භාවිත කරන්න. බෙදාගන්න එපා. Session එක තුළ වීඩියෝ 10ක් දක්වා; idle මිනිත්තු 15යි, සම්පූර්ණ කාලය පැය 3යි.')
        if len(code.encode('utf-16-le')) // 2 < 3800:
            await self.app.send('📋 <b>මේ script එක copy කර Colab cell එකේ Run කරන්න</b>\n<pre>' + html.escape(code) + '</pre>')
        else:
            await self.app.bot.send_file(self.app.state['owner'], code.encode(),
                                         attributes=[types.DocumentAttributeFilename('connect_colab.py')],
                                         caption='Colab වෙත මේ file එක upload කර %run connect_colab.py ධාවනය කරන්න. වෙනම ticket එකක් අවශ්‍ය නැහැ.')

    async def submit(self, message, name):
        if not self.ready:
            raise GpuError('මුලින් 🔌 Connect Colab හරහා T4 runtime එක සම්බන්ධ කරන්න.')
        session = self.active
        if session.get('quality_profiles',0)<3:
            raise GpuError('අලුත් quality/size limits සඳහා fresh Connect Colab script එකෙන් reconnect කරන්න. දැනට අවසන් කළ video එක Library එකේ රැකේ.')
        future = asyncio.get_running_loop().create_future()
        peer = await self.app.bot.get_input_entity(self.app.state['owner'])
        folder = ROOT / 'data' / 'downloads'
        from encode_profiles import SAFE_FILE_LIMIT,canonical
        limit = min(shutil.disk_usage(folder).free - 768 * 1024**2, SAFE_FILE_LIMIT)
        if limit < 64 * 1024**2:
            raise GpuError('VPS disk ඉඩ ප්‍රමාණවත් නැහැ. Library එකෙන් වීඩියෝවක් delete කරන්න.')
        if session.get('unified'):
            from encode_profiles import PROFILES
            limit=min(limit,int(message.document.size*PROFILES[canonical(self.app.state.get('encode_mode','normal'))][3]))
        job = {'id': secrets.token_hex(6), 'name': name, 'size': message.document.size,
               'message_id': message.id, 'peer': base64.b64encode(bytes(peer)).decode(),
               'document_id': message.document.id, 'future': future,
               'subtitle': None, 'subtitle_future': asyncio.get_running_loop().create_future(),
               'unified': bool(session.get('unified')), 'encode_mode': canonical(self.app.state.get('encode_mode', 'normal')),
               'duration': 0, 'audio': self.app.state['audio'], 'kind': session['kind'],
               'limit': limit, 'folder': folder, 'stage': 'notebook_approval',
               'current': 0, 'total': message.document.size, 'started': time.monotonic(),
               'files': [], 'cache': None, 'committed': False}
        from source_metadata import capture
        job.update(await capture(self.app.bot,message))
        session['job'] = job
        session['ready'] = False
        await session['queue'].put(job)
        return job

    async def await_result(self, job):
        reporter = asyncio.create_task(self.report_studio(job))
        try:
            return await job['future']
        finally:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)
            session = self.active
            if session and session.get('job') is job and session.get('ws'):
                await session['ws'].close()

    async def subtitle_prompt(self, job):
        job['stage'] = 'subtitle_choice'
        await self.edit_progress(job,'💬 <b>OPTIONAL SUBTITLES</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                            + html.escape(job['name']) + '\n\n'
                            'Sinhala / English <b>.srt හෝ .ass</b> file එක දැන් upload කරන්න (උපරිම 5 MB).\n'
                            'නැත්නම් පහළ Skip ඔබන්න. Encoding කරන අතරම burn වෙයි.\n'
                            'UTF-8 / UTF-16 • Noto Sinhala • complex shaping\n\nමිනිත්තු 15ක් ඇතුළත තෝරන්න.',
                            buttons=[[Button.inline('⏭ Skip subtitles', ('subskip:' + job['id']).encode())],
                             [Button.inline('⏹ Cancel preparation', ('studio_cancel:'+job['id']).encode())]])

    async def receive_json(self,ws,timeout=600):
        value=await super().receive_json(ws,timeout)
        if value.get('type')=='disconnect':raise StudioCancelled('Notebook stopped')
        return value

    async def while_connected(self,ws,operation):
        task=asyncio.create_task(operation);closed=asyncio.create_task(ws.wait_closed())
        try:
            done,_=await asyncio.wait([task,closed],return_when=asyncio.FIRST_COMPLETED)
            if task in done:return task.result()
            raise StudioCancelled('Notebook disconnected during verification')
        finally:
            for pending in (task,closed):pending.cancel()
            await asyncio.gather(task,closed,return_exceptions=True)

    async def wait_subtitle(self,ws,job):
        reader=asyncio.create_task(self.receive_json(ws,900))
        try:
            done,_=await asyncio.wait([job['subtitle_future'],reader],timeout=900,return_when=asyncio.FIRST_COMPLETED)
            if reader in done:
                await reader
                raise GpuError('Unexpected message while selecting subtitles.')
            if job['subtitle_future'] in done:return job['subtitle_future'].result()
            raise TimeoutError('Subtitle selection timed out')
        finally:
            reader.cancel();await asyncio.gather(reader,return_exceptions=True)

    async def edit_progress(self,job,text,*,buttons=None):
        message=job.get('message')
        if not message:
            try:
                message=await asyncio.wait_for(self.app.send(text,buttons or []),5)
                job['message']=message
            except Exception:pass
        elif message:
            with contextlib.suppress(Exception):await asyncio.wait_for(message.edit(text,buttons=buttons or [],parse_mode='html'),5)

    async def choose_subtitle(self, message=None, identifier=None):
        job = (self.active or {}).get('job')
        if not job or job['stage'] != 'subtitle_choice' or job['subtitle_future'].done():
            raise GpuError('දැනට subtitle එකක් බලා සිටින job එකක් නැහැ.')
        if identifier is not None and identifier != job['id']:
            raise GpuError('මේ button එක පැරණි job එකකට අදාළයි.')
        if message:
            document = message.document
            name = getattr(message.file, 'name', '') or ''
            extension = Path(name).suffix.lower()
            if extension not in ('.srt', '.ass') or not 0 < document.size <= 5 * 1024**2:
                raise GpuError('5 MB ට අඩු .srt / .ass file එකක් upload කරන්න හෝ Skip ඔබන්න.')
            # Only this small subtitle touches the VPS. Video bytes never do.
            content = await self.app.bot.download_media(message, file=bytes)
            if len(content) != document.size:
                raise GpuError('Subtitle download එක සම්පූර්ණ නැහැ. නැවත එවන්න.')
            job['subtitle'] = {'extension': extension, 'content': base64.b64encode(content).decode()}
        job['subtitle_future'].set_result(job['subtitle'])
        await self.app.send('✅ ' + ('Subtitle එක encoding අතරතුර burn කරනවා.' if message else 'Subtitles නැතිව processing කරනවා.'))

    async def report_studio(self, job):
        labels = {'notebook_approval': '🔌 Colab job සූදානම් කරනවා',
                  'downloading': '📥 TELEGRAM → COLAB', 'subtitle_choice': '💬 Subtitle upload / Skip බලා සිටී',
                  'encoding': '🎞 COLAB · PREPARING VIDEO', 'uploading': '📤 COLAB → VPS',
                  'validating': '🔎 VERIFYING OUTPUT', 'saved': '✅ LIBRARY READY'}
        while True:
            stage = job['stage']
            current, total = job.get('current', 0), job.get('total', 0)
            fraction = min(1, current / total) if total else 0
            filled = int(fraction * 16)
            detail = job.get('detail', '')
            elapsed = max(.01, time.monotonic() - job.get('phase_started', job['started']))
            rate = current / elapsed if stage in ('downloading', 'uploading') else 0
            def size(n):
                return f'{n / 1024**2:.1f} MB' if n >= 1024**2 else f'{n / 1024:.1f} KB'
            eta=job.get('eta_seconds') if stage=='encoding' else remaining(current,total,elapsed)
            if eta is None and stage=='encoding':eta=remaining(current,total,elapsed)
            if stage=='encoding' and eta is not None:eta=max(0,eta-(time.monotonic()-job.get('eta_updated',time.monotonic())))
            if stage not in ('downloading','encoding','uploading'):eta=None
            extra=(f'\n⚡ {size(rate)}/s' if rate else '')+'\n⏳ Stage ETA: '+clock(eta)
            if stage=='subtitle_choice':extra='\n⏳ Waiting for subtitles / Skip (up to 15 minutes)'
            buttons=[[Button.inline('⏹ Cancel preparation',('studio_cancel:'+job['id']).encode())]]
            if stage=='subtitle_choice':buttons.insert(0,[Button.inline('⏭ Skip subtitles',('subskip:'+job['id']).encode())])
            await self.edit_progress(job,'<b>' + labels.get(stage, stage) + '</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                                 + html.escape(job['name']) + '\n🎚 Re Encode: ' + __import__('encode_profiles').label(job.get('encode_mode')) + '\n\n<code>' + '▰' * filled + '▱' * (16-filled) +
                                 f'</code> {fraction:.1%}\n' + html.escape(detail) + extra +
                                 f'\n📚 Library {len(self.app.state["videos"])}/{MAX_VIDEOS} · Original video stays off VPS',
                                 buttons=buttons)
            await asyncio.sleep(5)

    async def receive_artifact(self, ws, job, command):
        kind = command.get('artifact')
        if kind not in ('mp4', 'hd') or (kind == 'hd' and job['kind'] != 'both'):
            raise GpuError('Invalid artifact type.')
        if kind in job.get('received', []):
            raise GpuError('Duplicate output upload.')
        amount, checksum = command.get('size'), command.get('sha256', '')
        remaining = job['limit'] - sum(p.stat().st_size for p in job['files'] if p.exists())
        if (type(amount) is not int or not 0 < amount <= remaining or not isinstance(checksum, str)
                or len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum)):
            raise GpuError('Invalid artifact size/checksum.')
        # HD extraction temporarily needs space for both archive and sidecars.
        if amount * (2 if kind == 'hd' else 1) + 256 * 1024**2 > shutil.disk_usage(job['folder']).free:
            raise GpuError('VPS disk ඉඩ ප්‍රමාණවත් නැහැ.')
        path = job['folder'] / (secrets.token_hex(12) + ('.tar' if kind == 'hd' else '.mkv' if job.get('unified') else '.mp4'))
        partial = path.with_suffix(path.suffix + '.part')
        job['files'].extend([partial, path])
        job.update(stage='uploading', current=0, total=amount, phase_started=time.monotonic(), detail='SINGLE MKV' if job.get('unified') else kind.upper())
        await ws.send(json.dumps({'type': 'upload_ready'}))
        digest = hashlib.sha256()
        with partial.open('wb') as output:
            while job['current'] < amount:
                data = await asyncio.wait_for(ws.recv(), 120)
                if isinstance(data,str):
                    with contextlib.suppress(ValueError):
                        if json.loads(data).get('type')=='disconnect':raise StudioCancelled('Notebook stopped during upload')
                if not isinstance(data, bytes) or not data or job['current'] + len(data) > amount:
                    raise GpuError('Invalid upload chunk.')
                output.write(data)
                digest.update(data)
                job['current'] += len(data)
        if not hmac.compare_digest(digest.hexdigest(), checksum):
            raise GpuError('Output checksum mismatch.')
        job['stage'] = 'validating'
        await ws.send(json.dumps({'type': 'validating'}))
        if kind == 'hd':
            job['cache'] = await self.while_connected(ws,validate_package(partial, job['folder'], job['duration']))
            if len(job['cache'].get('audio_tracks', [0])) != len(job.get('audio_tracks', [0])):
                remove_cache(job['folder'], job['cache'])
                raise GpuError('MP4 and Watch audio track counts differ.')
            partial.unlink(missing_ok=True)
        else:
            metadata = await self.while_connected(ws,inspect_media(partial))
            video = [s for s in metadata['streams'] if s.get('codec_type') == 'video']
            audio = [s for s in metadata['streams'] if s.get('codec_type') == 'audio']
            duration = float(metadata.get('format', {}).get('duration', 0) or 0)
            if job.get('unified'):
                from unified_media import validate
                audio, opus = validate(metadata, job['duration'],job.get('geometry'))
                job['resolution']=(video[0]['width'],video[0]['height'])
            else:
                if (len(video) != 1 or video[0].get('codec_name') != 'h264' or video[0].get('pix_fmt') != 'yuv420p'
                        or not audio or len(audio) > 32 or any(a.get('codec_name') != 'aac' for a in audio) or not math.isfinite(duration)
                        or abs(duration - job['duration']) > max(3, job['duration'] * .01)):
                    raise GpuError('Invalid H.264/AAC output or duration.')
            partial.replace(path)
            job['mp4'] = path
            job['audio_tracks'] = [{'index': i, 'language': str(a.get('tags', {}).get('language', 'und'))[:16], 'title': str(a.get('tags', {}).get('handler_name') or a.get('tags', {}).get('title') or f'Audio {i+1}')[:128]} for i, a in enumerate(audio)]
        job.setdefault('received', []).append(kind)
        await ws.send(json.dumps({'type': 'artifact_saved', 'sha256': checksum}))

    async def handle(self, ws):
        session = job = None
        authorized = False
        try:
            auth = await self.receive_json(ws)
            session = self.active
            token = auth.get('token', '')
            if (not session or session['used'] or session['expires'] < time.monotonic()
                    or not isinstance(token, str) or not hmac.compare_digest(token, session['token'])):
                await ws.close(code=1008, reason='Expired or used ticket')
                return
            session.update(used=True, ws=ws)
            authorized = True
            await ws.send(json.dumps({'type': 'runtime', 'bundle': base64.b64encode(session.pop('bundle')).decode()}))
            async with asyncio.timeout(3 * 3600):
                ready = await asyncio.wait_for(self.receive_json(ws), 600)
                if ready.get('type') == 'setup_error':
                    if ready.get('stage') == 'packages':
                        raise GpuError('Colab packages / fonts setup එක අසාර්ථකයි. මෙය T4 connection error එකක් නොවේ. Notebook එකේ error විස්තර බලන්න.')
                    raise GpuError('Colab GPU / NVENC self-test එක අසාර්ථකයි. Notebook error එක බලන්න; T4 runtime එක තෝරා ඇතිද පරීක්ෂා කරන්න.')
                if ready.get('type') != 'ready':
                    raise GpuError('Colab setup අවසන් වීමට පෙර connection එක වැසුණා. Notebook එකේ setup error එක බලලා අලුත් Connect Colab script එකක් Run කරන්න.')
                if 'T4' not in str(ready.get('gpu', '')):
                    raise GpuError('Colab එක T4 GPU runtime එකක් ලෙස සම්බන්ධ වුණේ නැහැ.')
                session['unified'] = ready.get('unified') == 1
                session['encode_profiles'] = ready.get('encode_profiles') == 1
                session['quality_profiles'] = int(ready.get('quality_profiles',0))
                session['ready'] = True
                await ws.send(json.dumps({'type': 'ready', 'kind': session['kind']}))
                session['message']=await self.app.send('🟢 <b>COLAB CONNECTED · T4</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                                    'දැන් වීඩියෝවක් මේ bot ට forward කරන්න.\n'
                                    'Telegram → Colab direct download. VPS එකට original එක download වෙන්නේ නැහැ.\n'
                                    'Ready for up to 10 videos · 15 minutes idle timeout · 3 hours total.')
                for iteration in range(10):
                    # Detect notebook disconnect while waiting, without accepting control commands.
                    queued = asyncio.create_task(session['queue'].get())
                    disconnected = asyncio.create_task(ws.wait_closed())
                    try:
                        done, _ = await asyncio.wait([queued, disconnected], timeout=900, return_when=asyncio.FIRST_COMPLETED)
                        if queued not in done or disconnected in done:
                            raise StudioCancelled('Colab session disconnected or idle timeout')
                        job = queued.result()
                    finally:
                        for task in (queued, disconnected):
                            task.cancel()
                        await asyncio.gather(queued, disconnected, return_exceptions=True)
                    await ws.send(json.dumps({'type': 'job', 'name': job['name'], 'size': job['size'],
                                              'message_id': job['message_id'], 'peer': job['peer'],
                                              'document_id': job['document_id'], 'audio': job['audio'],
                                              'unified': job.get('unified', False), 'kind': job['kind'], 'encode_mode': job.get('encode_mode', 'normal'), 'output_limit': job['limit']}))
                    # No bot credentials leave the VPS until the notebook explicitly approves this job.
                    approval = await asyncio.wait_for(self.receive_json(ws), 900)
                    if approval.get('type') != 'approve':
                        raise GpuError('Notebook එකෙන් video processing අනුමත කර නැහැ.')
                    await ws.send(json.dumps({'type': 'telegram_auth', 'api_id': int(os.environ['API_ID']),
                                              'api_hash': os.environ['API_HASH'], 'bot_token': os.environ['BOT_TOKEN']}))
                    job.update(stage='downloading', phase_started=time.monotonic())
                    while True:
                        command = await self.receive_json(ws)
                        action = command.get('type')
                        if action == 'progress':
                            stage = command.get('stage')
                            if stage not in ('downloading', 'encoding'):
                                raise GpuError('Invalid progress stage.')
                            current, total = float(command.get('current', 0)), float(command.get('total', 0))
                            if not all(math.isfinite(n) and 0 <= n <= 10**15 for n in (current, total)):
                                raise GpuError('Invalid progress values.')
                            if job['stage'] != stage:
                                job['phase_started'] = time.monotonic()
                            job.update(stage=stage, current=current, total=total, detail=str(command.get('detail', ''))[:140])
                            eta=command.get('eta_seconds')
                            if eta is not None and (not isinstance(eta,(float,int)) or not math.isfinite(eta) or eta<0):raise GpuError('Invalid ETA')
                            job.update(eta_seconds=eta,eta_updated=time.monotonic())
                        elif action == 'downloaded':
                            duration = float(command.get('duration', 0))
                            if not math.isfinite(duration) or not 0 < duration < 86400:
                                raise GpuError('Invalid source duration.')
                            if job.get('unified') and 'width' in command:
                                w,h=command.get('width'),command.get('height')
                                if type(w) is not int or type(h) is not int or min(w,h)<16 or max(w,h)>4096 or w%2 or h%2:raise GpuError('Invalid source dimensions.')
                                job['geometry']=(w,h)
                            job['duration'] = duration
                            from fractions import Fraction
                            fps=str(command.get('fps','30'))
                            if not 0<float(Fraction(fps))<=240:raise GpuError('Invalid source FPS')
                            job['fps']=fps
                            await self.subtitle_prompt(job)
                            subtitle = await self.wait_subtitle(ws,job)
                            await ws.send(json.dumps({'type': 'subtitle', 'subtitle': subtitle}))
                            job.update(stage='encoding', phase_started=time.monotonic(), current=0, total=duration,eta_seconds=None)
                        elif action == 'upload_begin':
                            if not job['duration'] or job['stage'] == 'subtitle_choice':
                                raise GpuError('Video not prepared for upload.')
                            await self.receive_artifact(ws, job, command)
                        elif action == 'finish':
                            entry=self.commit_job(job)
                            can_continue = iteration < 9 and len(self.app.state['videos']) < MAX_VIDEOS
                            session.update(job=None, ready=can_continue)
                            # A dropped final acknowledgement must not undo a persisted movie.
                            with contextlib.suppress(Exception):
                                await ws.send(json.dumps({'type': 'complete', 'id': entry['id'], 'continue': can_continue}))
                            if not job['future'].done():
                                job['future'].set_result(entry)
                            break
                        elif action == 'error':
                            raise GpuError('Colab processing එක නතර වුණා. Notebook එකේ error එක බලන්න; නැවත Connect කර forward කරන්න.')
                        else:
                            raise GpuError('Unexpected notebook command.')
                    job['subtitle'] = None
                    if not can_continue:
                        return
                    job = None

        except (StudioCancelled,ConnectionClosed) as exc:
            if authorized:
                job=job or session.get('job')
                if job and not job['committed'] and self.outputs_complete(job):
                    try:self.commit_job(job)
                    except Exception:
                        if not job['future'].done():job['future'].set_exception(GpuError('Unable to save completed preparation. Please retry.'))
                if job and not job['committed']:
                    if not job['future'].done():job['future'].set_exception(StudioCancelled('Colab stopped. Incomplete preparation cancelled and temporary VPS files removed.'))
                elif not session.get('cancelled'):
                    text='🔌 <b>COLAB DISCONNECTED</b>\nCompleted videos are safe in Library. Live streaming continues unchanged.'
                    with contextlib.suppress(Exception):
                        if session.get('message'):await session['message'].edit(text,buttons=[],parse_mode='html')
                        else:await self.app.send(text)
        except Exception as exc:
            if authorized and job is None:
                job = session.get('job')
            # Log diagnostic locations/types only: never auth frames or credentials.
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)
            logging.getLogger('streambot').warning('Colab failure stage=%s type=%s locations=%s',
                job.get('stage') if job else 'connection', type(exc).__name__,
                ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in frames))
            if isinstance(exc, (GpuError, CacheError)):
                safe = GpuError(str(exc))
            elif isinstance(exc, TimeoutError):
                safe = GpuError('VPS verification / transfer timeout. Incomplete files removed; reconnect and retry.')
            else:
                safe = GpuError('Colab processing failed (' + type(exc).__name__ + '). Incomplete files removed; reconnect and retry.')
            if job and not job['future'].done():
                job['future'].set_exception(safe)
            elif authorized and not session.get('cancelled'):
                with contextlib.suppress(Exception):
                    await self.app.send('⚠️ ' + str(safe))
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({'type': 'error', 'message': str(safe)}))
        finally:
            if job:
                if not job['committed']:
                    for path in job['files']:
                        path.unlink(missing_ok=True)
                    remove_cache(job['folder'], job.get('cache'))
                    if not job['subtitle_future'].done():job['subtitle_future'].cancel()
                job['subtitle'] = None
            if authorized and self.active is session:
                self.active = None
            with contextlib.suppress(Exception):
                await ws.close()
