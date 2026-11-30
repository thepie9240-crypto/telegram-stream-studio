"""Interactive Colab program, fetched by the small verified bootstrap."""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import threading
from progress_eta import remaining,clock

from colab_one_cell import check_gpu, run_encoder, sha256_file
from downloader import download_video
from subtitle_tools import prepare_subtitle

class NotebookDisconnected(RuntimeError):
    pass


def send(ws, **values):
    ws.send(json.dumps(values))


def receive(ws, expected):
    raw=ws.recv()
    if not raw:raise NotebookDisconnected('Colab connection closed; unfinished preparation cancelled.')
    value = json.loads(raw)
    if value.get('type') != expected:
        raise RuntimeError(value.get('message', 'Unexpected VPS response: ' + str(value.get('type'))))
    return value


def setup_step(label, command, timeout):
    """Bound installs and show activity even when the package manager is quiet."""
    print(f'⚙️ {label}…', flush=True)
    started = time.monotonic()
    with tempfile.TemporaryFile(mode='w+b') as output:
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                                   env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive'})
        try:
            while process.poll() is None:
                elapsed = time.monotonic() - started
                if elapsed >= timeout:
                    raise RuntimeError(f'{label} timed out after {timeout}s. Check the Colab network/package server and run a fresh connection script.')
                print(f'   ⏳ {label} · {int(elapsed)}s / {timeout}s', flush=True)
                time.sleep(min(5, max(.1, timeout - elapsed)))
            if process.returncode:
                output.seek(0, os.SEEK_END)
                length = output.tell()
                output.seek(max(0, length - 1800))
                detail = output.read().decode(errors='replace')
                raise RuntimeError(f'{label} failed (code {process.returncode}).\n{detail}')
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    print(f'✅ {label} · {int(time.monotonic()-started)}s', flush=True)


def setup():
    from importlib.metadata import version, PackageNotFoundError
    print('⚙️ Checking installed packages, Sinhala fonts and FFmpeg…', flush=True)
    missing = []
    for name, requirement in [('telethon', 'telethon==1.45.0'), ('cryptg', 'cryptg>=0.5,<0.6'),
                              ('tqdm', 'tqdm'), ('fonttools', 'fonttools')]:
        try:
            installed = version(name)
            compatible = (installed == '1.45.0' if name == 'telethon' else
                          installed.startswith('0.5.') if name == 'cryptg' else True)
        except PackageNotFoundError:
            compatible = False
        if not compatible:
            missing.append(requirement)
    if missing:
        setup_step('Python packages: ' + ', '.join(missing),
                   [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                    '--no-input', '--retries', '1', '--timeout', '25', *missing], 180)
    else:
        print('✅ Python packages already installed', flush=True)
    if not shutil.which('ffmpeg'):
        options = ['-o', 'Acquire::Retries=1', '-o', 'Acquire::http::Timeout=20',
                   '-o', 'Acquire::https::Timeout=20', '-o', 'DPkg::Lock::Timeout=30']
        setup_step('Missing FFmpeg (cached package lists)', ['apt-get', *options, 'install', '-y', '-qq', 'ffmpeg'], 120)
    else:
        print('✅ FFmpeg already installed · Ubuntu package update skipped', flush=True)
    install_bundled_fonts()
    print('✅ Packages ready · Checking T4 / NVENC next…', flush=True)


def install_bundled_fonts():
    """Verified runtime assets, independent of apt, fc-cache and fc-match."""
    import pkgutil
    from fontTools.ttLib import TTFont
    folder = Path.home() / '.cache' / 'stream-studio' / 'fonts'
    folder.mkdir(parents=True, exist_ok=True)
    for style in ('Regular', 'Bold'):
        name = f'NotoSansSinhala-{style}.ttf'
        data = pkgutil.get_data(__name__, 'assets/' + name)
        if not data:
            raise RuntimeError('Bundled Sinhala font is missing. Get a fresh Connect Colab script.')
        path = folder / name
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
        with TTFont(path) as font:
            if 0x0D9A not in (font.getBestCmap() or {}):
                raise RuntimeError('Bundled Sinhala font verification failed.')
    os.environ['STUDIO_FONT_DIR'] = str(folder)
    print('✅ Sinhala Regular + Bold fonts loaded from verified worker bundle · No apt download', flush=True)


async def telegram_download(ws, job, auth, path, stop=None):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.extensions import BinaryReader
    from tqdm.auto import tqdm
    # A NEW bot authorization key: never copy a VPS auth key to another IP.
    # This session receives no updates and never handles messages or group calls.
    client = TelegramClient(StringSession(), int(auth['api_id']), auth['api_hash'],
                            receive_updates=False, flood_sleep_threshold=30,
                            device_model='Stream Studio interactive notebook')
    progress = tqdm(total=job['size'], unit='B', unit_scale=True, desc='① Telegram → Colab DIRECT')
    started = time.monotonic()
    connection_failed = asyncio.Event()
    try:
        await client.start(bot_token=auth['bot_token'])
        auth.clear()
        with BinaryReader(base64.b64decode(job['peer'])) as reader:
            peer = reader.tgread_object()
        message = await client.get_messages(peer, ids=int(job['message_id']))
        if (not message or not message.document or message.document.id != job['document_id']
                or message.document.size != job['size']):
            raise RuntimeError('Forwarded video was removed or changed. Forward it again after reconnecting.')
        async def report(current, total):
            progress.update(max(0, current - progress.n))
            elapsed = max(.01, time.monotonic() - started)
            eta=remaining(current,total,elapsed)
            progress.set_postfix(ETA=clock(eta),refresh=False)
            try:
                send(ws, type='progress', stage='downloading', current=current, total=total,
                     eta_seconds=eta,detail=f'{current/1024**2:.1f}/{total/1024**2:.1f} MB · {current/elapsed/1024**2:.2f} MB/s')
            except Exception:
                connection_failed.set()
                raise
        download = asyncio.create_task(download_video(client, message, path, report, workers=4, progress_interval=3))
        async def cancelled():
            while not connection_failed.is_set() and not (stop and stop.is_set()):await asyncio.sleep(.2)
        failure = asyncio.create_task(cancelled())
        try:
            completed, _ = await asyncio.wait([download, failure], return_when=asyncio.FIRST_COMPLETED)
            if failure in completed:
                raise NotebookDisconnected('Bot connection was closed; video preparation cancelled.')
            await download
        finally:
            download.cancel()
            failure.cancel()
            await asyncio.gather(download, failure, return_exceptions=True)
    finally:
        auth.clear()
        progress.close()
        # Revoke only this independent bot authorization, not the VPS session.
        try:
            if client.is_connected():
                await asyncio.wait_for(client.log_out(), 3 if stop and stop.is_set() else 15)
        except Exception:
            pass
        finally:
            await client.disconnect()


class EncodeProgress:
    def __init__(self, ws):
        self.ws = ws
        self.duration = 0

    def send(self, raw):
        data = json.loads(raw)
        send(self.ws, type='progress', stage='encoding', current=data.get('seconds', 0),
             total=self.duration, eta_seconds=data.get('eta_seconds'),detail=getattr(self,'resolution','720p') + ' / '+str(getattr(self,'fps','30'))+' fps · '+getattr(self,'mode','encode')+' speed '+str(data.get('speed','—'))+' · '+getattr(self,'quality_detail',''))


def cuda_decode_available(source):
    """Test this actual source, not just whether an NVIDIA device exists."""
    try:
        result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-hwaccel', 'cuda',
                                 '-i', str(source), '-map', '0:v:0', '-frames:v', '8',
                                 '-an', '-sn', '-f', 'null', '-'], capture_output=True, timeout=30)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def encode_command(source, output, video, audio, track, subtitle_filter=None, both=True, *, encoder='h264_nvenc', gpu_decode=False, audio_tracks=None, size_plan=None):
    """One decode/shaping graph, two output codecs. No separate subtitle pass."""
    filters = ('fps=30,scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,'
               'pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p')
    if subtitle_filter:
        filters += ',' + subtitle_filter
    graph = '[0:v:0]' + filters + ('[base];[base]split=2[h][v]' if both else '[h]')
    command = ['ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error', '-threads', '2']
    if gpu_decode:
        command += ['-hwaccel', 'cuda']
    command += ['-i', str(source), '-filter_complex_threads', '2', '-filter_complex', graph,
               '-progress', 'pipe:1', '-stats_period', '1',
               '-map', '[h]', '-map', '0:a' if audio_tracks else f'0:a:{int(track)}', '-sn', '-dn', '-c:v', encoder]
    if encoder == 'h264_nvenc':
        command += (['-preset', 'p4', '-tune', 'hq', '-rc', 'vbr', '-multipass', 'qres', '-b:v', str(size_plan['h264']), '-maxrate', str(size_plan['h264']*2), '-bufsize', str(size_plan['h264']*4)] if size_plan else ['-preset', 'p4', '-tune', 'hq', '-rc', 'vbr', '-cq', '22', '-b:v', '0', '-maxrate', '4M', '-bufsize', '8M'])
    else:  # Used by automated fixtures on a CPU; production always uses NVENC.
        command += ['-preset', 'ultrafast'] + (['-b:v', str(size_plan['h264'])] if size_plan else ['-crf', '22'])
    command += ['-g', '60', '-bf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', str(size_plan['audio']) if size_plan else '128k',
                '-ac', '2', '-ar', '48000']
    if audio_tracks:
        for index, item in enumerate(audio_tracks):
            tags = item.get('tags', {})
            command += [f'-metadata:s:a:{index}', 'language=' + str(tags.get('language', 'und'))[:16], f'-metadata:s:a:{index}', 'handler_name=' + str(tags.get('title') or tags.get('handler_name') or f'Audio {index+1}')[:128]]
    command += ['-movflags', '+faststart', str(output)]
    if both:
        command += ['-map', '[v]', '-an', '-c:v', 'libvpx', '-deadline', 'realtime', '-cpu-used', '8',
                    '-b:v', str(size_plan['vp8']) if size_plan else '3000k', '-crf', '10' if size_plan else '16', '-slices', '4', '-g', '30', '-lag-in-frames', '0', '-auto-alt-ref', '0',
                    '-threads', str(min(4, os.cpu_count() or 2)), '-pix_fmt', 'yuv420p', '-f', 'ivf', str(video),
                     ]
        if size_plan:
            # Pure bitrate targeting; do not retain the Normal CQ quality floor.
            crf = command.index('-crf') if '-crf' in command else None
            if crf is not None:
                del command[crf:crf+2]
        for index in range(len(audio_tracks) if audio_tracks else 1):
            source_track = index if audio_tracks else int(track)
            destination = audio if index == 0 else audio.parent / f'audio-{index}.ogg'
            command += ['-map', f'0:a:{source_track}', '-vn', '-c:a', 'libopus', '-b:a', str(size_plan['audio']) if size_plan else '128k', '-frame_duration', '20', '-page_duration', '20000', '-ac', '2', '-ar', '48000', '-f', 'ogg', str(destination)]
    return command


def package_hd(folder, audio_tracks=None):
    output = folder / 'watch-hd.tar'
    manifest = {'v': 1, 'video_codec': 'vp8', 'audio_codec': 'opus', 'width': 1280, 'height': 720,
                'fps': 30, 'video_sha256': sha256_file(folder / 'video.ivf'),
                'audio_sha256': sha256_file(folder / 'audio.ogg')}
    names = ['manifest.json', 'video.ivf', 'audio.ogg']
    if audio_tracks and len(audio_tracks) > 1:
        manifest['v'] = 2
        manifest['audio_tracks'] = []
        for index, item in enumerate(audio_tracks):
            name = 'audio.ogg' if index == 0 else f'audio-{index}.ogg'
            tags = item.get('tags', {})
            manifest['audio_tracks'].append({'file': name, 'sha256': sha256_file(folder / name), 'language': str(tags.get('language', 'und'))[:16], 'title': str(tags.get('title', f'Audio {index+1}'))[:128]})
            if index: names.append(name)
    (folder / 'manifest.json').write_text(json.dumps(manifest))
    with tarfile.open(output, 'w') as archive:
        for name in names:
            archive.add(folder / name, arcname=name, recursive=False)
    return output


def upload(ws, job, path, artifact):
    from tqdm.auto import tqdm
    amount = path.stat().st_size
    checksum = sha256_file(path)
    if amount > job['output_limit']:
        raise RuntimeError('Output is larger than available VPS capacity.')
    send(ws, type='upload_begin', artifact=artifact, size=amount, sha256=checksum)
    receive(ws, 'upload_ready')
    with path.open('rb') as source, tqdm(total=amount, unit='B', unit_scale=True,
                                       desc=f'④ Colab → VPS · {artifact.upper()}') as progress:
        began=time.monotonic()
        while data := source.read(512 * 1024):
            ws.send_binary(data)
            progress.update(len(data))
            progress.set_postfix(ETA=clock(remaining(progress.n,amount,time.monotonic()-began)),refresh=False)
    receive(ws, 'validating')
    reply = receive(ws, 'artifact_saved')
    if reply['sha256'] != checksum:
        raise RuntimeError('Output acknowledgement checksum mismatch.')


def encode_bounded(progress,job,source,output,audios,burn_filter,plan,*,gpu_decode=False,geometry=None,fps='30',copy_video=False,copy_audio=False):
    import unified_media
    from encode_profiles import corrected
    from colab_one_cell import EncodeSizeExceeded
    for attempt in range(3):
        progress.mode=('copy/remux' if copy_video else 'encode')+(f' · size correction {attempt}' if attempt else '')
        command=unified_media.command(source,output,audios,burn_filter,plan,gpu_decode=gpu_decode,geometry=geometry,fps=fps,copy_video=copy_video,copy_audio=copy_audio)
        try:
            run_encoder(progress,{**job,'output_limit':plan['max_bytes']},command,output,'③ Encode + optional subtitle burn'+(f' · size correction {attempt}' if attempt else ''))
            amount=output.stat().st_size
        except EncodeSizeExceeded as exc:
            amount=max(exc.amount,int(exc.amount*job['duration']/max(.01,exc.position)))
        if amount<=plan['max_bytes']:return plan,amount
        if attempt==2:raise RuntimeError('Output still exceeds this quality profile / Telegram limit after size corrections. Nothing was uploaded. Choose a different quality profile or source.')
        plan=corrected(plan,amount,job['duration']);copy_video=False;copy_audio=False
        print('↻ Output exceeded the size cap; correcting video bitrate. Audio floors, all tracks and subtitles retained.',flush=True)

def process(ws, job, folder):
    if job['size'] + 1024**3 > shutil.disk_usage(folder).free:
        raise RuntimeError('Not enough Colab temporary disk space.')
    source = folder / 'source.mkv'
    auth = receive(ws, 'telegram_auth')
    # Colab already runs an event loop: a short-lived thread owns this download loop.
    import concurrent.futures
    stop=threading.Event();executor=concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future=executor.submit(lambda: asyncio.run(telegram_download(ws, job, auth, source,stop)))
    try:future.result()
    finally:
        stop.set();executor.shutdown(wait=True,cancel_futures=True)
    metadata = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(source)],
                              capture_output=True, text=True, check=True)
    info = json.loads(metadata.stdout)
    duration = float(info['format']['duration'])
    audios = [s for s in info['streams'] if s.get('codec_type') == 'audio']
    import unified_media
    paired=job.get('unified') and unified_media.paired_audio(info)
    # If a prepared pair needs a new encode, use its Opus source rather than
    # propagating a previously starved AAC track into BOTH new outputs.
    if paired:audios=audios[len(audios)//2:]
    if not audios or len(audios) > 32:
        raise RuntimeError('Preparation supports 1–32 audio tracks; no tracks were discarded.')
    print(f'Audio: preserving all {len(audios)} tracks.')
    if job['audio'] >= len(audios):
        job['audio'] = 0
    import unified_media
    geometry=unified_media.source_geometry(info) if job.get('unified') else (1280,720)
    fps=unified_media.source_fps(info) if job.get('unified') else '30'
    job['duration'] = duration
    print(f'📐 Keeping original resolution: {geometry[0]}×{geometry[1]}' if job.get('unified') else 'Legacy 720p preparation')
    send(ws, type='downloaded', duration=duration, width=geometry[0], height=geometry[1],fps=fps)
    print('② Download complete. In the BOT: upload .srt/.ass subtitles or click Skip. Waiting up to 15 minutes…')
    subtitle = receive(ws, 'subtitle')['subtitle']
    burn_filter = None
    if subtitle:
        subfile = folder / ('input' + subtitle['extension'])
        subfile.write_bytes(base64.b64decode(subtitle['content'], validate=True))
        burn_filter = prepare_subtitle(subfile, folder, *geometry)
        print('💬 Subtitles are rendered once, inside the shared encoding graph.')
    output, video, audio = folder / ('encoded.mkv' if job.get('unified') else 'encoded.mp4'), folder / 'video.ivf', folder / 'audio.ogg'
    both = job['kind'] == 'both'
    print('③ T4 → H.264 + AAC / Opus · ONE video encode' if job.get('unified') else '③ T4 → H.264' + (' + Colab CPU → VP8/Opus · 720p/30' if both else ' · 720p/30'))
    progress = EncodeProgress(ws)
    progress.duration = duration
    progress.resolution = f'{geometry[0]}×{geometry[1]}'
    progress.fps=fps
    copy_video=bool(job.get('unified') and not subtitle and unified_media.video_copy_compatible(info))
    progress.mode='copy/remux' if copy_video else 'encode'
    print('✅ Compatible video: compressed frames copied without re-encoding.' if copy_video else 'GPU encode · original FPS retained: '+fps)
    gpu_decode = False if copy_video else cuda_decode_available(source)
    print('Decode: ' + ('T4 NVDEC' if gpu_decode else 'CPU fallback (source GPU decode unavailable)'))
    print('Watch: shared GPU H.264 video · no CPU VP8 encoder.' if job.get('unified') else 'Watch encoder: fast VP8 profile; 720p/30 retained. Speed depends on CPU and source complexity.')
    from encode_profiles import quality_budget,SAFE_FILE_LIMIT
    import unified_media
    if not job.get('unified'):raise RuntimeError('Reconnect using the current Colab script for the three quality profiles.')
    plan=quality_budget(job['size'],duration,len(audios),job.get('encode_mode','normal'),job['output_limit'])
    if source.stat().st_size>plan['max_bytes']:copy_video=False
    copy_audio=unified_media.audio_copy_compatible(info,job.get('encode_mode','normal'))
    progress.quality_detail=f"AAC {plan['aac']//1000}k / Opus {plan['opus']//1000}k · target {plan['target_bytes']/1024**2:.0f} MB · cap {plan['max_bytes']/1024**2:.0f} MB"
    print('✅ Existing audio pairs meet the quality floor: lossless copy.' if copy_audio else 'Audio quality budget applied · AAC/Opus stereo pairs.')
    print('🎚 Re Encode Mode: '+plan['label'])
    if plan:
        print(f"Target {plan['target_bytes']/1024**2:.1f} MB · maximum {plan['max_bytes']/1024**2:.1f} MB · H264 {plan['h264']//1000} kb/s · AAC {plan['aac']//1000} / Opus {plan['opus']//1000} kb/s per language")
        if plan['capped']:print('Telegram / VPS limit takes priority over the percentage range.')
    plan,amount=encode_bounded(progress,job,source,output,audios,burn_filter,plan,gpu_decode=gpu_decode,geometry=geometry,fps=fps,copy_video=copy_video,copy_audio=copy_audio)
    artifacts=[(output,'mp4')]
    print(f"💾 Prepared total: {amount/1024**2:.1f} MB · original {job['size']/1024**2:.1f} MB")
    if sum(path.stat().st_size for path, _ in artifacts) > min(job['output_limit'],SAFE_FILE_LIMIT,plan['max_bytes']):
        raise RuntimeError('Prepared outputs exceed the VPS capacity.')
    for path, kind in artifacts:
        upload(ws, job, path, kind)
    send(ws, type='finish')
    return bool(receive(ws, 'complete').get('continue', False))


def main(ws):
    logging.basicConfig(level=logging.WARNING)
    print('🎬 STREAM STUDIO · Multi-video preparation session\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━')
    print('Session: up to 10 videos, 15 minutes idle, 3 hours total. Keep the notebook open.')
    setup_stage = 'packages'
    setup_complete = False
    temporary=None
    try:
        setup()
        setup_stage = 'gpu'
        gpu = check_gpu()
        if 'T4' not in gpu:
            raise RuntimeError('Select a T4 runtime for this preparation profile.')
        setup_complete = True
        send(ws, type='ready', gpu=gpu, encode_profiles=1,quality_profiles=3, unified=1, native_resolution=1)
        receive(ws, 'ready')
        print('🟢 CONNECTED · Now forward ONE video to your bot. Waiting up to 15 minutes…')
        for index in range(10):
            job = receive(ws, 'job')
            print(f'🎞 {index+1}/10 · {job["name"]}\n📦 {job["size"]/1024**2:.1f} MB · Direct Telegram download')
            print('▶ Video received. Starting direct download automatically…')
            send(ws, type='approve')
            temporary = Path(tempfile.mkdtemp(prefix='studio-video-'))
            try:
                more = process(ws, job, temporary)
            finally:
                shutil.rmtree(temporary,ignore_errors=True);temporary=None
            print('✅ SAVED IN VPS LIBRARY · Select a movie using Bot → Library → Stream.')
            if not more:
                print('Session complete / library full. Connect again when more space is available.')
                break
            print('🟢 READY FOR NEXT VIDEO · Forward the next video to your bot. No new script needed.')
    except (KeyboardInterrupt,asyncio.CancelledError,NotebookDisconnected):
        try:send(ws,type='disconnect',reason='notebook_stopped')
        except Exception:pass
        print('\n⏹ Colab stopped cleanly. Completed library videos are kept; unfinished work is cancelled.',flush=True)
        return
    except BaseException as exc:
        if type(exc).__name__ in ('WebSocketConnectionClosedException','BrokenPipeError','ConnectionResetError'):
            print('\n🔌 Colab disconnected cleanly. Completed library videos kept; unfinished work cancelled.',flush=True)
            return
        try:
            if setup_complete:
                send(ws, type='error')
            else:
                send(ws, type='setup_error', stage=setup_stage)
        except Exception:
            pass
        raise
    finally:
        if temporary:shutil.rmtree(temporary,ignore_errors=True)
