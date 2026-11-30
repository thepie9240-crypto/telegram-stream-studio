import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from bot import StreamBot,UserError,types,functions,errors

class Tests(unittest.IsolatedAsyncioTestCase):
    async def test_discarded_reference_is_not_active(self):
        app=object.__new__(StreamBot)
        client=AsyncMock(side_effect=[NS(full_chat=NS(call=types.InputGroupCall(1,2))),NS(call=types.GroupCallDiscarded(1,2,10))])
        self.assertIsNone(await app.existing_call(client,NS(id=1)))

    async def test_invalid_reference_is_ignored(self):
        app=object.__new__(StreamBot)
        client=AsyncMock(side_effect=[NS(full_chat=NS(call=types.InputGroupCall(1,2))),errors.GroupcallInvalidError(None)])
        self.assertIsNone(await app.existing_call(client,NS(id=1)))

    async def test_any_existing_call_is_discarded(self):
        # No participants, broadcast or schedule filter: replacement is explicit.
        for label in ('occupied','scheduled','rtmp','watch'):
            app=object.__new__(StreamBot)
            ref=types.InputGroupCall(1,2)
            app.existing_call=AsyncMock(side_effect=[ref,None])
            client=AsyncMock()
            await app.prepare_stream_slot(client,NS())
            self.assertIsInstance(client.call_args.args[0],functions.phone.DiscardGroupCallRequest,label)
            self.assertEqual(client.await_count,1)

    async def test_call_changing_during_replacement_is_rechecked(self):
        app=object.__new__(StreamBot)
        app.existing_call=AsyncMock(side_effect=[types.InputGroupCall(1,2),types.InputGroupCall(3,4),None])
        client=AsyncMock()
        await app.prepare_stream_slot(client,NS())
        self.assertEqual([c.args[0].call.id for c in client.await_args_list],[1,3])

    async def test_permission_failure_propagates(self):
        app=object.__new__(StreamBot);app.existing_call=AsyncMock(return_value=types.InputGroupCall(1,2))
        client=AsyncMock(side_effect=errors.ChatAdminRequiredError(None))
        with self.assertRaises(errors.ChatAdminRequiredError):await app.prepare_stream_slot(client,NS())

    async def test_already_ended_call_is_safe(self):
        app=object.__new__(StreamBot);app.existing_call=AsyncMock(side_effect=[types.InputGroupCall(1,2),None])
        await app.prepare_stream_slot(AsyncMock(side_effect=errors.GroupcallAlreadyDiscardedError(None)),NS())

    async def test_never_create_over_unconfirmed_call(self):
        app=object.__new__(StreamBot);app.existing_call=AsyncMock(return_value=types.InputGroupCall(1,2))
        client=AsyncMock()
        with self.assertRaises(UserError):await app.prepare_stream_slot(client,NS())
        self.assertEqual(client.await_count,3)
