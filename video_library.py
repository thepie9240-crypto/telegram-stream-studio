"""Fifteen persistent library entries; migration preserves existing movies."""
import secrets

MAX_VIDEOS = 15

def entry_label(index,video):
    single=video.get('unified') or (not video.get('watch_hd') and not video.get('original'))
    amount=f'[{video.get("size",0)/1024**2:.1f} MB] ' if single else ''
    return f'{index+1}. {amount}{"[direct] " if video.get("direct") else ""}{video["name"][:40]}'


def migrate(state):
    if 'videos' not in state:
        state['videos'] = [state['last']] if state.get('last') else []
        # New uploads are explicitly selected and played from the library.
        state['auto'] = False
    for video in state['videos']:
        video.setdefault('id', secrets.token_hex(6))
    current = state.get('last')
    if current:
        state['last'] = next((v for v in state['videos'] if v['file'] == current['file']), None)
    return state['videos']


def add(state, video):
    videos = migrate(state)
    if len(videos) >= MAX_VIDEOS:
        raise ValueError(f'Library full ({MAX_VIDEOS}/{MAX_VIDEOS}). Delete a video first.')
    video = {**video, 'id': secrets.token_hex(6)}
    videos.append(video)
    state['last'] = video
    return video


def find(state, identifier):
    return next((v for v in migrate(state) if v['id'] == identifier), None)


def drop(state, identifier):
    video = find(state, identifier)
    if video is None:
        raise ValueError('Video no longer exists.')
    state['videos'].remove(video)
    if (state.get('last') or {}).get('id') == identifier:
        state['last'] = next(iter(state['videos']), None)
    return video
