"""Isolated native WebRTC publisher. Receives one local job on stdin.

Uses a presentation/screen source and microphone/movie audio. No incoming
participant media is recorded. Never discards the group's call on exit.
"""
import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import shlex
import signal
import sys
import time

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from telethon import TelegramClient, utils
from telethon.sessions import StringSession

ROOT = Path(__file__).resolve().parent
logging.basicConfig(level=logging.ERROR)


def emit(event, **fields):
    print(json.dumps({'event': event, **fields}), flush=True)


def build_commands(path, audio=0, width=640, height=360, fps=15):
    base = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-threads', '1', '-i', str(path)]
    sound = base + ['-map', f'0:a:{audio}', '-vn', '-ac', '2', '-ar', '48000', '-f', 's16le', 'pipe:1']
    picture = base + [
        '-map', '0:v:0', '-an', '-vf',
        f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps={fps}',
        '-threads', '1', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1']
    return sound, picture


def tree_rss_kb(pid):
    seen = set()

    def visit(current):
        if current in seen:
            return 0
        seen.add(current)
        rss = 0
        try:
            for line in Path(f'/proc/{current}/status').read_text().splitlines():
                if line.startswith('VmRSS:'):
                    rss = int(line.split()[1])
                    break
            # Native WebRTC threads may spawn readers. Linux assigns children
            # to that specific thread, so inspect every task, not only the PID.
            children = set()
            for entry in Path(f'/proc/{current}/task').glob('*/children'):
                with contextlib.suppress(OSError):
                    children.update(int(child) for child in entry.read_text().split())
            rss += sum(visit(child) for child in children)
        except (OSError, ValueError):
            pass
        return rss
    return visit(pid)


async def resolve_peer(client, group):
    try:
        return await client.get_input_entity(group)
    except ValueError:
        async for dialog in client.iter_dialogs():
            if utils.get_peer_id(dialog.entity) == group:
                return dialog.input_entity
        raise ValueError('GroupNotFound')


async def run(job):
    # Native imports are confined to this child process, never the control bot.
    from ntgcalls import MediaSource
    from pytgcalls import PyTgCalls, filters
    from pytgcalls.types import Device, GroupCallConfig, StreamEnded
    from pytgcalls.types.raw import AudioParameters, AudioStream, VideoParameters, VideoStream, Stream

    load_dotenv(ROOT / '.env')
    state = json.loads(Fernet(os.environ['CONFIG_KEY'].encode()).decrypt((ROOT / 'data/settings.enc').read_bytes()))
    group = int(job['group'])
    if group >= 0 or group != state['group']:
        raise ValueError('InvalidGroup')
    path = (ROOT / 'data/downloads' / job['file']).resolve()
    if path.parent != (ROOT / 'data/downloads').resolve() or not path.is_file():
        raise ValueError('InvalidVideo')
    audio = int(job.get('audio', 0))
    width, height, fps = (640, 360, 15) if job.get('quality', '180p') == '360p' else (320, 180, 10)
    client = TelegramClient(StringSession(state['session']), int(os.environ['API_ID']), os.environ['API_HASH'],
                            receive_updates=True, flood_sleep_threshold=15, entity_cache_limit=100)
    calls = None
    started = False
    finished = asyncio.Event()
    try:
        emit('connecting')
        await asyncio.wait_for(client.connect(), 25)
        if not await client.is_user_authorized():
            raise ValueError('SessionExpired')
        await resolve_peer(client, group)
        calls = PyTgCalls(client)

        @calls.on_update(filters.stream_end(StreamEnded.Type.VIDEO))
        async def on_end(_, update):
            if update.chat_id == group:
                finished.set()

        await asyncio.wait_for(calls.start(), 30)
        sound, picture = build_commands(path, audio, width, height, fps)
        media = Stream(
            microphone=AudioStream(MediaSource.SHELL, shlex.join(sound), AudioParameters(48000, 2)),
            screen=VideoStream(MediaSource.SHELL, shlex.join(picture),
                               VideoParameters(width, height, fps, adjust_by_height=False)))
        await asyncio.wait_for(calls.play(group, media, GroupCallConfig(auto_start=False)), 60)
        started = True
        start = time.monotonic()
        last_position = -1
        last_progress = start
        while not finished.is_set():
            position = float(await asyncio.wait_for(calls.time(group), 15))
            rss = tree_rss_kb(os.getpid())
            emit('live', position=position, elapsed=round(time.monotonic() - start, 1),
                 rss_mb=round(rss / 1024, 1), width=width, height=height, fps=fps)
            if rss > 240 * 1024:
                raise MemoryError('WatchModeResourceLimit')
            if position > last_position:
                last_progress = time.monotonic()
                last_position = position
            elif time.monotonic() - last_progress > 45:
                raise TimeoutError('WatchModeStalled')
            limit = float(job.get('limit_seconds', 0))
            if limit and time.monotonic() - start >= limit:
                break
            try:
                await asyncio.wait_for(finished.wait(), 5)
            except asyncio.TimeoutError:
                pass
        emit('ended')
    finally:
        if calls and started:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(calls.leave_call(group, close=False), 10)
        await client.disconnect()


async def main():
    # One small job description, without any credentials.
    raw = sys.stdin.readline(16384)
    job = json.loads(raw)
    task = asyncio.create_task(run(job))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        emit('stopped')
    except Exception as exc:
        emit('error', kind=type(exc).__name__)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
