"""Validate a bounded, pre-encoded VP8/Opus package before enabling HD replay."""
import asyncio
import hashlib
import json
import math
from pathlib import Path
import secrets
import tarfile


class CacheError(Exception):
    pass


def safe_cache_path(folder, name):
    path = (Path(folder) / name).resolve()
    if path.parent != Path(folder).resolve():
        raise CacheError('Invalid HD cache path.')
    return path


async def probe(path):
    process = await asyncio.create_subprocess_exec(
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        data, _ = await asyncio.wait_for(process.communicate(), 180)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise CacheError('HD cache media එක කියවන්න බැහැ.')
    return json.loads(data)


async def validate_package(package, folder, source_duration):
    # V1 single-audio packages remain supported unchanged.
    version = None
    try:
        with tarfile.open(package, 'r:') as header:
            for index, manifest_member in enumerate(header):
                if index >= 34:
                    raise CacheError('Too many archive members.')
                if manifest_member.name != 'manifest.json':
                    continue
                if manifest_member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or not 0 < manifest_member.size <= 16384:
                    raise CacheError('Invalid manifest.')
                version = json.load(header.extractfile(manifest_member)).get('v')
                break
    except (KeyError, ValueError, AttributeError, tarfile.TarError) as exc:
        raise CacheError('Invalid manifest.') from exc
    if version is None:
        raise CacheError('HD manifest missing.')
    if version == 2:
        from multi_audio_cache import validate
        return await validate(package, folder, source_duration)
    names = {'manifest.json', 'video.ivf', 'audio.ogg'}
    prefix = secrets.token_hex(12)
    video = safe_cache_path(folder, prefix + '.ivf')
    audio = safe_cache_path(folder, prefix + '.ogg')
    keep = False
    try:
        with tarfile.open(package, 'r:') as archive:
            members = []
            for member in archive:
                members.append(member)
                if len(members) > 3:
                    raise CacheError('HD package එකේ files වැඩියි.')
            if len(members) != 3 or {m.name for m in members} != names:
                raise CacheError('HD package එකේ අවශ්‍ය files තුන පමණක් තිබිය යුතුයි.')
            if any(m.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or m.size <= 0 or
                   any('sparse' in key.lower() for key in m.pax_headers) for m in members):
                raise CacheError('HD package එකේ invalid file type එකක් තියෙනවා.')
            if sum(m.size for m in members) > Path(package).stat().st_size:
                raise CacheError('Invalid HD package sizes.')
            if archive.getmember('manifest.json').size > 16384:
                raise CacheError('HD manifest එක විශාල වැඩියි.')
            manifest = json.load(archive.extractfile('manifest.json'))
            if (manifest.get('v') != 1 or manifest.get('video_codec') != 'vp8' or
                manifest.get('audio_codec') != 'opus' or manifest.get('width') != 1280 or
                manifest.get('height') != 720 or manifest.get('fps') != 30):
                raise CacheError('HD package එක VP8 720p/30 fps සහ Opus විය යුතුයි.')
            for name, path, hash_key in [('video.ivf', video, 'video_sha256'), ('audio.ogg', audio, 'audio_sha256')]:
                digest = hashlib.sha256()
                with archive.extractfile(name) as source, path.open('wb') as output:
                    while block := source.read(512 * 1024):
                        output.write(block)
                        digest.update(block)
                if digest.hexdigest() != manifest.get(hash_key):
                    raise CacheError('HD package checksum එක ගැළපෙන්නේ නැහැ.')
        vd, ad = await asyncio.gather(probe(video), probe(audio))
        vs, aus = vd.get('streams', []), ad.get('streams', [])
        if (len(vs) != 1 or vs[0].get('codec_name') != 'vp8' or vs[0].get('width') != 1280 or
            vs[0].get('height') != 720 or vs[0].get('r_frame_rate') != '30/1' or
            len(aus) != 1 or aus[0].get('codec_name') != 'opus' or aus[0].get('channels') != 2):
            raise CacheError('HD package media properties ගැළපෙන්නේ නැහැ.')
        duration = float(vd.get('format', {}).get('duration', 0) or 0)
        sound_duration = float(ad.get('format', {}).get('duration', 0) or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise CacheError('Invalid HD duration.')
        if abs(duration - sound_duration) > max(1, duration * 0.005):
            raise CacheError('HD audio/video duration ගැළපෙන්නේ නැහැ.')
        if source_duration and abs(duration - source_duration) > max(3, source_duration * 0.01):
            raise CacheError('HD video එක සම්පූර්ණ නැහැ.')
        keep = True
        return {'video': video.name, 'audio': audio.name, 'width': 1280, 'height': 720,
                'fps': 30, 'duration': duration, 'video_sha256': manifest['video_sha256'],
                'audio_sha256': manifest['audio_sha256']}
    finally:
        if not keep:
            video.unlink(missing_ok=True)
            audio.unlink(missing_ok=True)


def remove_cache(folder, cache):
    if cache:
        names={cache[key] for key in ('video','audio') if cache.get(key)}
        names.update(t['file'] for t in cache.get('audio_tracks',[]))
        for name in names:
            safe_cache_path(folder, name).unlink(missing_ok=True)
