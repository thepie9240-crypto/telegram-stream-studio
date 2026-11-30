import json
import unittest
from unittest.mock import Mock, patch
import studio_client

class Tests(unittest.TestCase):
    def test_one_video_starts_without_keyboard_input(self):
        ws=Mock()
        ws.recv.side_effect=[json.dumps({'type':'ready'}),json.dumps({'type':'job','name':'clip.mkv','size':100})]
        with patch.object(studio_client,'setup'), patch.object(studio_client,'check_gpu',return_value='Tesla T4'), \
             patch.object(studio_client,'process',return_value=False) as process, \
             patch('builtins.input',side_effect=AssertionError('No keyboard prompt allowed')):
            studio_client.main(ws)
        process.assert_called_once()
        self.assertEqual(process.call_args.args[1]['name'],'clip.mkv')
        self.assertFalse(process.call_args.args[2].exists())
        messages=[json.loads(call.args[0]) for call in ws.send.call_args_list]
        self.assertEqual([m['type'] for m in messages],['ready','approve'])
        self.assertEqual(ws.recv.call_count,2)

    def test_two_videos_reuse_one_connection_and_setup(self):
        ws=Mock()
        ws.recv.side_effect=[json.dumps({'type':'ready'})]+[json.dumps({'type':'job','name':str(i),'size':10}) for i in range(2)]
        with patch.object(studio_client,'setup') as setup, patch.object(studio_client,'check_gpu',return_value='Tesla T4') as gpu, \
             patch.object(studio_client,'process',side_effect=[True,False]) as process, \
             patch('builtins.input',side_effect=AssertionError('No keyboard prompt')):
            studio_client.main(ws)
        self.assertEqual(process.call_count,2)
        setup.assert_called_once()
        gpu.assert_called_once()
        self.assertEqual([json.loads(c.args[0])['type'] for c in ws.send.call_args_list],['ready','approve','approve'])
        self.assertNotEqual(process.call_args_list[0].args[2],process.call_args_list[1].args[2])
