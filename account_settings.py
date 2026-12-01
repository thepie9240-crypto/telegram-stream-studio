"""Saved streaming accounts/groups; owner control is deliberately separate."""
import asyncio, contextlib, copy, re, secrets
from telethon import Button, TelegramClient, utils
from telethon.sessions import StringSession

MAX_ACCOUNTS=3; MAX_GROUPS=5
def _id(kind): return kind+'-'+secrets.token_hex(6)
def _entry(values,key): return next((x for x in values if x.get('id')==key),None)
def migrate(state):
    p=state.get('stream_profiles')
    if not isinstance(p,dict):
        a=[];g=[]
        if state.get('session'): a=[{'id':'account-1','session':state['session'],'account':state.get('account'),'account_id':state.get('account_id')}]
        if state.get('group'): g=[{'id':'group-1','group':state['group'],'group_title':state.get('group_title')}]
        p={'accounts':a,'groups':g,'active_account':a[0]['id'] if a else None,'active_group':g[0]['id'] if g else None};state['stream_profiles']=p
    p.setdefault('accounts',[]);p.setdefault('groups',[])
    if not p['accounts'] and state.get('session'): p['accounts']=[{'id':'account-1','session':state['session'],'account':state.get('account'),'account_id':state.get('account_id')}]
    if not p['groups'] and state.get('group'): p['groups']=[{'id':'group-1','group':state['group'],'group_title':state.get('group_title')}]
    if p.get('active_account') not in {x['id'] for x in p['accounts']}: p['active_account']=p['accounts'][0]['id'] if p['accounts'] else None
    if p.get('active_group') not in {x['id'] for x in p['groups']}: p['active_group']=p['groups'][0]['id'] if p['groups'] else None
    sync(state);return p
def sync(state):
    p=state['stream_profiles'];a=_entry(p['accounts'],p.get('active_account'));g=_entry(p['groups'],p.get('active_group'))
    state.update(session=a.get('session') if a else None,account=a.get('account') if a else None,account_id=a.get('account_id') if a else None,group=g.get('group') if g else None,group_title=g.get('group_title') if g else None)
def profile_counts(app):
    p=migrate(app.state);return len(p['accounts']),len(p['groups'])
def commit(app):
    old=copy.deepcopy(app.state);migrate(app.state)
    try: app.persist()
    except BaseException: app.state.clear();app.state.update(old);raise
def _idle(app,label):
    from bot import UserError
    if app.busy or app.call: raise UserError(f'{label} can only be changed while idle.')
async def _candidate(text):
    from bot import API_ID,API_HASH,UserError
    c=TelegramClient(StringSession(text),API_ID,API_HASH,receive_updates=False,entity_cache_limit=100,auto_reconnect=True)
    try:
        await asyncio.wait_for(c.connect(),25);me=await asyncio.wait_for(c.get_me(),25)
        if not me or me.bot or getattr(me,'deleted',False): raise UserError('A valid user StringSession is required.')
        return c,me
    except BaseException:
        with contextlib.suppress(Exception): await c.disconnect()
        raise
def account_label(x): return x.get('account') or f'Account ({x.get("account_id") or "?"})'
def group_label(x): return x.get('group_title') or str(x.get('group'))
async def set_session(app,text):
    from bot import UserError,esc
    async with app.accept_lock:
        _idle(app,'Account');previous=copy.deepcopy(app.state);text=''.join(text.strip().strip('`').split())
        if len(text)>4096 or not text.startswith('1'): raise UserError('Send a Telethon 1.x user StringSession.')
        try: StringSession(text)
        except Exception: raise UserError('Invalid StringSession format.')
        c,me=await _candidate(text)
        try:
            p=migrate(app.state);item=next((x for x in p['accounts'] if x.get('account_id')==me.id),None)
            if not item:
                if len(p['accounts'])>=MAX_ACCOUNTS: raise UserError('Three streaming accounts are already saved. Remove one first.')
                item={'id':_id('account')};p['accounts'].append(item)
            item.update(session=c.session.save(),account=(me.first_name or 'User')+f' ({me.id})',account_id=me.id);p['active_account']=item['id'];commit(app)
        except BaseException:
            app.state.clear();app.state.update(previous)
            with contextlib.suppress(Exception): await c.disconnect()
            raise
        old=app.user;app.user=c
        if old and old is not c:
            with contextlib.suppress(Exception,asyncio.CancelledError): await old.disconnect()
    await app.send('✅ <b>STREAMING ACCOUNT SAVED</b>\n👤 '+esc(app.state['account'])+f'\n📚 Accounts: {len(app.state["stream_profiles"]["accounts"])}/{MAX_ACCOUNTS}',app.settings_buttons())
async def select_session(app,key):
    from bot import UserError,esc
    async with app.accept_lock:
        _idle(app,'Account');previous=copy.deepcopy(app.state);p=migrate(app.state);item=_entry(p['accounts'],key)
        if not item: raise UserError('Account profile not found.')
        c,me=await _candidate(item['session'])
        try:
            if item.get('account_id') and item['account_id']!=me.id: raise UserError('Saved account profile is invalid.')
            item.update(session=c.session.save(),account=(me.first_name or 'User')+f' ({me.id})',account_id=me.id);p['active_account']=key;commit(app)
        except BaseException:
            app.state.clear();app.state.update(previous)
            with contextlib.suppress(Exception): await c.disconnect()
            raise
        old=app.user;app.user=c
        if old and old is not c:
            with contextlib.suppress(Exception,asyncio.CancelledError): await old.disconnect()
    await app.send('✅ <b>ACTIVE STREAMING ACCOUNT</b>\n👤 '+esc(app.state['account']),app.settings_buttons())
async def set_group(app,text):
    from bot import UserError,esc
    async with app.accept_lock:
        _idle(app,'Group');previous=copy.deepcopy(app.state);p=migrate(app.state);text=text.strip()
        if re.match(r'^(?:https?://)?(?:t\.me|telegram\.me)/(?:joinchat/|\+)',text,re.I): ref=text
        elif text.lstrip('-').isdigit():
            ref=int(text);ref=int('-100'+str(ref)) if ref>0 else ref
            if not ref: raise UserError('Provide a valid group ID.')
        else:
            for prefix in ('https://t.me/','http://t.me/','t.me/'):
                if text.startswith(prefix): text='@'+text[len(prefix):].rstrip('/')
            if not text.startswith('@') or not 5<=len(text)<=40: raise UserError('Provide a group ID, @username or private invite link.')
            ref=text
        try:
            _,entity=await asyncio.wait_for(app.resolve_group(ref),45);gid=utils.get_peer_id(entity);item=next((x for x in p['groups'] if x.get('group')==gid),None)
            if not item:
                if len(p['groups'])>=MAX_GROUPS: raise UserError('Five streaming groups are already saved. Remove one first.')
                item={'id':_id('group')};p['groups'].append(item)
            item.update(group=gid,group_title=entity.title);p['active_group']=item['id'];commit(app)
        except BaseException: app.state.clear();app.state.update(previous);raise
    await app.send('✅ <b>STREAM GROUP SAVED</b>\n👥 '+esc(entity.title)+f'\n📚 Groups: {len(app.state["stream_profiles"]["groups"])}/{MAX_GROUPS}',app.settings_buttons())
async def select_group(app,key):
    from bot import UserError,esc
    async with app.accept_lock:
        _idle(app,'Group');previous=copy.deepcopy(app.state);p=migrate(app.state);item=_entry(p['groups'],key)
        if not item: raise UserError('Group profile not found.')
        try:
            _,entity=await asyncio.wait_for(app.resolve_group(item['group']),45);item.update(group=utils.get_peer_id(entity),group_title=entity.title);p['active_group']=key;commit(app)
        except BaseException: app.state.clear();app.state.update(previous);raise
    await app.send('✅ <b>ACTIVE STREAM GROUP</b>\n👥 '+esc(app.state['group_title']),app.settings_buttons())
async def remove_active_account(app):
    from bot import UserError
    async with app.accept_lock:
        _idle(app,'Account');p=migrate(app.state);item=_entry(p['accounts'],p.get('active_account'))
        if not item: raise UserError('No account to remove.')
        p['accounts'].remove(item);p['active_account']=p['accounts'][0]['id'] if p['accounts'] else None;commit(app)
        if app.user: await app.user.disconnect();app.user=None
    await app.send('✅ Account removed.',app.settings_buttons())
async def remove_active_group(app):
    from bot import UserError
    async with app.accept_lock:
        _idle(app,'Group');p=migrate(app.state);item=_entry(p['groups'],p.get('active_group'))
        if not item: raise UserError('No group to remove.')
        p['groups'].remove(item);p['active_group']=p['groups'][0]['id'] if p['groups'] else None;commit(app)
    await app.send('✅ Group removed.',app.settings_buttons())
async def accounts_menu(app):
    p=migrate(app.state);rows=[[Button.inline(('✅ ' if x['id']==p['active_account'] else '')+f'{i+1}. {account_label(x)[:48]}',('account_pick:'+x['id']).encode())] for i,x in enumerate(p['accounts'])]
    rows += [[Button.inline('➕ Add StringSession',b'session')],[Button.inline('🗑 Remove active account',b'account_remove')],[Button.inline('⚙️ Settings',b'settings')]]
    await app.send(f'👤 <b>STREAMING ACCOUNTS · {len(p["accounts"])}/{MAX_ACCOUNTS}</b>\nSelect the active streaming account.',rows)
async def groups_menu(app):
    p=migrate(app.state);rows=[[Button.inline(('✅ ' if x['id']==p['active_group'] else '')+f'{i+1}. {group_label(x)[:48]}',('group_pick:'+x['id']).encode())] for i,x in enumerate(p['groups'])]
    rows += [[Button.inline('➕ Add Group',b'group')],[Button.inline('🗑 Remove active group',b'group_remove')],[Button.inline('⚙️ Settings',b'settings')]]
    await app.send(f'👥 <b>STREAMING GROUPS · {len(p["groups"])}/{MAX_GROUPS}</b>\nSelecting a group rechecks the active account permissions.',rows)
