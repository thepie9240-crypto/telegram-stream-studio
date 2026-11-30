"""Strict v2 archive validation: one VP8 video, up to 32 Opus tracks."""
import hashlib,json,math,secrets,tarfile
from hd_cache import CacheError,safe_cache_path,probe


async def validate(package,folder,source_duration):
    prefix=secrets.token_hex(12);created=[];keep=False
    try:
        with tarfile.open(package,'r:') as archive:
            members=[]
            for member in archive:
                members.append(member)
                if len(members)>34:raise CacheError('Too many HD archive members.')
            if len({m.name for m in members})!=len(members):raise CacheError('Duplicate archive members.')
            if any(m.type not in (tarfile.REGTYPE,tarfile.AREGTYPE) or m.size<=0 or any('sparse' in k.lower() for k in m.pax_headers) for m in members):
                raise CacheError('Invalid HD archive member.')
            if sum(m.size for m in members)>package.stat().st_size:raise CacheError('Invalid archive sizes.')
            if archive.getmember('manifest.json').size>16384:raise CacheError('Manifest too large.')
            manifest=json.load(archive.extractfile('manifest.json'))
            if (manifest.get('v')!=2 or manifest.get('video_codec')!='vp8' or manifest.get('audio_codec')!='opus'
                    or manifest.get('width')!=1280 or manifest.get('height')!=720 or manifest.get('fps')!=30):
                raise CacheError('Invalid multi-audio video format.')
            tracks=manifest.get('audio_tracks')
            if not isinstance(tracks,list) or not 2<=len(tracks)<=32:raise CacheError('Invalid audio track list.')
            names=['audio.ogg']+[f'audio-{i}.ogg' for i in range(1,len(tracks))]
            if {m.name for m in members}!={'manifest.json','video.ivf',*names}:raise CacheError('Unexpected archive files.')
            if any(not isinstance(t,dict) or t.get('file')!=name for t,name in zip(tracks,names)):raise CacheError('Invalid audio names/order.')
            def extract(name,suffix,checksum):
                path=safe_cache_path(folder,prefix+suffix);created.append(path)
                digest=hashlib.sha256()
                with archive.extractfile(name) as source,path.open('wb') as output:
                    while data:=source.read(512*1024):output.write(data);digest.update(data)
                if digest.hexdigest()!=checksum:raise CacheError('HD checksum mismatch.')
                return path
            video=extract('video.ivf','.ivf',manifest.get('video_sha256'))
            audio=[]
            for i,(track,name) in enumerate(zip(tracks,names)):
                path=extract(name,f'-audio-{i}.ogg',track.get('sha256'))
                audio.append({'file':path.name,'language':str(track.get('language','und'))[:16],'title':str(track.get('title',f'Audio {i+1}'))[:128]})
        vd=await probe(video);vs=vd.get('streams',[])
        duration=float(vd.get('format',{}).get('duration',0) or 0)
        if (len(vs)!=1 or vs[0].get('codec_name')!='vp8' or vs[0].get('width')!=1280 or vs[0].get('height')!=720
                or vs[0].get('r_frame_rate')!='30/1' or not math.isfinite(duration) or duration<=0):raise CacheError('Invalid multi-audio video.')
        if source_duration and abs(duration-source_duration)>max(3,source_duration*.01):raise CacheError('HD video duration mismatch.')
        for track in audio:
            ad=await probe(safe_cache_path(folder,track['file']));streams=ad.get('streams',[])
            length=float(ad.get('format',{}).get('duration',0) or 0)
            if (len(streams)!=1 or streams[0].get('codec_name')!='opus' or streams[0].get('channels')!=2
                    or not math.isfinite(length) or abs(length-duration)>max(1,duration*.005)):
                raise CacheError('HD audio track format/duration mismatch.')
        keep=True
        return {'video':video.name,'audio':audio[0]['file'],'audio_tracks':audio,'width':1280,'height':720,'fps':30,
                'duration':duration,'video_sha256':manifest['video_sha256']}
    finally:
        if not keep:
            for path in created:path.unlink(missing_ok=True)
