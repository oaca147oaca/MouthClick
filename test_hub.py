import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch
import mouthclick_hub as hub
from mouthclick_voice import microphone_options


class HubTests(unittest.IsolatedAsyncioTestCase):
    def test_mouse_audio_only_on_hub_press(self):
        from mouthclick_hub_audio import HubAudio
        listener = HubAudio.__new__(HubAudio)
        listener.devices = {}
        listener.user = Mock()
        sounds = []
        listener.play = sounds.append
        def identify(handle, code, path, size):
            path.value = (r"\\?\HID#{00001812-0000-1000-8000-00805f9b34fb}_Dev_VID&02ffff_PID&0101_REV&0101_1234#demo"
                          if handle == 1 else r"\\?\HID#VID_0458&PID_003A")
            return len(path.value)
        listener.user.GetRawInputDeviceInfoW.side_effect = identify
        for handle in (None, 2, 1):
            for transition in (1, 0, 2, 4, 8):
                listener._press(handle, transition)
        self.assertEqual(sounds, ["Click izquierdo", "Click derecho"])

    async def test_off_and_nearby(self):
        with patch.object(hub,"bluetooth_state",return_value="off") as radio:
            self.assertEqual(await hub.discover(False,Mock()),("off",{}))
            radio.assert_awaited_once_with(False)
        device = Mock(address="00:11:22:33:44:55")
        adv = Mock(local_name="MouthClick HUB",service_uuids=[])
        with patch.object(hub,"bluetooth_state",return_value="on") as radio, patch.object(hub,"paired",return_value={}), patch("bleak.BleakScanner.discover",new=AsyncMock(return_value={"a":(device,adv)})):
            state, devices = await hub.discover(True,Mock())
            radio.assert_awaited_once_with(True)
            self.assertEqual(list(devices.values()),[None])

    async def test_confirmed_save_and_failure(self):
        for error in (0,1):
            link = AsyncMock()
            link.read.side_effect = [bytes([1,1,2,1,0,0,0,0]),bytes([1,2,1,0,52,18,error,1])]
            with patch.object(hub.secrets,"randbelow",return_value=0x1233):
                if error:
                    with self.assertRaises(ValueError):
                        await hub.save_mapping(link,[2,1,0])
                else:
                    await hub.save_mapping(link,[2,1,0])
            link.write.assert_awaited_once_with(bytes([1,1,2,1,0,52,18,0]))

    async def test_probe_stops(self):
        cancel = threading.Event()
        link = AsyncMock()
        link.close = Mock()
        link.read.return_value = bytes([1,5,0,11,0,0,0,0])
        seen = []
        with patch.object(hub,"Link",return_value=link):
            await hub.request("test","demo",[],cancel,lambda msg:(seen.append(msg),cancel.set()))
        self.assertIn("SW1",seen[0])
        self.assertIn("GPIO 6",seen[0])
        self.assertEqual([c.args[0][2] for c in link.write.await_args_list],[1,0])

    def test_inputs(self):
        sd = Mock()
        sd.query_hostapis.return_value = [dict(name="MME"),dict(name="Windows WASAPI")]
        sd.query_devices.return_value = [dict(name=n,hostapi=i,max_input_channels=1)
            for n,i in [("Mic",0),("Mic",1),("Stereo Mix",1)]]
        self.assertEqual(microphone_options(sd),{"Mic":1})
        self.assertEqual(len(microphone_options(sd,True)),3)
