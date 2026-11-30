"""Three bounded quality profiles; one video plus every AAC/Opus language."""
import math

LOW='low'
NORMAL='normal'
HIGH='high'
SAME='same_size' # Old inline buttons remain usable.
VERSION=3
TELEGRAM_LIMIT=2_000_000_000
SAFE_FILE_LIMIT=1_990_000_000
PROFILES={LOW:('Low Quality',.95,1.,1.,96000,80000,64000,48000),
          NORMAL:('Normal Quality',1.,1.35,1.5,160000,128000,96000,80000),
          HIGH:('High Quality',1.5,1.8,2.,192000,160000,128000,96000)}

def canonical(value):return LOW if value==SAME else value if value in PROFILES else NORMAL
def label(value):return PROFILES[canonical(value)][0]
def migrate(state):
    if state.get('quality_profiles_version')!=VERSION:
        state.update(encode_mode=NORMAL,quality_profiles_version=VERSION)
    else:state['encode_mode']=canonical(state.get('encode_mode',NORMAL))

def quality_budget(size,duration,tracks,mode=NORMAL,limit=SAFE_FILE_LIMIT):
    if not math.isfinite(duration) or duration<=0 or size<=0 or not 1<=tracks<=32 or limit<=0:
        raise ValueError('Invalid quality budget input.')
    mode=canonical(mode)
    title,lower,target,upper,aac,opus,min_aac,min_opus=PROFILES[mode]
    maximum=min(int(size*upper),int(limit),SAFE_FILE_LIMIT)
    target_bytes=min(int(size*target),int(maximum*.985) if size*target>maximum else maximum)
    total=target_bytes*8/duration*.985
    minimum_audio=(min_aac+min_opus)*tracks
    # Preserve a useful video budget and refuse impossible combinations instead
    # of silently producing very low-rate stereo AAC or dropping languages.
    if minimum_audio+32000>total or minimum_audio>total*.60:
        raise ValueError('File-size budget is too small to preserve every language at this audio quality. Choose a higher profile or a larger original; the Telegram cap still applies.')
    allowed=max(minimum_audio,min((aac+opus)*tracks,total*.40))
    extra=max(0,allowed-minimum_audio)
    preferred_extra=max(1,((aac-min_aac)+(opus-min_opus))*tracks)
    factor=min(1,extra/preferred_extra)
    aac=int(min_aac+(aac-min_aac)*factor);opus=int(min_opus+(opus-min_opus)*factor)
    audio_total=(aac+opus)*tracks
    return {'h264':max(32000,int(total-audio_total)),'vp8':0,'audio':(aac+opus)//2,
            'aac':aac,'opus':opus,'audio_total':audio_total,'audio_streams':tracks*2,
            'target_bytes':target_bytes,'max_bytes':maximum,'min_bytes':min(int(size*lower),maximum),
            'mode':mode,'label':title,'capped':size*upper>maximum}

def budget(size,duration,tracks,both):
    """Compatibility helper for the legacy two-file worker."""
    if not math.isfinite(duration) or duration<=0 or size<=0 or not 1<=tracks<=32:raise ValueError('Invalid size budget input.')
    streams=2 if both else 1;total=size*8/duration*.97
    audio=max(24000,min(128000,int(total*.25/(tracks*streams))))
    available=max(64000 if both else 32000,total-audio*tracks*streams)
    return {'h264':max(32000,int(available*(.45 if both else 1))),'vp8':max(32000,int(available*.55)) if both else 0,
            'audio':audio,'target_bytes':int(size),'audio_streams':tracks*streams}

def corrected(plan,actual_bytes,duration):
    audio=plan.get('audio_total',plan['audio']*plan['audio_streams'])
    observed=max(1,actual_bytes*8/duration-audio)
    wanted=max(1,plan['target_bytes']*8/duration*.97-audio)
    factor=min(.90,wanted/observed)
    return {**plan,'h264':max(32000,int(plan['h264']*factor)),
            'vp8':max(32000,int(plan['vp8']*factor)) if plan['vp8'] else 0}

async def menu(app):
    from telethon import Button
    value=canonical(app.state.get('encode_mode',NORMAL))
    await app.send('🎚 <b>RE ENCODE QUALITY</b>\n\n'
        '🔴 <b>High Quality</b> · Original size 150–200%\n'
        '🟢 <b>Normal Quality</b> · Original size 100–150% · Default\n'
        '🔵 <b>Low Quality</b> · Original size එකට ආසන්නව\n\n'
        'Size budget එක shared video + සියලු AAC/Opus tracks සඳහායි. Stereo audio quality සඳහා අවම bitrate සීමා රැකේ.\n'
        '<b>Telegram upload safety cap: 1.99 GB.</b> එය percentage ඉලක්කයට වඩා ප්‍රමුඛයි. '
        'File size එක ඉලක්කයකි; පහසු video හෝ lossless copy එකක් කුඩා විය හැකියි.\n'
        'මුල් resolution/FPS, Sinhala subtitles සහ multi-audio රැකේ. Processing නැති විට mode මාරු කරන්න; ඊළඟ video එකට යෙදේ.',
        [[Button.inline(('✅ ' if value==mode else '')+PROFILES[mode][0],('encode_'+mode).encode())] for mode in (HIGH,NORMAL,LOW)]+
        [[Button.inline('🏠 Menu',b'home')]])

async def select(app,value):
    from bot import UserError
    if value not in (*PROFILES,SAME):raise UserError('Unknown quality mode.')
    value=canonical(value)
    async with app.accept_lock:
        if app.gpu.active and app.gpu.active.get('job'):raise UserError('Video processing අතර mode මාරු කළ නොහැකියි. අවසන් වූ පසු තෝරන්න.')
        old=app.state.get('encode_mode',NORMAL);app.state['encode_mode']=value
        try:app.persist()
        except BaseException:app.state['encode_mode']=old;raise
    await menu(app)
