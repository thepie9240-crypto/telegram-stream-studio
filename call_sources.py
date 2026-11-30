"""Read primitive source vectors correctly with Telethon receive_updates=False."""
from telethon import TelegramClient,functions

class SourceCheckWithoutUpdates(functions.InvokeWithoutUpdatesRequest):
    # The generic InvokeWithoutUpdates reader treats vector<int> entries as
    # TL constructors. Keep this request's primitive-vector result reader.
    read_result=staticmethod(functions.phone.CheckGroupCallRequest.read_result)

async def check_sources(client,call,sources):
    request=functions.phone.CheckGroupCallRequest(call=call,sources=list(sources))
    if isinstance(client,TelegramClient):
        # Already-connected, initialized client; inputs are fully-resolved
        # InputGroupCall and ints. Per-request wrapper avoids toggling shared
        # client update settings or changing unrelated RPC result parsers.
        return await client._sender.send(SourceCheckWithoutUpdates(request))
    return await client(request)
