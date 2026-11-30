# Paste this ENTIRE file into ONE Google Colab Python cell and run it manually.
# Runtime -> Change runtime type -> T4 GPU. One requested video, then disconnect.
# No background queue, keep-alive tricks, or remote control of the Colab runtime.

import base64
import collections
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tarfile


def setup_packages():
    packages = subprocess.run(
        [sys.executable, '-m', 'pip', 'install', '-q', 'paramiko>=3.5,<5', 'websocket-client>=1.8,<2', 'tqdm'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if packages.returncode:
        raise RuntimeError('Python packages install failed. Check the notebook internet connection.')
    if not shutil.which('ffmpeg'):
        result = subprocess.run(['apt-get', 'update', '-qq'], capture_output=True)
        if result.returncode:
            raise RuntimeError('Cannot install FFmpeg: apt update failed.')
        result = subprocess.run(['apt-get', 'install', '-y', '-qq', 'ffmpeg'], capture_output=True)
        if result.returncode:
            raise RuntimeError('FFmpeg installation failed.')


def check_gpu():
    if not shutil.which('nvidia-smi'):
        raise RuntimeError('Select Runtime → Change runtime type → T4 GPU, then run this cell again.')
    result = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError('NVIDIA GPU is unavailable. Reconnect to a T4 runtime.')
    print('GPU:', result.stdout.strip())
    # Some GPUs (e.g. A100) have no NVENC; some FFmpeg/driver pairs are incompatible.
    smoke = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                            '-i', 'color=s=1280x720:r=30', '-frames:v', '1', '-c:v', 'h264_nvenc',
                            '-pix_fmt', 'yuv420p', '-f', 'null', '-'], capture_output=True, text=True, timeout=45)
    if smoke.returncode:
        print(smoke.stderr[-1800:])
        raise RuntimeError('NVENC 720p self-test failed. See the encoder diagnostic above for the specific cause.')
    return result.stdout.strip()


def decode_ticket(text):
    if len(text) > 10000:
        raise ValueError('Invalid ticket length.')
    ticket = json.loads(base64.urlsafe_b64decode(text + '=' * (-len(text) % 4)))
    if ticket.get('v') != 1 or ticket.get('user') != 'colab-encode' or ticket.get('ws_port') != 8768:
        raise ValueError('Use the ticket from your own bot GPU Encode menu.')
    return ticket


def connect(ticket):
    import paramiko
    import websocket
    # Exact SSH host-key verification. Never use an unverified AutoAddPolicy.
    fields = ticket['host_key'].split()
    if fields[0] != 'ssh-ed25519':
        raise ValueError('Unsupported host key type.')
    host_key = paramiko.Ed25519Key(data=base64.b64decode(fields[1]))
    private_key = paramiko.Ed25519Key.from_private_key(io.StringIO(ticket['key']))
    raw = socket.create_connection((ticket['host'], ticket['port']), timeout=30)
    transport = paramiko.Transport(raw)
    try:
        transport.connect(hostkey=host_key, username=ticket['user'], pkey=private_key)
        transport.set_keepalive(30)
        channel = transport.open_channel('direct-tcpip', ('127.0.0.1', ticket['ws_port']), ('127.0.0.1', 0), timeout=30)
        channel.settimeout(180)
        ws = websocket.create_connection('ws://127.0.0.1:8768/', socket=channel,
                                         timeout=180, enable_multithread=True, suppress_origin=True)
        ws.send(json.dumps({'token': ticket['token'], 'version': 1}))
        message = json.loads(ws.recv())
        if message.get('type') != 'job':
            raise RuntimeError('Ticket rejected. Get a new GPU Encode ticket from the bot.')
        return transport, ws, message
    except BaseException:
        transport.close()
        raise


def download_source(ws, job, path):
    from tqdm.auto import tqdm
    ws.send(json.dumps({'type': 'download'}))
    begin = json.loads(ws.recv())
    if begin.get('type') != 'download_begin':
        raise RuntimeError('VPS did not start the transfer.')
    total = int(job['size'])
    if total + 512 * 1024**2 > shutil.disk_usage(path.parent).free:
        raise RuntimeError('Not enough Colab disk space.')
    digest = hashlib.sha256()
    received = 0
    with path.open('wb') as output, tqdm(total=total, unit='B', unit_scale=True, desc='① VPS → Colab') as progress:
        while True:
            data = ws.recv()
            if isinstance(data, str):
                end = json.loads(data)
                if end.get('type') != 'download_end':
                    raise RuntimeError('Source transfer failed.')
                if received != total or digest.hexdigest() != end['sha256']:
                    raise RuntimeError('Source checksum mismatch.')
                break
            if received + len(data) > total:
                raise RuntimeError('Unexpected source size.')
            output.write(data)
            digest.update(data)
            received += len(data)
            progress.update(len(data))


def encode_nvenc(ws, job, source, output):
    command = ['ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error', '-i', str(source),
               '-map', '0:v:0', '-map', '0:a:' + str(int(job['audio'])), '-sn', '-dn',
               '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p',
               '-c:v', 'h264_nvenc', '-preset', 'p4', '-tune', 'hq', '-rc', 'vbr', '-cq', '23',
               '-b:v', '0', '-maxrate', '4M', '-bufsize', '8M', '-r', '30', '-g', '60', '-bf', '0',
               '-c:a', 'aac', '-b:a', '128k', '-ar', '48000', '-ac', '2',
               '-movflags', '+faststart', '-progress', 'pipe:1', '-stats_period', '1', str(output)]
    run_encoder(ws, job, command, output, '② T4 → H.264')


class EncodeSizeExceeded(RuntimeError):
    def __init__(self,amount,position):
        self.amount,self.position=amount,position
        super().__init__('Encode exceeded its size cap; bitrate correction is required before upload.')

def run_encoder(ws, job, command, output, label):
    from tqdm.auto import tqdm
    from progress_eta import remaining,clock
    began=time.monotonic()
    duration = float(job.get('duration', 0))
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    errors = collections.deque(maxlen=20)

    def read_errors():
        for line in process.stderr:
            errors.append(line.strip())

    reader = threading.Thread(target=read_errors, daemon=True)
    reader.start()
    position = 0
    speed = '—'
    last_report = 0
    progress = tqdm(total=duration or None, unit='s', desc=label)
    try:
        for line in process.stdout:
            key, _, value = line.strip().partition('=')
            if key == 'out_time_us':
                try:
                    position = max(0, int(value) / 1_000_000)
                except ValueError:
                    continue
            elif key == 'speed':
                speed = value
            elif key == 'progress':
                amount = min(position, duration) if duration else position
                progress.update(max(0, amount - progress.n))
                eta=remaining(position,duration,time.monotonic()-began,speed=speed)
                progress.set_postfix(speed=speed, ETA=clock(eta), refresh=False)
                if time.monotonic() - last_report >= 2:
                    ws.send(json.dumps({'type': 'progress', 'seconds': position, 'speed': speed,'eta_seconds':eta}))
                    last_report = time.monotonic()
                if output.exists() and output.stat().st_size > int(job['output_limit']):
                    raise EncodeSizeExceeded(output.stat().st_size,position)
        code = process.wait()
        reader.join(timeout=3)
        if code:
            print('\n'.join(errors))
            raise RuntimeError('Video encode failed. See FFmpeg error above.')
    finally:
        progress.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        reader.join(timeout=3)
        process.stdout.close()
        process.stderr.close()


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while data := source.read(1024 * 1024):
            digest.update(data)
    return digest.hexdigest()


def prepare_watch_hd(ws, job, source, output):
    video, audio = output.parent / 'video.ivf', output.parent / 'audio.ogg'
    command = ['ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error', '-i', str(source),
               '-map', '0:v:0', '-an', '-vf',
               'fps=30,scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1280:720:(ow-iw)/2:(oh-ih)/2',
               '-c:v', 'libvpx', '-deadline', 'realtime', '-cpu-used', '4', '-b:v', '2500k', '-crf', '16',
               '-g', '30', '-lag-in-frames', '0', '-auto-alt-ref', '0', '-threads', str(min(4, os.cpu_count() or 2)),
               '-pix_fmt', 'yuv420p', '-progress', 'pipe:1', '-stats_period', '1', '-f', 'ivf', str(video)]
    run_encoder(ws, job, command, video, '② Prepare VP8 720p / 30 fps')
    print('Preparing Opus audio…')
    sound = subprocess.run([
        'ffmpeg', '-y', '-hide_banner', '-nostdin', '-loglevel', 'error', '-i', str(source),
        '-map', '0:a:' + str(int(job['audio'])), '-vn', '-c:a', 'libopus', '-b:a', '128k',
        '-frame_duration', '20', '-page_duration', '20000', '-ac', '2', '-ar', '48000', '-f', 'ogg', str(audio)],
        capture_output=True, text=True, timeout=600)
    if sound.returncode:
        print(sound.stderr[-1800:])
        raise RuntimeError('Opus audio preparation failed.')
    manifest = {'v': 1, 'video_codec': 'vp8', 'audio_codec': 'opus', 'width': 1280,
                'height': 720, 'fps': 30, 'video_sha256': sha256_file(video), 'audio_sha256': sha256_file(audio)}
    document = output.parent / 'manifest.json'
    document.write_text(json.dumps(manifest))
    with tarfile.open(output, 'w') as archive:
        for path in (document, video, audio):
            archive.add(path, arcname=path.name, recursive=False)


def upload_result(ws, job, output):
    from tqdm.auto import tqdm
    total = output.stat().st_size
    if total <= 0 or total > int(job['output_limit']):
        raise RuntimeError('Invalid encoded output size.')
    digest = hashlib.sha256()
    with output.open('rb') as source:
        while data := source.read(1024 * 1024):
            digest.update(data)
    ws.send(json.dumps({'type': 'upload_begin', 'size': total, 'sha256': digest.hexdigest()}))
    reply = json.loads(ws.recv())
    if reply.get('type') != 'upload_ready':
        raise RuntimeError('VPS rejected the upload.')
    with output.open('rb') as source, tqdm(total=total, unit='B', unit_scale=True, desc='③ Colab → VPS') as progress:
        while data := source.read(512 * 1024):
            ws.send_binary(data)
            progress.update(len(data))
    while True:
        reply = json.loads(ws.recv())
        if reply.get('type') == 'complete':
            if reply.get('sha256') != digest.hexdigest():
                raise RuntimeError('VPS checksum acknowledgement mismatch.')
            return
        if reply.get('type') != 'validating':
            raise RuntimeError(reply.get('message', 'VPS validation failed.'))


def main():
    print('🎬 STREAM STUDIO · One-video Colab preparation')
    print('Run this cell manually for each video.')
    print('Google does not guarantee GPU availability or runtime duration.')
    setup_packages()
    ticket = decode_ticket(getpass.getpass('Paste the GPU ticket from your own bot (hidden): ').strip())
    if ticket.get('kind') == 'watch_hd':
        print('Watch HD: preparing VP8 + Opus once using CPU. A GPU is not required for this codec.')
    else:
        check_gpu()
    transport = ws = None
    try:
        transport, ws, job = connect(ticket)
        # Remove the private transfer key from the ticket dictionary after authentication.
        ticket.clear()
        print('Video:', job['name'])
        print('Transfer uses a restricted SSH tunnel; Telegram credentials stay on the VPS.')
        with tempfile.TemporaryDirectory(prefix='colab-one-video-') as temporary:
            source = Path(temporary) / 'source.mkv'
            is_watch = job.get('kind') == 'watch_hd'
            output = Path(temporary) / ('watch-hd.tar' if is_watch else 'encoded.mp4')
            download_source(ws, job, source)
            if is_watch:
                prepare_watch_hd(ws, job, source, output)
            else:
                encode_nvenc(ws, job, source, output)
            upload_result(ws, job, output)
        print('✅ Encoded video verified and saved on the VPS. Check your bot / Telegram group.')
        print('Disconnected. Run the cell again with a NEW ticket for another video.')
    except BaseException:
        if ws:
            try:
                ws.send(json.dumps({'type': 'error'}))
            except Exception:
                pass
        raise
    finally:
        if ws:
            ws.close()
        if transport:
            transport.close()


if __name__ == '__main__':
    main()
