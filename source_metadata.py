"""Retain original caption/entities and a Telegram-compatible source thumbnail."""
import base64,io,asyncio

async def capture(client,message):
    caption=getattr(message,'raw_text',None) or getattr(message,'message','') or ''
    result={'source_caption':caption if isinstance(caption,str) else '', 'source_entities':[], 'source_thumb':None}
    for entity in getattr(message,'entities',None) or []:
        result['source_entities'].append(base64.b64encode(bytes(entity)).decode())
    if getattr(getattr(message,'document',None),'thumbs',None):
        try:
            data=await asyncio.wait_for(client.download_media(message,file=bytes,thumb=-1),15)
            if isinstance(data,bytes):
                from PIL import Image
                with Image.open(io.BytesIO(data)) as image:
                    image=image.convert('RGB');image.thumbnail((320,320))
                    for quality in (85,65,45,25):
                        output=io.BytesIO();image.save(output,'JPEG',quality=quality,optimize=True)
                        if len(output.getvalue())<20000:break
                    if len(output.getvalue())<20000:result['source_thumb']=base64.b64encode(output.getvalue()).decode()
        except Exception:pass
    return result

def entities(info):
    from telethon.extensions import BinaryReader
    values=[]
    for encoded in info.get('source_entities',[]):
        with BinaryReader(base64.b64decode(encoded)) as reader:values.append(reader.tgread_object())
    return values
