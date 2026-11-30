"""Bounded parallel MTProto downloads, with non-blocking UI progress.

Each worker fetches interleaved, aligned 512 KiB chunks via Telethon's public
iterator. Disk writes use offsets so out-of-order replies cannot corrupt data.
Only a handful of chunks are in memory. Telegram FloodWait errors propagate;
parallelism is deliberately limited rather than spawning unbounded requests.
"""
import asyncio
import contextlib
import logging
import math
import os

CHUNK_SIZE = 512 * 1024
DEFAULT_WORKERS = 4
LOG = logging.getLogger('streambot.download')


async def download_video(client, message, path, progress_callback, *, workers=DEFAULT_WORKERS,
                         progress_interval=5):
    total = int(message.document.size)
    if total <= 0:
        raise ValueError('Empty video')
    workers = min(max(1, int(workers)), 4, math.ceil(total / CHUNK_SIZE))
    stride = workers * CHUNK_SIZE
    received = 0
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)

    async def worker(index):
        nonlocal received
        offset = index * CHUNK_SIZE
        count = (total - 1 - offset) // stride + 1
        iterator = client.iter_download(message, offset=offset, stride=stride, limit=count,
                                        chunk_size=CHUNK_SIZE, request_size=CHUNK_SIZE,
                                        file_size=total)
        try:
            async for data in iterator:
                expected = min(CHUNK_SIZE, total - offset)
                if len(data) != expected:
                    raise IOError('Incomplete Telegram file chunk')
                view = memoryview(data)
                written = 0
                while written < len(view):
                    amount = os.pwrite(fd, view[written:], offset + written)
                    if amount <= 0:
                        raise IOError('Incomplete disk write')
                    written += amount
                received += written
                offset += stride
        finally:
            await iterator.close()

    async def reporter():
        while True:
            try:
                await progress_callback(received, total)
            except Exception as exc:
                # A failed UI edit must never abort or stall the file transfer.
                LOG.warning('Progress update failed: %s', type(exc).__name__)
            await asyncio.sleep(progress_interval)

    tasks = [asyncio.create_task(worker(index)) for index in range(workers)]
    ui_task = asyncio.create_task(reporter())
    try:
        await asyncio.gather(*tasks)
        if received != total or os.fstat(fd).st_size != total:
            raise IOError('Incomplete Telegram download')
    finally:
        # gather() does not automatically stop siblings after a worker fails.
        for task in tasks:
            if not task.done():
                task.cancel()
        ui_task.cancel()
        await asyncio.gather(*tasks, ui_task, return_exceptions=True)
        os.close(fd)
    with contextlib.suppress(Exception):
        await progress_callback(received, total)
    return str(path)
