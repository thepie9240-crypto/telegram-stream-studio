"""Owner-only library document export, confined to the configured database group."""
import asyncio,base64,io,time,secrets,html,os
from telethon import Button,types
from video_library import find,entry_label as label
from progress_eta import remaining,clock

DATABASE_GROUP=int(os.environ.get('DATABASE_GROUP_ID','0'))

async def edit(panel,*args,**kwargs):
    try:await asyncio.wait_for(panel.edit(*args,**kwargs),5)
    except Exception:pass

def rows(app):return [[Button.inline(label(i,v),('db:send:'+v['id']).encode())] for i,v in enumerate(app.state.get('videos',[]))]

async def register(app):
    if not DATABASE_GROUP:return
    try:
        from telethon import functions
        peer=await app.bot.get_input_entity(DATABASE_GROUP)
        await app.bot(functions.bots.SetBotCommandsRequest(scope=types.BotCommandScopePeer(peer),lang_code='',commands=[types.BotCommand('vps_telegram','Upload a VPS library video as a document')]))
    except Exception:pass

async def message(app,event):
    command=(event.raw_text or '').split(maxsplit=1)[0].lower() if (event.raw_text or '').strip() else ''
    base,_,mention=command.partition('@')
    if base!='/vps_telegram':return False
    if not DATABASE_GROUP or event.is_private or event.chat_id!=DATABASE_GROUP or event.sender_id!=app.state.get('owner'):return True
    if mention and mention!=getattr(app,'bot_username','').lower():return True
    await register(app)
    choices=rows(app)
    await app.bot.send_message(DATABASE_GROUP,'📤 <b>VPS → TELEGRAM LIBRARY</b>\nSelect a video to upload as a document.\nOriginal caption and thumbnail will be retained when available.' if choices else 'Library is empty.',buttons=choices,parse_mode='html')
    return True

async def callback(app,event):
    action=event.data.decode()
    if not action.startswith('db:'):return False
    if not DATABASE_GROUP or event.is_private or event.chat_id!=DATABASE_GROUP or event.sender_id!=app.state.get('owner'):
        await event.answer('Database group owner controls only.',alert=True);return True
    await event.answer()
    if action.startswith('db:cancel:'):
        if action.split(':')[2]==getattr(app,'export_token',None) and getattr(app,'export_task',None):app.export_task.cancel()
        return True
    if getattr(app,'export_task',None) and not app.export_task.done():
        await event.answer('An upload is already running.',alert=True);return True
    if action=='db:menu':
        await edit(await event.get_message(),'📤 Select a VPS video to upload:',buttons=rows(app));return True
    async with app.accept_lock:
        if getattr(app,'export_task',None) and not app.export_task.done():return True
        info=find(app.state,action.split(':',2)[2])
        if not info or not app.video_path(info).is_file():
            await event.answer('Video is no longer in Library.',alert=True);return True
        panel=await event.get_message();app.export_token=secrets.token_hex(6);app.export_video_id=info['id']
        app.export_task=asyncio.create_task(upload(app,info,panel,app.export_token))
    return True

async def upload(app,info,panel,token):
    began=time.monotonic();current_state=[0,info.get('size',0)];reporter=None
    async def progress(current,total):
        current_state[:]=[current,total]
    async def report():
        while True:
            current,total=current_state;fraction=min(1,current/total) if total else 0
            await edit(panel,'📤 <b>VPS → TELEGRAM · DOCUMENT</b>\n'+html.escape(info['name'])+
                '\n<code>'+'▰'*int(fraction*16)+'▱'*(16-int(fraction*16))+'</code>'+f' {fraction:.1%}\n'+
                f'{current/1024**2:.1f} / {total/1024**2:.1f} MB\n⏳ ETA: '+clock(remaining(current,total,time.monotonic()-began)),
                buttons=[[Button.inline('⏹ Cancel upload',('db:cancel:'+token).encode())]],parse_mode='html')
            await asyncio.sleep(3)
    async def stop_reporter():
        if reporter:
            reporter.cancel();await asyncio.gather(reporter,return_exceptions=True)
    try:
        from encode_profiles import TELEGRAM_LIMIT
        if app.video_path(info).stat().st_size>TELEGRAM_LIMIT:
            await edit(panel,'⚠️ This file exceeds the 2 GB Telegram upload safety limit. Reprocess the original using High / Normal / Low Quality. The VPS video was kept.',buttons=[[Button.inline('↩ Library',b'db:menu')]])
            return
        thumb=None
        if info.get('source_thumb'):
            thumb=io.BytesIO(base64.b64decode(info['source_thumb']));thumb.name='thumbnail.jpg'
        from source_metadata import entities
        attributes=[types.DocumentAttributeFilename(info['name'])]
        if info.get('duration') and info.get('width'):
            attributes.append(types.DocumentAttributeVideo(duration=info['duration'],w=info['width'],h=info['height'],supports_streaming=False))
        await progress(0,info['size'])
        reporter=asyncio.create_task(report())
        result=await app.bot.send_file(DATABASE_GROUP,str(app.video_path(info)),force_document=True,
            caption=info.get('source_caption',''),formatting_entities=entities(info),parse_mode=None,
            thumb=thumb,attributes=attributes,progress_callback=progress)
        await stop_reporter()
        await edit(panel,'✅ <b>DOCUMENT UPLOADED</b>\n'+html.escape(info['name'])+'\nForward this document to the bot after /direct_video to stream without video re-encoding.',buttons=[[Button.inline('↩ Library',b'db:menu')]],parse_mode='html')
        return result
    except asyncio.CancelledError:
        await stop_reporter()
        await edit(panel,'⏹ Upload cancelled. VPS library video was kept.',buttons=[[Button.inline('↩ Library',b'db:menu')]])
    except Exception as exc:
        await stop_reporter()
        await edit(panel,'⚠️ Upload failed ('+type(exc).__name__+'). VPS library video was kept.',buttons=[[Button.inline('↩ Library',b'db:menu')]])
    finally:
        await stop_reporter()
        if getattr(app,'export_token',None)==token:app.export_video_id=None
