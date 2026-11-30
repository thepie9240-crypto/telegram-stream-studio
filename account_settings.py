"""Transactional streaming identity settings, separate from the bot owner."""
import asyncio
import contextlib
from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession


def commit(app, changes):
    previous=app.state.copy()
    app.state.update(changes)
    try:app.persist()
    except BaseException:
        app.state.clear();app.state.update(previous)
        raise


async def set_session(app,text):
    from bot import API_ID,API_HASH,UserError,esc
    async with app.accept_lock:
        if app.busy or app.call:raise UserError('Account මාරු කිරීමට මුලින් දැනට යන stream / task එක Stop කරන්න.')
        text=''.join(text.strip().strip('`').split())
        if len(text)>4096 or not text.startswith('1'):
            raise UserError('Telethon 1.x user StringSession එකක් දෙන්න. Bot Token / Pyrogram session නොගැළපේ. පැරණි setup එක වෙනස් කළේ නැහැ.')
        try:session=StringSession(text)
        except Exception:raise UserError('StringSession format එක වැරදියි. සම්පූර්ණ Telethon session එක නැවත එවන්න; පැරණි setup එක තවම තියෙනවා.')
        candidate=TelegramClient(session,API_ID,API_HASH,receive_updates=False,entity_cache_limit=100,flood_sleep_threshold=15)
        group_ready=False;group_notice=False
        try:
            await asyncio.wait_for(candidate.connect(),25)
            me=await asyncio.wait_for(candidate.get_me(),25)
            if not me or me.bot or getattr(me,'deleted',False):raise UserError('වලංගු user account session එකක් අවශ්‍යයි. පැරණි setup එක වෙනස් කළේ නැහැ.')
            changes={'session':candidate.session.save(),'account':(me.first_name or 'User')+f' ({me.id})','account_id':me.id}
            if app.state.get('group'):
                try:
                    _,entity=await asyncio.wait_for(app.resolve_group(app.state['group'],client=candidate),45)
                    changes.update(group=utils.get_peer_id(entity),group_title=entity.title)
                    group_ready=True
                except (UserError,errors.ChannelPrivateError,errors.UserNotParticipantError,errors.ChatAdminRequiredError):
                    changes.update(group=None,group_title=None)
                    group_notice=True
            # Persist before replacing/disconnecting the old working client.
            commit(app,changes)
        except BaseException:
            with contextlib.suppress(Exception):await candidate.disconnect()
            raise
        old=app.user
        app.user=candidate
        if old and old is not candidate:
            with contextlib.suppress(Exception,asyncio.CancelledError):
                await asyncio.wait_for(old.disconnect(),10)
    message=('✅ <b>STREAMING ACCOUNT CONNECTED</b>\n👤 '+esc(app.state['account'])+
             '\n🔐 Bot owner: <code>'+str(app.state['owner'])+'</code> (වෙනස් නොවීය)\n')
    if group_ready:message+='👥 දැනට තෝරා ඇති group එකේ admin අවසරත් තහවුරු කළා.'
    elif group_notice:message+='⚠️ අලුත් account එකට පැරණි group එකේ අවසර නැහැ. ඒ group එක ඉවත් කළා; Settings → Set Group හරහා අලුත් group එක තෝරන්න.'
    else:message+='දැන් Settings → Set Group තෝරන්න.'
    await app.send(message,app.settings_buttons())


async def set_group(app,text):
    from bot import UserError,esc
    async with app.accept_lock:
        if app.busy or app.call:raise UserError('Group මාරු කිරීමට මුලින් දැනට යන stream / task එක Stop කරන්න.')
        text=text.strip()
        if text.lstrip('-').isdigit():
            reference=int(text)
            if reference==0:raise UserError('වලංගු Group ID එකක් දෙන්න.')
            # Telegram Desktop displays the positive supergroup ID in some clients.
            if reference>0:reference=int('-100'+str(reference))
        else:
            for prefix in ('https://t.me/','http://t.me/','t.me/'):
                if text.startswith(prefix):text='@'+text[len(prefix):].rstrip('/')
            if not text.startswith('@') or not 5<=len(text)<=40:
                raise UserError('Group ID (-100...), raw group ID හෝ public @username එක දෙන්න. පැරණි group එක වෙනස් නොවීය.')
            reference=text
        _,entity=await asyncio.wait_for(app.resolve_group(reference),45)
        commit(app,{'group':utils.get_peer_id(entity),'group_title':entity.title})
    await app.send('✅ <b>STREAM GROUP UPDATED</b>\n👥 '+esc(entity.title)+
                   '\nID: <code>'+str(app.state['group'])+'</code>\nManage Video Chats අවසර තහවුරු කළා. ඊළඟ stream එකට මේ group එක භාවිත වේ.',app.settings_buttons())
