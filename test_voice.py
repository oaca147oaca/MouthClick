import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import numpy as np
from mouthclick_voice import Voice, features, read_samples


class VoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = patch.object(Path, "home", return_value=Path(tmp.name))
        home.start()
        self.addCleanup(home.stop)
        self.v = Voice("Prueba", Mock(), Mock())
        self.v.stream = Mock(active=True)
        self.v.mode = "test"

    def sound(self, frequency):
        v = self.v
        for i in range(25):
            x = np.sin(np.arange(480)*frequency*2*np.pi/16000) if i<6 else np.zeros(480)
            v.callback(x[:,None].astype('float32'),480,None,False)
            v.poll()

    def test_samples_recognition_and_wake(self):
        v = self.v
        for name, freq in [("Ah",400), ("Oh",1300)]:
            for _ in range(5):
                v.arm(name)
                self.sound(freq)
        rows = read_samples(v.path)
        self.assertEqual(len(rows),10)
        for row in rows:
            row["action"] = "Click izquierdo" if row["name"]=="Ah" else "Activar escucha"
        v.save(rows)
        self.assertIsNone(Voice("Otro", Mock(), Mock()).model)
        self.assertIsNotNone(Voice("Prueba", Mock(), Mock()).model)
        self.sound(400)
        v.execute.assert_not_called()
        v.cool = 0
        v.set_mode("wake")
        v.process(rows[0]["features"], 1e9)
        v.execute.assert_not_called()
        v.process(rows[-1]["features"], 1e9)
        self.assertEqual(v.mode,"active")
        v.process(rows[0]["features"], 1e9)
        v.execute.assert_called_once_with("Click izquierdo")
        v.overflow = True
        v.poll()
        v.release.assert_called_once()
        self.assertIsNone(v.stream)

    def test_resample_and_invalid_import(self):
        self.assertEqual(len(features(np.ones(4800),48000)),65)
        with self.assertRaises(ValueError):
            self.v.set_mode("active")
        self.v.save([])
        self.v.path.write_text('[{"name":"A","features":[1]}]')
        with self.assertRaises(ValueError):
            read_samples(self.v.path)
