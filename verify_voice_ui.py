import tkinter as tk
from unittest.mock import Mock, patch
from pathlib import Path
import tempfile
import numpy as np
import sounddevice as sd
from mouthclick_voice import Voice, VoicePanel

root = tk.Tk()
root.withdraw()
try:
    with tempfile.TemporaryDirectory() as tmp, patch.object(Path,"home",return_value=Path(tmp)), patch.object(sd,"query_devices",return_value=[dict(name="Demo",max_input_channels=1)]), patch.object(sd,"default",Mock(device=(0,0))):
        for scale in (1.333,1.667,2.0):
            root.tk.call("tk","scaling",scale)
            v = Voice("Demo",Mock(),Mock())
            panel = VoicePanel(root,"Demo",v)
            root.update()
            v.stream = Mock(active=True)
            v.mode = "test"
            v.callback(np.ones((480,1)),480,None,False)
            panel.poll()
            root.update()
            for w in (panel.mic,panel.rec,panel.combo,panel.live,panel.graph,panel.summary):
                assert w.winfo_ismapped() and w.winfo_height()>5,(scale,w)
            panel.close_mic()
            assert v.stream is None
            panel.destroy()
    print("PASS: voice panel and simulated input at three scales")
finally:
    root.destroy()
