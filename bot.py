"""Single-owner Telegram video streaming service; Linux + FFmpeg + PM2.

Bot uses MTProto for large downloads. The configured streaming user's session
creates video chats; only the private owner controls the bot. H.264 is copied.
"""
import asyncio
import re
import contextlib
from contextvars import ContextVar
import hmac
import html
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import signal
import sys
import time

# Helpers import "bot". Share the running entrypoint rather than loading a
# second module with a different UserError class when launched as python bot.py.
if __name__ == '__main__':
    sys.modules['bot'] = sys.modules[__name__]

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from telethon import TelegramClient, Button, events, functions, types, errors, utils
from telethon.sessions import StringSession
from downloader import download_video
import direct_video
import account_settings
from gpu_bridge import GpuBridge, GpuError
from studio_bridge import StudioBridge
from video_library import migrate, find, drop, MAX_VIDEOS, entry_label
from watch_mode import WatchPublisher, WatchError
from hd_cache import CacheError, remove_cache

os.umask(0o077)
ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
DATA = ROOT / 'data'
DOWNLOADS = DATA / 'downloads'
for folder in (DATA, DOWNLOADS, ROOT / 'logs'):
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
API_ID = int(os.environ['API_ID'])
API_HASH = os.environ['API_HASH']
PAIRING_CODE = os.environ['PAIRING_CODE']
CIPHER = Fernet(os.environ['CONFIG_KEY'].encode())
LOG = logging.getLogger('streambot')
MENU_CONTEXT = ContextVar('streambot_menu', default=None)
logging.basicConfig(level=logging.WARNING, format='%(asctime)s %(levelname)s %(message)s')
# Never log incoming updates, credentials, FFmpeg arguments, or exception text.


def esc(value):
    return html.escape(str(value))


def size(n):
    n = float(n)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.1f} {unit}'
        n /= 1024


def clock(seconds):
    if seconds is None or seconds < 0:
        return '—'
    seconds = int(seconds)
    return f'{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}'


def bar(fraction):
    fraction = max(0, min(1, fraction))
    filled = int(fraction * 16)
    return '▰' * filled + '▱' * (16 - filled)


def save_state(state):
    from service_health import atomic_write
    atomic_write(DATA/'settings.enc',CIPHER.encrypt(json.dumps(state).encode()),durable=True)


def load_state():
    path = DATA / 'settings.enc'
    if path.exists():
        # A wrong key or corrupt file must fail closed, never reset ownership.
        return json.loads(CIPHER.decrypt(path.read_bytes()))
    return {'owner': None, 'session': None, 'account': None, 'group': None,
            'group_title': None, 'auto': True, 'audio': 0, 'last': None,
            'owned_call': None}


class UserError(Exception):
    pass


class RoutedCallback:
    """Telethon exposes callback data as a read-only property."""
    def __init__(self, event, data):
        self.event, self.data = event, data

    def __getattr__(self, name):
        return getattr(self.event, name)


class StreamBot:
    def __init__(self):
        self.state = load_state()
        account_settings.migrate(self.state)
        self.state.setdefault('stream_mode', 'rtmp')
        __import__('encode_profiles').migrate(self.state)
        self.state.setdefault('watch_quality', '180p')
        migrate(self.state)
        self.bot = TelegramClient(str(DATA / 'bot'), API_ID, API_HASH,
                                  flood_sleep_threshold=15, entity_cache_limit=100,
                                  connection_retries=10,retry_delay=3,auto_reconnect=True)
        self.user = None
        self.pending = None
        self.direct_input = None
        self.job = None
        self.preparation_task=None
        self.export_task=None
        self.export_token=None
        self.export_video_id=None
        self.health_task=None
        self.proc = None
        self.call = self.state.get('owned_call')
        self.phase = 'idle'
        self.progress = ''
        self.status_message = None
        self.last_edit = 0
        self.position = 0
        self.speed = '—'
        self.stop_requested = False
        self.accept_lock = asyncio.Lock()
        self.stop_lock = asyncio.Lock()
        self.audio_lock = asyncio.Lock()
        self.stream_info = None
        self.live_mirrors = {}
        self.mirror_lock = asyncio.Lock()
        self.mirror_views = {}
        self.stream_group = None
        self.active_stream_mode = None
        self.admin_input = None
        self.bot_username = ''
        self.audio_switch = None
        self.stream_audios = []
        self.stream_audio = 0
        self.playback_ctl = None
        self.playback_paused = False
        self.playback_id = None
        self.watch_recovery_state=None
        self.watch_resume_expired=False
        self.watch_resume_future=None
        self.pause_deadline=None
        self.pause_expired=False
        self.stream_duration = 0
        self.position_updated = time.monotonic()
        self.navigation = {}
        self.gpu = StudioBridge(self)
        self.watch = WatchPublisher(self)

    @property
    def busy(self):
        return self.job is not None and not self.job.done()

    def persist(self):
        save_state(self.state)

    def buttons(self):
        return [
            [Button.inline('📥 Add Video', b'upload'), Button.inline('📚 Library / Stream', b'library')],
            [Button.inline('📊 Status', b'status'), Button.inline('⏹ Stop', b'stop')],
            [Button.inline('🔌 Connect Colab · T4', b'gpu')],
            [Button.inline('🎚 Re Encode: ' + __import__('encode_profiles').label(self.state['encode_mode']), b'encode')],
            [Button.inline('🎛 Mode: ' + ('Watch Together' if self.state['stream_mode'] == 'watch' else 'RTMP'), b'mode')],
            [Button.inline('⚙️ Settings', b'settings'), Button.inline('❓ Help', b'help')],
        ]

    def settings_buttons(self):
        accounts,groups=account_settings.profile_counts(self)
        return [
            [Button.inline(f'👤 Accounts: {accounts}/3', b'accounts'), Button.inline(f'👥 Groups: {groups}/5', b'groups')],
            [Button.inline('➕ Add StringSession', b'session'), Button.inline('➕ Add Group', b'group')],
            [Button.inline('🔎 Check Setup', b'check'), Button.inline('🔊 Audio Track', b'audio')],
            [Button.inline('🎛 Stream Mode', b'mode'), Button.inline('📺 Watch: ' + ('Original' if (self.state.get('last') or {}).get('unified') else self.state['watch_quality']), b'quality')],
            [Button.inline('🔐 Disconnect Account', b'disconnect'), Button.inline('🗑 Delete Video', b'delete')],
            [Button.inline('🛡 Control Admins', b'adm:home')],
            [Button.inline('🏠 Main Menu', b'home')],
        ]

    async def send(self, text, buttons=None):
        menu = MENU_CONTEXT.get()
        if menu and menu['task'] is asyncio.current_task():
            rows = [list(row) for row in (buttons if buttons is not None else self.buttons())]
            if menu['back']:
                rows.append([Button.inline('⬅️ Back / ආපසු', b'nav_back')])
            try:
                await menu['message'].edit(text, buttons=rows, parse_mode='html')
                return menu['message']
            except errors.MessageNotModifiedError:
                return menu['message']
            except (errors.MessageIdInvalidError, errors.MessageAuthorRequiredError):
                # An old/deleted message can no longer host navigation.
                pass
        return await self.bot.send_message(self.state['owner'], text, buttons=buttons or self.buttons(), parse_mode='html')

    async def edit(self, message, text, buttons=None):
        try:
            await message.edit(text, buttons=buttons or self.buttons(), parse_mode='html')
        except errors.MessageNotModifiedError:
            pass
        except errors.FloodWaitError as exc:
            self.last_edit = time.monotonic() + exc.seconds
        except errors.RPCError as exc:
            LOG.warning('Message update failed: %s', type(exc).__name__)

    async def panel(self, text, force=False):
        self.progress = text
        if not self.status_message:
            return
        if not force and time.monotonic() - self.last_edit < 5:
            return
        self.last_edit = time.monotonic()
        if self.stream_info and self.playback_id:
            import group_controls
            try:await asyncio.wait_for(group_controls.update(self),5)
            except Exception as exc:LOG.warning('Live panel update deferred: %s',type(exc).__name__)
            return
        rows = [[Button.inline('🔊 Audio Track', b'audio')]] if self.stream_info and not self.stream_info.get('direct') else []
        from playback_controls import buttons as playback_buttons
        rows += playback_buttons(self)
        if self.playback_paused:text='⏸ <b>PAUSED</b>\n'+text
        await self.edit(self.status_message, text, rows + [[Button.inline('⏹ Stop / Cancel', b'stop'),
                                                   Button.inline('📊 Refresh', b'status')]])

    async def home(self):
        account = esc(self.state.get('account') or 'Not connected / සම්බන්ධ කර නැහැ')
        group = esc(self.state.get('group_title') or 'Not selected / තෝරා නැහැ')
        await self.send(f'🎥 <b>STREAM STUDIO</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                        f'👤 Account: {account}\n👥 Group: {group}\n'
                        '🎬 Stream: replaces the current group call\n'
                        f'🎛 Mode: {"Watch Together" if self.state["stream_mode"] == "watch" else "RTMP"}\n'
                        f'💾 Free disk: {size(shutil.disk_usage(DOWNLOADS).free)}\n\n'
                        f'📚 Library: {len(self.state["videos"])}/{MAX_VIDEOS}\n'
                        f'🔌 Colab: {"CONNECTED · T4" if self.gpu.ready else "Connect before forwarding"}\n\n'
                        'Connect Colab → Forward video → Subtitle / Skip → Library → Stream\n\n'
                        'මුලින් <b>Settings → StringSession → Group</b> සකස් කරන්න.')

    async def connect_user(self):
        if self.user and self.user.is_connected():
            return self.user
        session = self.state.get('session')
        if not session:
            raise UserError('👤 Settings → Set StringSession හරහා account එක සම්බන්ධ කරන්න.')
        client = TelegramClient(StringSession(session), API_ID, API_HASH,
                                receive_updates=False, entity_cache_limit=100,
                                flood_sleep_threshold=15,connection_retries=10,retry_delay=3,auto_reconnect=True)
        try:
            await asyncio.wait_for(client.connect(), 25)
            if not await asyncio.wait_for(client.is_user_authorized(), 25):
                raise UserError('Session එක අවලංගුයි. Settings වලින් අලුත් Telethon StringSession එකක් දෙන්න.')
        except BaseException:
            await client.disconnect()
            raise
        self.user = client
        return client

    async def resolve_group(self, reference=None, *, client=None):
        client = client if client is not None else await self.connect_user()
        reference = reference if reference is not None else self.state.get('group')
        if not reference:
            raise UserError('👥 Settings → Set Group හරහා Group ID එක දෙන්න.')
        invitation=None
        if isinstance(reference,str):
            match=re.match(r'^(?:https?://)?(?:t\.me|telegram\.me)/(?:joinchat/|\+)([^/?#]+)',reference.strip(),re.I)
            invitation=match.group(1) if match else None
        if invitation:
            try:
                checked=await client(functions.messages.CheckChatInviteRequest(invitation))
                if isinstance(checked,types.ChatInviteAlready): entity=checked.chat
                else:
                    joined=await client(functions.messages.ImportChatInviteRequest(invitation))
                    entity=next((chat for chat in joined.chats if isinstance(chat,(types.Chat,types.Channel))),None)
                if entity is None: raise UserError('The invite link did not provide a group.')
            except errors.RPCError as exc:
                raise UserError('The invite link cannot be used; check whether it is valid and not revoked.') from exc
        else:
            try:
                entity = await client.get_entity(reference)
            except (ValueError, errors.PeerIdInvalidError):
            # A StringSession does not contain an entity/access-hash cache.
                entity = None
                async for dialog in client.iter_dialogs():
                    if utils.get_peer_id(dialog.entity) == reference:
                        entity = dialog.entity
                        break
                if entity is None: raise UserError('Group not found. Send a private invite link or check membership.')
        if not isinstance(entity, (types.Chat, types.Channel)):
            raise UserError('User ID එකක් වෙනුවට group ID එකක් දෙන්න.')
        rights = await client.get_permissions(entity, 'me')
        participant = getattr(rights, 'participant', None)
        admin = getattr(rights, 'is_creator', False) or (
            getattr(rights, 'is_admin', False) and (
                isinstance(participant, types.ChatParticipantAdmin) or
                getattr(getattr(participant, 'admin_rights', None), 'manage_call', False)))
        if not admin:
            raise UserError('මේ account එකට group එකේ Manage Video Chats admin අවසරය දෙන්න.')
        return client, entity

    async def existing_call(self, client, entity):
        if isinstance(entity, types.Channel):
            full = await client(functions.channels.GetFullChannelRequest(entity))
        else:
            full = await client(functions.messages.GetFullChatRequest(entity.id))
        reference = getattr(full.full_chat, 'call', None)
        if not reference:
            return None
        try:
            detail = await client(functions.phone.GetGroupCallRequest(reference, limit=1))
        except (errors.GroupcallInvalidError, errors.GroupcallAlreadyDiscardedError):
            return None
        return None if isinstance(detail.call, types.GroupCallDiscarded) else reference

    async def prepare_stream_slot(self, client, entity):
        """Owner-authorized replacement of every existing group call."""
        for attempt in range(3):
            reference = await self.existing_call(client, entity)
            if not reference:
                return
            try:
                await client(functions.phone.DiscardGroupCallRequest(reference))
            except (errors.GroupcallInvalidError, errors.GroupcallAlreadyDiscardedError):
                pass
            await asyncio.sleep(.2)
        if await self.existing_call(client, entity):
            raise UserError('Telegram call එක අවසන් වීම තහවුරු කළ නොහැකියි. නැවත Stream ඔබන්න.')

    async def prepare_rtmp_slot(self, client, entity):
        await self.prepare_stream_slot(client, entity)

    async def end_owned_call(self):
        if not self.call:
            return
        if self.call.get('mode') == 'watch':
            # The publisher leaves; participants keep their ongoing conversation.
            self.call = None
            self.state['owned_call'] = None
            self.persist()
            return
        client = await self.connect_user()
        call = types.InputGroupCall(int(self.call['id']), int(self.call['access_hash']))
        try:
            await client(functions.phone.DiscardGroupCallRequest(call))
        except (errors.GroupcallInvalidError, errors.GroupcallAlreadyDiscardedError):
            pass
        self.call = None
        self.state['owned_call'] = None
        self.persist()

    async def create_owned_call(self, client, entity, title, *, rtmp=True):
        # Record the call even if Stop arrives while Telegram is creating it.
        async def create():
            updates = await client(functions.phone.CreateGroupCallRequest(
                peer=entity, random_id=secrets.randbelow(2**31 - 1), title=title, rtmp_stream=True if rtmp else None))
            created = next((u.call for u in updates.updates if isinstance(u, types.UpdateGroupCall)
                            and isinstance(u.call, types.GroupCall)), None)
            if not created:
                raise UserError('Telegram එකෙන් Video Chat විස්තර ලැබුණේ නැහැ. Group එක පරීක්ෂා කරන්න.')
            self.call = {'id': created.id, 'access_hash': created.access_hash}
            if not rtmp:
                self.call['mode'] = 'watch'
            self.state['owned_call'] = self.call
            self.persist()
        task = asyncio.create_task(create())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def report_error(self, exc):
        if isinstance(exc, (UserError, GpuError, WatchError, CacheError)):
            message = str(exc)
        elif isinstance(exc, errors.FloodWaitError):
            message = f'Telegram rate limit. තත්පර {exc.seconds}කට පසු නැවත උත්සාහ කරන්න.'
        elif isinstance(exc, errors.RPCError):
            message = f'Telegram request failed: <code>{type(exc).__name__}</code>. Settings → Check Setup බලන්න.'
        elif isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
            message = 'Connection timeout. Internet / Telegram connection පරීක්ෂා කර නැවත උත්සාහ කරන්න.'
        else:
            message = f'වැඩේ අවසන් කරන්න බැරි වුණා: <code>{type(exc).__name__}</code>. නැවත උත්සාහ කරන්න.'
        LOG.warning('Operation failed: %s', type(exc).__name__)
        try:await asyncio.wait_for(self.send('⚠️ <b>Action needed</b>\n\n' + message),8)
        except Exception as ui_error:LOG.warning('Error notification deferred: %s',type(ui_error).__name__)

    async def handle_message(self, event):
        import database_export
        if await database_export.message(self,event):return
        import group_controls
        try:
            if await group_controls.message(self,event):return
        except Exception as exc:
            if event.is_private and event.sender_id==self.state.get('owner'):await self.report_error(exc)
            return
        if not event.is_private:
            return
        text = (event.raw_text or '').strip()
        if not self.state.get('owner'):
            parts = text.split(maxsplit=1)
            if len(parts) == 2 and parts[0].split('@')[0] == '/start' and hmac.compare_digest(parts[1].encode(), PAIRING_CODE.encode()):
                self.state['owner'] = event.sender_id
                self.persist()
                with contextlib.suppress(errors.RPCError):
                    await event.delete()
                await self.send('🔐 <b>Owner paired successfully</b>\nමේ bot එක දැන් ඔයාට විතරයි.\nSettings හරහා account එක සහ group එක සකස් කරන්න.')
            else:
                await event.respond('🔒 Private bot. VPS setup එකෙන් ලබාදුන් secure setup link එක භාවිත කරන්න.')
            return
        if event.sender_id != self.state['owner']:
            await event.respond('🔒 මේක private streaming bot එකක්.')
            return
        try:
            command = text.split(maxsplit=1)[0].split('@')[0].lower() if text else ''
            if command == '/direct_video':
                self.pending = None
                await direct_video.prompt(self)
            elif command in ('/cancel', '/start', '/menu'):
                self.direct_input = None
                self.pending = None
                await self.home()
            elif command == '/stop':
                await self.stop()
            elif command == '/status':
                await self.status()
            elif self.pending:
                kind, expires = self.pending
                self.pending = None
                if time.monotonic() > expires:
                    if kind == 'session':
                        with contextlib.suppress(errors.RPCError):
                            await event.delete()
                    raise UserError('Setup කාලය ඉවරයි. Settings වලින් නැවත තෝරන්න.')
                if kind == 'session':
                    with contextlib.suppress(errors.RPCError):
                        await event.delete()
                    try:
                        await self.set_session(text)
                    except Exception:
                        self.pending = (kind, expires)
                        raise
                elif kind == 'group':
                    try:
                        await self.set_group(text)
                    except Exception:
                        self.pending = (kind, expires)
                        raise
            elif event.message.document and self.direct_input:
                await direct_video.accept(self, event.message)
            elif event.message.document:
                filename = getattr(event.message.file, 'name', '') or ''
                if Path(filename).suffix.lower() in ('.srt', '.ass'):
                    await self.gpu.choose_subtitle(event.message)
                else:
                    await self.accept_video(event.message)
            else:
                await self.home()
        except Exception as exc:
            await self.report_error(exc)

    async def set_session(self, text):
        await account_settings.set_session(self, text)

    async def set_group(self, text):
        await account_settings.set_group(self, text)

    async def callback(self, event):
        import database_export
        if await database_export.callback(self,event):return
        import group_controls
        if await group_controls.callback(self,event):return
        if event.sender_id != self.state.get('owner') or not event.is_private:
            await event.answer('Private owner controls only.', alert=True)
            return
        action = event.data.decode()
        # Clicking another control exits any outstanding credential/group input.
        # Session/group controls below open a fresh, explicit input state.
        self.pending = None
        self.admin_input = None
        self.admin_message = None
        views = {'encode', 'home', 'library', 'play', 'settings', 'accounts', 'groups', 'check', 'mode', 'quality',
                 'audio', 'upload', 'gpu', 'direct_mode_rtmp', 'direct_mode_watch', 'status', 'disconnect', 'help', 'session', 'group', 'delete', 'confirm_delete'}
        is_view = action in views or action.startswith(('movie:', 'erase:', 'audio_view:'))
        inline = is_view or action.startswith(('mode_', 'quality_', 'eraseyes:', 'audio_pick:', 'encode_', 'account_pick:', 'group_pick:')) or action in ('nav_back', 'confirm_disconnect', 'account_remove', 'group_remove', 'auto', 'audio')
        if not inline:
            return await self._callback_action(event)
        message = await event.get_message()
        if message is None:
            return await self._callback_action(event)
        key = (event.chat_id, message.id)
        nav = self.navigation.setdefault(key, {'view': 'home', 'history': []})
        if len(self.navigation) > 128:
            del self.navigation[next(iter(self.navigation))]
        if action == 'nav_back':
            action = nav['history'].pop() if nav['history'] else 'home'
            nav['view'] = action
        elif action == 'home':
            nav.update(view='home', history=[])
        elif action.startswith('eraseyes:'):
            nav.update(view='library', history=['home'])
        elif is_view and action != nav['view']:
            # Explicit Library/Menu buttons also unwind an existing parent.
            if action in nav['history']:
                index = nav['history'].index(action)
                nav['history'] = nav['history'][:index]
            else:
                nav['history'] = (nav['history'] + [nav['view']])[-16:]
            nav['view'] = action
        token = MENU_CONTEXT.set({'message': message, 'task': asyncio.current_task(), 'back': bool(nav['history'])})
        try:
            await self._callback_action(RoutedCallback(event, action.encode()))
        finally:
            MENU_CONTEXT.reset(token)

    async def _callback_action(self, event):
        if event.sender_id != self.state.get('owner') or not event.is_private:
            await event.answer('Private owner controls only.', alert=True)
            return
        await event.answer()
        action = event.data.decode()
        try:
            if action in ('direct_mode_rtmp', 'direct_mode_watch'):
                await direct_video.prompt(self)
            elif action.startswith('direct_stream:'):
                _, mode, identifier = action.split(':',2)
                await direct_video.launch(self, identifier, mode)
            elif action in ('library', 'play'):
                await self.library_menu()
            elif action.startswith('movie:'):
                await self.movie_menu(action.split(':', 1)[1])
            elif action.startswith('stream:'):
                async with self.accept_lock:
                    video = find(self.state, action.split(':', 1)[1])
                    if not video or not self.video_path(video).is_file():
                        raise UserError('වීඩියෝව හමු වුණේ නැහැ. Library එක නැවත විවෘත කරන්න.')
                    await self.replace_current_stream()
                    self.state['last'] = video
                    self.state['audio'] = video.get('default_audio', 0)
                    if video.get('watch_hd'):
                        self.state['watch_quality'] = '720p'
                    elif self.state['stream_mode'] == 'watch':
                        self.state['stream_mode'] = 'rtmp'
                    self.persist()
                    self.stop_requested = False
                    self.status_message = await self.send('🎬 Preparing stream…')
                    self.job = asyncio.create_task(self.run_job(None, video))
            elif action.startswith('erase:'):
                video = find(self.state, action.split(':', 1)[1])
                if not video:
                    raise UserError('මේ වීඩියෝව library එකේ නැහැ.')
                await self.send('🗑 <b>DELETE THIS VIDEO?</b>\n' + esc(video['name']) +
                                '\n\nVPS එකේ මේ video එක සහ HD cache එක මැකේ.',
                                [[Button.inline('🗑 Delete permanently', ('eraseyes:' + video['id']).encode())],
                                 [Button.inline('↩ Library', b'library')]])
            elif action.startswith('eraseyes:'):
                async with self.accept_lock:
                    if self.busy:
                        raise UserError('මැකීමට පෙර දැනට ක්‍රියාත්මක වැඩේ Stop කරන්න.')
                    identifier = action.split(':', 1)[1]
                    video = find(self.state, identifier)
                    if not video:
                        raise UserError('මේ වීඩියෝව දැනටමත් ඉවත් කර ඇත.')
                    if self.export_task and not self.export_task.done() and self.export_video_id==identifier:
                        raise UserError('Telegram upload එක අවසන් කරන්න හෝ cancel කරන්න; upload වන video එක delete කළ නොහැකියි.')
                    from library_store import delete
                    delete(self,video)
                await self.send('✅ Video එක සහ HD cache එක VPS එකෙන් ඉවත් කළා.')
                await self.library_menu()
            elif action.startswith('subskip:'):
                await self.gpu.choose_subtitle(identifier=action.split(':', 1)[1])
            elif action.startswith('studio_cancel:'):
                job=(self.gpu.active or {}).get('job')
                if not job or job['id']!=action.split(':',1)[1]:raise UserError('This preparation panel has expired.')
                await self.gpu.cancel()
                if self.preparation_task:await asyncio.gather(self.preparation_task,return_exceptions=True)
            elif action == 'home':
                self.direct_input = None
                self.pending = None
                await self.home()
            elif action == 'settings':
                self.pending = None
                await self.send('⚙️ <b>SETTINGS</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                                f'🔐 Bot owner: <code>{self.state["owner"]}</code>\n'
                                f'👤 Streaming account: {esc(self.state.get("account") or "Not connected")}\n'
                                f'👥 Group: {esc(self.state.get("group_title") or "Not selected")}\n'
                                f'Group ID: <code>{self.state.get("group") or "—"}</code>\n\n'
                                f'Audio input: track {self.state["audio"] + 1}\nStream: select from Library\n'
                                '🔐 Owner-only • Encrypted account storage', self.settings_buttons())
            elif action == 'accounts':
                await account_settings.accounts_menu(self)
            elif action == 'groups':
                await account_settings.groups_menu(self)
            elif action.startswith('account_pick:'):
                await account_settings.select_session(self,action.split(':',1)[1])
            elif action.startswith('group_pick:'):
                await account_settings.select_group(self,action.split(':',1)[1])
            elif action == 'account_remove':
                await account_settings.remove_active_account(self)
            elif action == 'group_remove':
                await account_settings.remove_active_group(self)
            elif action in ('session', 'group'):
                if self.busy or self.call:
                    raise UserError('මුලින් stream එක Stop කරන්න.')
                self.pending = (action, time.monotonic() + 300)
                if action == 'session':
                    await self.send('👤 <b>Connect account</b>\n\nStream කරන user account එකේ <b>Telethon 1.x StringSession</b> එක ඊළඟ message එකෙන් එවන්න.\n'
                                    'එය validate කර encrypted ලෙස VPS එකේ තබනවා. Bot owner වෙනස් වෙන්නේ නැහැ.\n'
                                    'Telegram bot chats end-to-end encrypted නැහැ; VPS SSH හරහා import කිරීමත් README එකේ ඇත.\n'
                                    '<b>Login code / 2FA password මෙතන එවන්න එපා.</b>\n\n'
                                    'කාලය: මිනිත්තු 5 • අවලංගු කරන්න /cancel', [[Button.inline('Cancel', b'home')]])
                else:
                    await self.send('👥 <b>Select group</b>\n\nGroup ID එක (-100...) හෝ @groupusername එවන්න.\n'
                                    'Account එකට <b>Manage Video Chats</b> admin අවසරය අවශ්‍යයි.\n\n/cancel', [[Button.inline('Cancel', b'home')]])
            elif action == 'check':
                await self.resolve_group()
                await self.send('✅ <b>Setup check passed</b>\nAccount connected • Group found • Video Chat permission OK\n\nවීඩියෝවක් forward කරලා ආරම්භ කරන්න.')
            elif action == 'auto':
                await self.send('📚 අලුත් flow එකේ Library එකෙන් වීඩියෝව තෝරා Stream කරන්න.')
            elif action == 'encode':
                import encode_profiles
                await encode_profiles.menu(self)
            elif action in ('encode_high', 'encode_normal', 'encode_low', 'encode_same_size'):
                import encode_profiles
                await encode_profiles.select(self, action.removeprefix('encode_'))
            elif action == 'mode':
                await self.send('🎛 <b>STREAM MODE</b>\n\n'
                                '📡 <b>RTMP</b>: original H.264 quality, අඩු VPS බර. බලන අයට microphones භාවිත කළ නොහැකියි.\n\n'
                                '🗣 <b>Watch Together</b>: සාමාන්‍ය Video Chat එකේ screen share + video audio. '
                                'අනෙක් අයට Unmute කර කතා කරන්න පුළුවන්. HD cache සකස් කළ වීඩියෝවලට 720p/30 fps; '
                                'නැත්නම් 360p/15 fps හෝ 180p/10 fps.\n\n'
                                'Mode එක තෝරලා 🎬 Stream ඔබන්න.',
                                [[Button.inline('📡 RTMP', b'mode_rtmp'), Button.inline('🗣 Watch Together', b'mode_watch')],
                                 [Button.inline('🏠 Menu', b'home')]])
            elif action in ('mode_rtmp', 'mode_watch'):
                if self.busy and self.phase not in ('checking', 'connecting', 'streaming', 'joining_video_chat', 'watch_together', 'watch_together_hd', 'watch_waiting'):
                    raise UserError('Colab processing අවසන් වූ පසු Mode වෙනස් කරන්න.')
                self.state['stream_mode'] = 'watch' if action == 'mode_watch' else 'rtmp'
                self.persist()
                await self.send('✅ Mode: <b>' + ('Watch Together' if action == 'mode_watch' else 'RTMP') +
                                '</b>\nදැන් 🎬 Stream ඔබන්න. සුරැකි video එකම භාවිත වෙනවා.')
            elif action == 'quality':
                selected_video=self.state.get('last') or {}
                if selected_video.get('unified'):
                    await self.send(f'📺 <b>WATCH TOGETHER</b>\nOriginal resolution: {selected_video.get("width",1280)}×{selected_video.get("height",720)} · 30 fps\nResolution එක Colab එකේදීත් stream කරන විටත් රැකේ.',[[Button.inline('↩ Library',b'library')],[Button.inline('🏠 Menu',b'home')]])
                    return
                cached = bool((self.state.get('last') or {}).get('watch_hd'))
                await self.send('📺 <b>WATCH TOGETHER QUALITY</b>\n\n'
                                '720p / 30 fps: ' + ('HD cache සූදානම් ✅' if cached else 'මුලින් Colab Prepare → Watch 720p කරන්න') +
                                '\n360p / 15 fps සහ 180p / 10 fps තේරීම් ද තියෙනවා.',
                                [[Button.inline('🎞 720p / 30 fps', b'quality_720p')],
                                 [Button.inline('360p / 15 fps', b'quality_360p'), Button.inline('180p / 10 fps', b'quality_180p')],
                                 [Button.inline('🎞 Colab Prepare', b'gpu'), Button.inline('🏠 Menu', b'home')]])
            elif action in ('quality_720p', 'quality_360p', 'quality_180p'):
                if self.busy:
                    raise UserError('Quality වෙනස් කිරීමට මුලින් Stop කරන්න.')
                selected = action.split('_', 1)[1]
                if selected == '720p' and not (self.state.get('last') or {}).get('watch_hd'):
                    raise UserError('මුලින් Colab Prepare → Watch 720p හරහා මේ video එකේ HD cache සකස් කරන්න.')
                self.state['watch_quality'] = selected
                self.persist()
                await self.send('📺 Watch Together quality: <b>' + self.state['watch_quality'] +
                                '</b>\nVPS එකට බර වැඩි නම් 180p භාවිත කරන්න.', self.settings_buttons())
            elif action.startswith('pb:'):
                import playback_controls
                _, token, control=action.split(':')
                await playback_controls.callback(self,token,control)
            elif action == 'audio' or action.startswith('audio_view:'):
                if action.startswith('audio_view:') and not self.busy:
                    self.state['last'] = find(self.state, action.split(':')[1])
                import audio_controls
                await audio_controls.menu(self)
            elif action.startswith('audio_pick:'):
                import audio_controls
                parts=action.split(':');identifier,track=parts[1:3]
                await audio_controls.select(self,identifier,int(track),parts[3] if len(parts)>3 else None)
            elif action == 'upload':
                self.direct_input = None
                await self.send('📥 <b>ADD TO LIBRARY</b>\n\n'
                                '① 🔌 Connect Colab → T4 → cell Run කරන්න.\n'
                                '② 🟢 CONNECTED ලැබුණු පසු video එක forward කරන්න.\n'
                                '③ Download එක ස්වයංක්‍රීයව ආරම්භ වේ.\n'
                                '④ Download අවසන් වූ පසු subtitle file එවන්න හෝ Skip කරන්න.\n'
                                '⑤ Prepared video එක VPS library එකට සුරැකේ.\n\n'
                                f'📚 {len(self.state["videos"])}/{MAX_VIDEOS} · Original video downloads directly to Colab.')
            elif action == 'gpu':
                self.direct_input = None
                await self.send('🔌 <b>COLAB CONNECTION</b>\n\n'
                                'වීඩියෝව forward කිරීමට පෙර සම්බන්ධ කරන්න.\n'
                                '🎞 Watch + RTMP: මුල් resolution සහ FPS රැකේ.\n'
                                '📦 තනි MKV: shared H.264 video + AAC සහ Opus audio tracks.\n\n'
                                'Session එකක් අතින් Run කරන්න: වීඩියෝ 10ක් දක්වා, idle මිනිත්තු 15යි, උපරිම පැය 3යි.\n'
                                'ගැළපෙන H.264 + subtitle Skip: video copy. අනෙක් ඒවා T4 encode. CPU VP8 encode එකක් නැහැ.',
                                [[Button.inline('🎞 Watch + RTMP · Original resolution', b'gpu_watch_hd')],
                                 [Button.inline('🏠 Menu', b'home')]])
            elif action in ('gpu_h264', 'gpu_watch_hd'):
                async with self.accept_lock:
                    self.pending = None
                    await self.gpu.offer('both')
            elif action == 'stop':
                await self.stop()
            elif action == 'status':
                import group_controls
                if group_controls.active(self):await group_controls.status(self,event)
                else:await self.status()
            elif action == 'disconnect':
                await self.send('🔐 VPS එකෙන් account session එක ඉවත් කරන්නද?\nTelegram account එක delete වෙන්නේ නැහැ.',
                                [[Button.inline('Disconnect', b'confirm_disconnect'), Button.inline('Cancel', b'home')]])
            elif action == 'confirm_disconnect':
                await account_settings.remove_active_account(self)
            elif action == 'delete':
                await self.library_menu()
            elif action == 'confirm_delete':
                await self.library_menu()
            elif action == 'help':
                await self.send('❓ <b>QUICK GUIDE</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                                '⚙️ Settings → StringSession → Group\n🔌 Connect Colab → T4 → Run cell\n'
                                '📥 Forward → Subtitle / Skip → Library → Ready for next video\n'
                                f'📚 Library: වීඩියෝ {MAX_VIDEOS}න් එකක් තෝරා Stream හෝ Delete කරන්න\n⏹ Stop: processing / stream අවසන් කරන්න\n'
                                '📊 Status: progress සහ server ඉඩ බලන්න\n\n'
                                '<b>1 GB VPS mode</b>\nH.264 video copy + AAC audio.\n'
                                'H.265 / AV1 වැනි files සඳහා ⚡ GPU Encode ඔබා Colab cell එක අතින් Run කරන්න.\n'
                                'Optional Sinhala/English .srt/.ass burn-in encoding අතරම සිදුවේ.\n'
                                'Audio track එක Settings වලින් තෝරන්න.\n'
                                'Stream ඔබන විට දැනට ඇති ඕනෑම group call එක අවසන් කර තෝරාගත් stream එක අරඹයි.\n'
                                'Download restart වුණොත් file එක මුල සිට නැවත forward කරන්න.\n\n'
                                '/menu · /status · /stop · /cancel')
        except Exception as exc:
            await self.report_error(exc)

    def video_path(self, info):
        # Never use Telegram filenames as filesystem paths.
        path = (DOWNLOADS / info['file']).resolve()
        if path.parent != DOWNLOADS.resolve():
            raise UserError('Invalid stored video path.')
        return path

    async def library_menu(self):
        videos = self.state['videos']
        rows = [[Button.inline(entry_label(index,video), ('movie:' + video['id']).encode())]
                for index, video in enumerate(videos)]
        rows += [[Button.inline('📥 Add video', b'upload'), Button.inline('🔌 Connect Colab', b'gpu')],
                 [Button.inline('🏠 Menu', b'home')]]
        await self.send(f'📚 <b>VIDEO LIBRARY · {len(videos)}/{MAX_VIDEOS}</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                        'වීඩියෝවක් තෝරලා Stream හෝ Delete කරන්න.\n'
                        'වීඩියෝ manual delete කරන තුරු VPS එකේ සුරැකේ.\n'
                        f'💾 Free: {size(shutil.disk_usage(DOWNLOADS).free)}', rows)

    async def movie_menu(self, identifier):
        video = find(self.state, identifier)
        if not video:
            raise UserError('මේ වීඩියෝව library එකේ නැහැ. Library එක නැවත විවෘත කරන්න.')
        if video.get('direct'):
            return await direct_video.menu(self, video)
        duration = video.get('duration') or (video.get('watch_hd') or {}).get('duration', 0)
        await self.send('🎞 <b>' + esc(video['name']) + '</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                        f'⏱ {clock(duration)} · 💾 {size(video["size"])} ({"MKV" if video.get("unified") else "MP4"})\n'
                        '📡 RTMP: H.264 + AAC\n'
                        + (f'🗣 Watch Together: {video.get("width",1280)}×{video.get("height",720)} / {video.get("fps","30")} fps ✅\n' if video.get('watch_hd') else '🗣 Watch HD cache: නැහැ\n') +
                        ('💬 Subtitles: burned in\n' if video.get('subtitle_burned') else '💬 Subtitles: none\n') +
                        f'🎛 Mode: {"Watch Together" if self.state["stream_mode"] == "watch" else "RTMP"}\n'
                        '🔁 Stream ඔබන විට තිබෙන group call එක අවසන් කරයි.',
                        [[Button.inline('🔁 Replace call & Stream', ('stream:' + identifier).encode())],
                         [Button.inline('🔊 Audio Track', ('audio_view:' + identifier).encode())],
                         [Button.inline('🗑 Delete', ('erase:' + identifier).encode()), Button.inline('🎛 Mode', b'mode')],
                         [Button.inline('↩ Library', b'library')]])

    def remove_video(self, info):
        remove_cache(self.video_path(info).parent, info.get('watch_hd'))
        self.video_path(info).unlink(missing_ok=True)
        if info.get('original'):
            self.video_path({'file': info['original']}).unlink(missing_ok=True)

    async def run_gpu(self, video):
        try:
            encoded = await self.gpu.encode(video)
            if video.get('_gpu_kind') == 'watch_hd':
                await self.send('✅ <b>WATCH HD READY</b>\n720p / 30 fps cache එක VPS එකේ සුරැකුණා.\n'
                                'Live stream එක VPS එකෙන්ම යනවා. Mode: Watch Together • Quality: 720p')
            else:
                await self.send('✅ <b>GPU ENCODE COMPLETE</b>\nH.264 + AAC video එක VPS එකේ සුරැකුණා.\n'
                                'Original video එකත් තවම තියෙනවා.\n🔊 තෝරාගත් audio එක output track 1 ලෙස තියෙනවා.')
            if self.state['auto'] and self.state.get('session') and self.state.get('group'):
                await self.run_job(None, encoded)
            else:
                await self.send('🎬 දැන් Stream ඔබා ආරම්භ කරන්න.')
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            await self.report_error(exc)
        finally:
            self.phase = 'idle'

    async def accept_video(self, message):
        async with self.accept_lock:
            if self.busy and not self.stream_info:raise UserError('Direct download / stream setup එක අවසන් වූ පසු Colab video එක එවන්න.')
            if self.preparation_task and not self.preparation_task.done():
                raise UserError('A Colab video is already processing. Finish or cancel that preparation first.')
            if len(self.state['videos']) >= MAX_VIDEOS:
                raise UserError(f'Library එක පිරී ඇත ({MAX_VIDEOS}/{MAX_VIDEOS}). Library → වීඩියෝවක් → Delete කරන්න.')
            doc = message.document
            name = next((a.file_name for a in doc.attributes if isinstance(a, types.DocumentAttributeFilename)), 'video.mkv')
            extension = Path(name).suffix.lower()
            if not (doc.mime_type or '').startswith('video/') and extension not in ('.mkv', '.mp4', '.mov', '.webm', '.avi', '.ts', '.m4v'):
                raise UserError('වීඩියෝ file එකක් පමණක් forward කරන්න.')
            job = await self.gpu.submit(message, name)
            self.pending = None
            try:
                job['message'] = await asyncio.wait_for(self.send('📥 <b>COLAB DOWNLOAD STARTING</b>\n' + esc(name),
                    [[Button.inline('⏹ Cancel preparation',('studio_cancel:'+job['id']).encode())]]),8)
            except Exception as exc:LOG.warning('Preparation notification deferred: %s',type(exc).__name__)
            self.preparation_task = asyncio.create_task(self.run_studio(job))

    async def run_studio(self, job):
        try:
            video = await self.gpu.await_result(job)
            await self.gpu.edit_progress(job,'✅ <b>LIBRARY READY</b>\n' + esc(video['name']) +
                             f'\n\n📚 {len(self.state["videos"])}/{MAX_VIDEOS} · ' + ('🟢 Ready for next video' if self.gpu.ready else 'Session complete'))
            await self.send('✅ <b>PREPARATION COMPLETE</b>\n' + esc(video['name']) +
                            '\nTelegram → Colab → VPS ✅\n📚 Library එකෙන් වීඩියෝව තෝරා Stream කරන්න.\n' +
                            ('🟢 <b>READY FOR NEXT VIDEO</b>\nඊළඟ වීඩියෝව forward කරන්න. අලුත් script එකක් අවශ්‍ය නැහැ.' if self.gpu.ready else 'Colab session එක අවසන්.'))
            await self.movie_menu(video['id'])
        except asyncio.CancelledError:
            if not job.get('committed'):await self.gpu.edit_progress(job,'⏹ <b>PREPARATION CANCELLED</b>\nIncomplete temporary files removed. Live streaming continues unchanged.')
        except Exception as exc:
            if job.get('committed'):
                LOG.warning('Completed preparation notification deferred: %s',type(exc).__name__)
                return
            from studio_bridge import StudioCancelled
            if isinstance(exc,StudioCancelled):
                await self.gpu.edit_progress(job,'⏹ <b>PREPARATION CANCELLED</b>\nIncomplete temporary files removed. Live streaming continues unchanged.')
            else:
                await self.gpu.edit_progress(job,'⚠️ <b>PREPARATION FAILED</b>\n'+esc(str(exc)))

    async def probe(self, path):
        proc = await asyncio.create_subprocess_exec('ffprobe', '-v', 'error', '-show_streams', '-show_format',
                                                    '-of', 'json', str(path), stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), 30)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        if proc.returncode:
            raise UserError('වීඩියෝ file එක කියවන්න බැහැ. වෙනත් file එකක් උත්සාහ කරන්න.')
        result = json.loads(output)
        video = next((s for s in result['streams'] if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')), None)
        audio = [s for s in result['streams'] if s['codec_type'] == 'audio']
        if any(s.get('codec_name') == 'aac' for s in audio):
            audio = [s for s in audio if s.get('codec_name') == 'aac']
        if not video or video['codec_name'] != 'h264' or video.get('pix_fmt') not in ('yuv420p', 'yuvj420p'):
            codec = video.get('codec_name', 'unknown') if video else 'unknown'
            raise UserError(f'Video codec: <b>{esc(codec)}</b>. Stream කිරීමට H.264 8-bit අවශ්‍යයි.\n'
                            '⚡ <b>GPU Encode · Colab</b> හරහා මේ සුරැකි video එක convert කරන්න. නැවත download කරන්න ඕනේ නැහැ.')
        if self.state['audio'] >= len(audio):
            raise UserError(f'Audio track {self.state["audio"] + 1} නැහැ. Settings → Audio Track වෙනස් කරන්න.')
        duration = float(result.get('format', {}).get('duration', 0) or 0)
        self.stream_audios = audio
        return video, audio[self.state['audio']], duration

    async def run_job(self, message, info):
        path = self.video_path(info)
        partial = path.with_suffix(path.suffix + '.part')
        downloaded = message is None
        direct_tmp = None
        stream_mode = info.get('_direct_mode') or self.state.get('stream_mode')
        pause_watchdog=None
        try:
            if message is not None:
                self.phase = 'downloading'
                start = time.monotonic()

                async def progress(current, total):
                    elapsed = max(0.01, time.monotonic() - start)
                    rate = current / elapsed
                    eta = (total - current) / rate if rate else None
                    fraction = current / total if total else 0
                    await self.panel(f'📥 <b>DOWNLOADING</b>\n━━━━━━━━━━━━━━━━━━━━\n{esc(info["name"])}\n\n'
                                     f'<code>{bar(fraction)}</code> {fraction:.1%}\n'
                                     f'💾 {size(current)} / {size(total)}\n⚡ {size(rate)}/s\n'
                                     f'⏳ ETA {clock(eta)} • Elapsed {clock(elapsed)}')

                await download_video(self.bot, message, partial, progress)
                if not partial.exists() or partial.stat().st_size != info['size']:
                    raise UserError('Download එක සම්පූර්ණ නැහැ. නැවත forward කරන්න.')
                partial.replace(path)
                downloaded = True
                old = self.state.get('last')
                self.state['last'] = info
                self.persist()
                if old and old['file'] != info['file']:
                    self.remove_video(old)
                if not self.state['auto'] or not self.state.get('session') or not self.state.get('group'):
                    await self.panel('✅ <b>DOWNLOAD COMPLETE</b>\n' + esc(info['name']) +
                                     '\n\nSettings සම්පූර්ණ කර 🎬 Stream ඔබන්න.', force=True)
                    await self.send('🎬 Video ready. Stream ඔබා ආරම්භ කරන්න.')
                    return
            self.phase = 'checking'
            await self.panel('🔎 <b>Checking video and group…</b>\n' + esc(info['name']), force=True)
            if info.get('direct'):
                video, audio, duration, direct_tmp, direct_cache = await direct_video.prepare(self, info, stream_mode)
            elif stream_mode == 'watch' and self.state.get('watch_quality') == '720p':
                if not info.get('watch_hd'):
                    raise UserError('Colab Prepare → Watch 720p හරහා මේ video එක මුලින් සකස් කරන්න.')
                duration = info['watch_hd']['duration']
            else:
                video, audio, duration = await self.probe(path)
            self.watch_recovery_state=None
            self.watch_resume_expired=False
            self.watch_interruption=None
            self.pause_deadline=None
            self.pause_expired=False
            self.position=0
            self.watch_confirmed_position=0
            self.stream_info = info
            self.stream_group=self.state.get('group')
            self.active_stream_mode=stream_mode
            self.live_mirrors={}
            self.mirror_views={}
            self.stream_audio=self.state['audio']
            self.playback_id=secrets.token_hex(4)
            self.playback_paused=False
            self.stream_duration=duration
            from playback_lifecycle import watchdog
            pause_watchdog=asyncio.create_task(watchdog(self,asyncio.current_task(),self.playback_id))
            client, entity = await self.resolve_group()
            if self.call:
                await self.end_owned_call()
            await self.prepare_stream_slot(client, entity)
            if stream_mode == 'watch':
                if info.get('direct') and not info.get('unified'):
                    from direct_watch import publish_direct
                    await publish_direct(self, client, entity, {**info, '_direct_cache': direct_cache})
                    return
                await self.watch.publish(client, entity, info, duration)
                return
            credentials = await client(functions.phone.GetGroupCallStreamRtmpUrlRequest(entity, revoke=False))
            await self.create_owned_call(client, entity, '🎬 ' + info['name'][:90])
            destination = credentials.url.rstrip('/') + '/' + credentials.key
            from rtmp_player import publish
            await publish(self,info,entity,video,self.stream_audios or [audio],duration,destination,credentials.key)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            await self.report_error(exc)
        finally:
            if pause_watchdog:
                pause_watchdog.cancel();await asyncio.gather(pause_watchdog,return_exceptions=True)
            with contextlib.suppress(Exception):await self.terminate_ffmpeg()
            try:
                await asyncio.wait_for(self.end_owned_call(), 20)
            except Exception as exc:
                LOG.warning('Call cleanup pending: %s', type(exc).__name__)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.send('⚠️ Video sending නතර කළා. Telegram Video Chat එක අතින් අවසන් කරන්න; cleanup එක සම්පූර්ණ වුණේ නැහැ.'),8)
            if direct_tmp is not None:
                with contextlib.suppress(OSError):direct_tmp.cleanup()
            with contextlib.suppress(OSError):partial.unlink(missing_ok=True)
            if not downloaded:
                with contextlib.suppress(OSError):path.unlink(missing_ok=True)
            was_stream=bool(self.stream_info and self.playback_id)
            if was_stream:
                import group_controls
                try:await asyncio.wait_for(group_controls.update(self,ended=True),5)
                except Exception as exc:LOG.warning('Final live panel deferred: %s',type(exc).__name__)
            self.phase = 'idle'
            self.stream_info = None
            self.audio_switch = None
            self.playback_ctl=None
            self.playback_paused=False
            self.pause_deadline=None
            self.playback_id=None
            self.watch_recovery_state=None;self.watch_resume_future=None;self.watch_interruption=None
            self.active_stream_mode=None;self.stream_group=None
            self.stream_audios = []
            self.proc = None
            if self.status_message and not was_stream:
                with contextlib.suppress(Exception):
                    await self.edit(self.status_message,
                                    ('⏹ <b>Stopped</b>' if self.stop_requested else '🏁 <b>Task ended</b>') +
                                    '\n' + esc(info['name']) + '\n\n🎬 Stream හරහා සුරැකි video එක නැවත යවන්න පුළුවන්.' if downloaded else '⏹ Download ended. නැවත වීඩියෝව forward කරන්න.')

    async def terminate_ffmpeg(self):
        proc = self.proc
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGCONT)
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()

    async def replace_current_stream(self):
        if not self.busy:return
        coroutine_name=getattr(self.job.get_coro(),'__name__','')
        if not self.stream_info and coroutine_name!='run_job' and self.phase not in ('checking','connecting','streaming','joining_video_chat','watch_together','watch_together_hd','watch_waiting','direct_remux'):
            raise UserError('Colab processing task එකක් ක්‍රියාත්මකයි. එය අවසන් වූ පසු Stream කරන්න.')
        await self.cancel_live_job()
        await self.terminate_ffmpeg()
        self.playback_ctl=None;self.audio_switch=None;self.playback_id=None
        self.watch_recovery_state=None;self.pause_deadline=None;self.playback_paused=False

    async def cancel_live_job(self):
        if not self.busy:return
        previous=self.job;self.stop_requested=True
        previous.cancel()
        done,_=await asyncio.wait({previous},timeout=25)
        if not done:
            # Escalate a stuck sender/cleanup without ever leaving its job
            # alive to overwrite the new stream's shared state later.
            await self.terminate_ffmpeg();previous.cancel()
            done,_=await asyncio.wait({previous},timeout=8)
        if not done:raise UserError('Old stream cleanup is still blocked. Retry Stream in a moment.')
        await asyncio.gather(previous,return_exceptions=True)

    async def stop(self):
        async with self.stop_lock:
            self.stop_requested = True
            if self.busy:
                await self.cancel_live_job()
            elif self.call:
                await self.end_owned_call()
            await self.gpu.cancel()
            if self.call:
                raise UserError('Video sending නතර වුණා; Telegram Video Chat එක අවසන් කරන්න නැවත Stop ඔබන්න හෝ Telegram app එකෙන් අවසන් කරන්න.')
            if self.state.get('stream_mode') == 'watch':
                await self.send('⏹ <b>Video stopped</b>\nScreen share සහ movie audio නතර කළා. Group Video Chat එකේ කතාබහ දිගටම කරගෙන යන්න පුළුවන්.')
            else:
                await self.send('⏹ <b>Stopped</b>\nDownload / stream එක නතර කළා. Bot එක ආරම්භ කළ Video Chat එකත් අවසන් කළා.')

    async def status(self):
        from service_health import snapshot
        runtime=snapshot(self)
        free = size(shutil.disk_usage(DOWNLOADS).free)
        last = self.state.get('last')
        await self.send('📊 <b>STATUS</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                        f'Phase: <b>{esc(runtime["phase"].upper())}</b>\n💾 Disk free: {free}\n'
                        f'🎛 Mode: {"Watch Together" if self.state["stream_mode"] == "watch" else "RTMP"}\n'
                        f'👤 Account: {esc(self.state.get("account") or "Not connected")}\n'
                        f'👥 Group: {esc(self.state.get("group_title") or "Not selected")}\n'
                        f'📚 Library: {len(self.state["videos"])}/{MAX_VIDEOS}\n'
                        f'🔌 Colab: {"CONNECTED" if self.gpu.ready else "Processing" if (self.gpu.active or {}).get("job") else "Disconnected / waiting for connection"}\n'
                        f'🎬 Saved: {esc(last["name"] if last else "None")}\n\n' +
                        (self.progress if self.busy else 'Forward a video හෝ 🎬 Stream ඔබන්න.'))

    async def startup(self):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise RuntimeError('FFmpeg / ffprobe missing')
        from library_store import recover,clean_transients
        recover(DOWNLOADS,self.state);clean_transients(DOWNLOADS)
        await self.bot.start(bot_token=os.environ['BOT_TOKEN'])
        self.persist()
        me = await self.bot.get_me()
        self.bot_username=(me.username or '').lower()
        print(f'READY @{me.username}; owner_configured={bool(self.state.get("owner"))}', flush=True)
        await self.bot(functions.bots.SetBotCommandsRequest(scope=types.BotCommandScopeDefault(),lang_code='',commands=[]))
        await self.bot(functions.bots.SetBotCommandsRequest(
            scope=types.BotCommandScopeUsers(), lang_code='', commands=[
                types.BotCommand('direct_video', 'Experimental direct video: no re-encode'), types.BotCommand('menu', 'Open Stream Studio'), types.BotCommand('status', 'Download / stream status'),
                types.BotCommand('admins', 'Manage group control admins (owner only)'), types.BotCommand('add_admin', 'Add a group control admin (owner only)'), types.BotCommand('stop', 'Stop download and stream'), types.BotCommand('cancel', 'Cancel settings input')]))
        self.bot.add_event_handler(self.handle_message, events.NewMessage(incoming=True))
        self.bot.add_event_handler(self.callback, events.CallbackQuery())
        await self.gpu.start()
        from service_health import heartbeat
        self.health_task=asyncio.create_task(heartbeat(self,DATA/'health.json'))
        import database_export
        await database_export.register(self)
        print('Interactive Colab bridge v2 listening on localhost only', flush=True)
        if self.call:
            try:
                await asyncio.wait_for(self.end_owned_call(), 25)
                if self.state.get('owner'):
                    await self.send('🔄 Bot restarted. කලින් stream එක නතර කළා. Saved video එක Stream හරහා නැවත ආරම්භ කරන්න.')
            except Exception as exc:
                LOG.warning('Startup cleanup pending: %s', type(exc).__name__)
        if self.state.get('studio_version') != 2 and self.state.get('owner'):
            await self.send('✅ <b>STREAM STUDIO UPDATED</b>\n━━━━━━━━━━━━━━━━━━━━\n'
                            '🔌 Connect Colab before forwarding\n📥 Telegram → Colab direct download\n'
                            f'💬 Optional Sinhala / English subtitles\n📚 Library: up to {MAX_VIDEOS} videos · Stream / Delete\n\n'
                            'පළමුව <b>Connect Colab</b> ඔබන්න. දැනට තිබෙන වීඩියෝව Library එකේ සුරැකී ඇත.')
            self.state['studio_version'] = 2
            self.persist()
        await self.bot.run_until_disconnected()

    async def shutdown(self):
        if self.health_task:
            self.health_task.cancel();await asyncio.gather(self.health_task,return_exceptions=True)
        if self.export_task:
            self.export_task.cancel();await asyncio.gather(self.export_task,return_exceptions=True)
        self.stop_requested = True
        if self.busy:
            with contextlib.suppress(Exception):await asyncio.wait_for(self.cancel_live_job(),25)
        with contextlib.suppress(Exception):
            await self.terminate_ffmpeg()
            await asyncio.wait_for(self.end_owned_call(), 15)
        if self.user:
            await self.user.disconnect()
        await self.gpu.close()
        if self.preparation_task:
            self.preparation_task.cancel();await asyncio.gather(self.preparation_task,return_exceptions=True)
        await self.bot.disconnect()
        from service_health import write_snapshot
        with contextlib.suppress(Exception):write_snapshot(self,DATA/'health.json',offline=True)


async def main():
    app = StreamBot()
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(app.startup())
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        pass
    finally:
        await app.shutdown()


if __name__ == '__main__':
    from service_health import single_instance
    with single_instance(DATA/'service.lock'):asyncio.run(main())
