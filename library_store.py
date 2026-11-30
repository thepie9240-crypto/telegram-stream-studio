"""Crash-recoverable manual deletion; never delete media before committing state."""
import json,logging,secrets
from pathlib import Path
from hd_cache import safe_cache_path
from service_health import atomic_write
from video_library import drop

LOG=logging.getLogger('streambot')

def assets(app,video):
    source=app.video_path(video);paths={source}
    if video.get('original'):paths.add(app.video_path({'file':video['original']}))
    cache=video.get('watch_hd') or {}
    names={cache[k] for k in ('video','audio') if cache.get(k)}
    names.update(t['file'] for t in cache.get('audio_tracks',[]))
    paths.update(safe_cache_path(source.parent,name) for name in names)
    return sorted(paths)

def delete(app,video):
    folder=app.video_path(video).parent;token=secrets.token_hex(12)
    journal=folder/('.delete-'+token+'.json')
    records=[]
    for index,path in enumerate(assets(app,video)):
        if path.exists():
            if not path.is_file():raise ValueError('Invalid library media path')
            records.append({'original':path.name,'trash':f'.discard-{token}-{index}'})
    atomic_write(journal,json.dumps({'v':1,'id':video['id'],'files':records}).encode(),durable=True)
    moved=[];previous=list(app.state['videos']);last=app.state.get('last')
    try:
        for item in records:
            source=safe_cache_path(folder,item['original']);target=safe_cache_path(folder,item['trash'])
            if target.exists():raise FileExistsError('Deletion transaction already exists')
            source.rename(target);moved.append(item)
        drop(app.state,video['id']);app.persist()
    except BaseException:
        app.state['videos']=previous;app.state['last']=last
        restored=True
        for item in reversed(moved):
            try:safe_cache_path(folder,item['trash']).rename(safe_cache_path(folder,item['original']))
            except OSError:restored=False
        if restored:journal.unlink(missing_ok=True)
        raise
    # If cleanup fails or the process dies, startup finishes this transaction.
    try:
        for item in records:safe_cache_path(folder,item['trash']).unlink(missing_ok=True)
        journal.unlink(missing_ok=True)
    except OSError:LOG.warning('Committed library deletion cleanup deferred')

def recover(folder,state):
    folder=Path(folder);present={v['id'] for v in state.get('videos',[])}
    for journal in folder.glob('.delete-*.json'):
        try:
            if journal.stat().st_size>65536:raise ValueError('Deletion journal too large')
            data=json.loads(journal.read_text());assert data.get('v')==1
            if len(data['files'])>70:raise ValueError('Too many deletion files')
            for item in data['files']:
                source=safe_cache_path(folder,item['original']);trash=safe_cache_path(folder,item['trash'])
                if not trash.name.startswith('.discard-'):raise ValueError('Invalid deletion path')
                if not trash.exists():continue
                if data['id'] in present:
                    if source.exists():raise FileExistsError('Recovery target exists')
                    trash.rename(source)
                else:trash.unlink()
            journal.unlink()
        except Exception as exc:LOG.warning('Deletion recovery deferred: %s',type(exc).__name__)

def clean_transients(folder):
    import shutil
    folder=Path(folder).resolve()
    for path in folder.iterdir():
        # Generated scratch directories only; never recurse into library paths
        # or follow a symlink created outside the service.
        if path.parent.resolve()!=folder or path.is_symlink():continue
        try:
            if path.name.startswith(('watch-unified-','direct-remux-')) and path.is_dir():shutil.rmtree(path)
            elif path.name.endswith('.part') and path.is_file():path.unlink()
        except OSError:LOG.warning('Temporary file cleanup deferred')
