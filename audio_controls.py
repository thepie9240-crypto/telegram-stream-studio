"""Per-video audio menus and live switches. Video sender is never restarted."""
import asyncio,socket
from telethon import Button
from gpu_bridge import inspect_media
from video_library import find


def tracks_from_metadata(meta):
    return [{'index':i,'language':str(s.get('tags',{}).get('language','und'))[:16],
             'title':str(s.get('tags',{}).get('title') or s.get('tags',{}).get('handler_name') or f'Audio {i+1}')[:128]}
            for i,s in enumerate(s for s in meta.get('streams',[]) if s.get('codec_type')=='audio')]


async def menu(app):
    from bot import UserError,esc
    info=app.stream_info if app.busy and app.stream_info else app.state.get('last')
    if not info:raise UserError('මුලින් Library එකෙන් වීඩියෝවක් තෝරන්න.')
    if info.get('direct'):raise UserError('මේ live Audio Track control එක සාමාන්‍ය prepared වීඩියෝ සඳහායි; Direct experiment එකට තවම නැහැ.')
    tracks=info.get('audio_tracks')
    if not tracks:
        tracks=tracks_from_metadata(await inspect_media(app.video_path(info)))
    if not tracks:raise UserError('මේ වීඩියෝවේ audio tracks හමු වුණේ නැහැ.')
    info['audio_tracks']=tracks
    selected=getattr(app,'stream_audio',app.state['audio']) if app.busy else info.get('default_audio',0)
    buttons=[]
    for index,track in enumerate(tracks):
        label=f'{"✅ " if index==selected else ""}{index+1}. {track.get("language","und")} · {track.get("title","Audio")}'[:60]
        buttons.append([Button.inline(label,('audio_pick:'+info['id']+':'+str(index)+':'+((getattr(app,'playback_id',None) or 'idle') if app.busy else 'idle')).encode())])
    from playback_controls import buttons as playback_buttons
    buttons.extend(playback_buttons(app))
    buttons.append([Button.inline('↩ Library',b'library'),Button.inline('🏠 Menu',b'home')])
    await app.send('🔊 <b>AUDIO TRACK</b>\n'+esc(info['name'])+'\n\nSelect an audio track. The Group Call stays open.\n'
                   'RTMP may briefly buffer while switching tracks; Watch Together keeps the same sender.\n'
                   'Only tracks available in the prepared file can be selected.',buttons)


async def select(app,identifier,index,token=None,show_menu=True):
    from bot import UserError
    if app.audio_lock.locked():raise UserError('Audio/playback control ක්‍රියාත්මකයි. මඳක් බලා නැවත ඔබන්න.')
    async with app.audio_lock:
        info=find(app.state,identifier)
        if not info or info.get('direct'):raise UserError('Prepared video එකක් තෝරන්න.')
        tracks=info.get('audio_tracks')
        if not tracks:tracks=tracks_from_metadata(await inspect_media(app.video_path(info)))
        if not 0<=index<len(tracks):raise UserError('මේ audio track එක දැන් නැහැ.')
        if app.busy:
            if (token is not None or getattr(app,'playback_id',None)) and token!=getattr(app,'playback_id',None):raise UserError('මේ audio menu එක පැරණියි. Live Audio Track menu එක නැවත විවෘත කරන්න.')
            if not app.stream_info or app.stream_info.get('id')!=identifier or not app.audio_switch:
                raise UserError('මේ stream එක audio මාරු කිරීමට තවම සූදානම් නැහැ.')
            if index!=getattr(app,'stream_audio',app.state['audio']):await app.audio_switch(index)
            app.stream_audio=index
        info['audio_tracks']=tracks;info['default_audio']=index
        app.state['audio']=index
        app.persist()
    if show_menu:await menu(app)


def rtmp_filter(audios,selected):
    """Return the local control endpoint and a named audio-only filter graph."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    endpoint=f'tcp://127.0.0.1:{port}'
    inputs=''.join(f'[0:{s["index"]}]' for s in audios)
    escaped=endpoint.replace(':',r'\:')
    graph=f"{inputs}astreamselect@audio_select=inputs={len(audios)}:map={selected},azmq=bind_address='{escaped}'[selected_audio]"
    return endpoint,graph


async def switch_rtmp(endpoint,index):
    import zmq,zmq.asyncio
    from bot import UserError
    context=zmq.asyncio.Context.instance();sock=context.socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER,0);sock.connect(endpoint)
    try:
        await sock.send_string(f'astreamselect@audio_select map {index}')
        reply=await asyncio.wait_for(sock.recv_string(),5)
        if not reply.startswith('0 '):raise UserError('Audio selector එක track change එක පිළිගත්තේ නැහැ.')
    except TimeoutError as exc:raise UserError('Stream audio control timeout. Video එක restart කළේ නැහැ; නැවත try කරන්න.') from exc
    finally:sock.close()
