"""Local vocalization recognition, compatible with MouthClick Voice v0.4 samples."""
import hashlib
import json
import math
import queue
import time
from collections import Counter, deque
from pathlib import Path

import numpy as np
from mouthclick_runtime import atomic_save_profiles

ACTIONS = ["Sin asignar", "Ignorar / ruido", "Click izquierdo", "Click derecho",
           "Doble click", "Alternar arrastre", "Iniciar arrastre", "Soltar",
           "Scroll arriba", "Scroll abajo", "Activar escucha", "Pausar escucha",
           "STOP / liberar botón"]


def features(x, rate):
    from scipy.signal import resample_poly, stft
    from scipy.fft import dct
    g = math.gcd(rate, 16000)
    x = resample_poly(x, 16000//g, rate//g)
    x = x/(np.max(np.abs(x))+1e-8)
    if len(x) < 512:
        x = np.pad(x, (0, 512-len(x)))
    f, _, z = stft(x, 16000, nperseg=400, noverlap=240, nfft=512)
    edges = 700*(10**np.linspace(np.log10(1+80/700), np.log10(1+7600/700), 28)-1)
    bank = np.array([np.maximum(0, np.minimum((f-a)/(b-a), (c-f)/(c-b)))
                     for a,b,c in zip(edges, edges[1:], edges[2:])])
    ceps = dct(np.log(bank @ (np.abs(z)**2)+1e-9), axis=0, norm="ortho")[1:14]
    return np.concatenate([ceps.mean(1), ceps.std(1)] +
                          [p.mean(1) for p in np.array_split(ceps, 3, axis=1)]).tolist()


def read_samples(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list):
        raise ValueError("Elegí un archivo de muestras de MouthClick Voice.")
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or not row["name"].strip() or row.get("action", ACTIONS[0]) not in ACTIONS):
            raise ValueError("Nombre o acción de voz inválidos.")
        vector = np.asarray(row.get("features"), dtype=float)
        if vector.shape != (65,) or not np.isfinite(vector).all():
            raise ValueError("Muestra de voz inválida.")
        row.setdefault("action", ACTIONS[0])
    return rows


class Voice:
    def __init__(self, profile, execute, release):
        key = hashlib.sha256(profile.encode()).hexdigest()
        self.path = Path.home() / "MouthClickVoice" / (key+".json")
        self.execute, self.release = execute, release
        self.rows = read_samples(self.path) if self.path.exists() else []
        self.stream = None
        self.rate = 16000
        self.mode = "off"
        self.target = None
        self.rms = self.last = 0
        self.gate, self.silence, self.conf, self.cool = .008, .5, 80, .5
        self.message = "Micrófono apagado"
        self.reset()
        self.train()

    def reset(self, wait=False):
        self.audio = queue.Queue(maxsize=32)
        self.overflow = False
        self.parts = []
        self.pre = deque(maxlen=4)
        self.quiet = self.duration = 0
        self.wait = wait
        self.target = None

    def set_mode(self, mode):
        if mode in ("active", "wake") and (self.model is None or not self.stream or self.target):
            raise ValueError("Iniciá el micrófono y completá dos sonidos con 5 muestras cada uno.")
        if self.mode == "active" and mode != "active":
            self.release()
        self.mode = mode
        self.reset(wait=mode in ("active", "wake"))

    def start(self, device):
        import sounddevice as sd
        import scipy.signal  # Load filters before starting the bounded audio queue.
        self.stop()
        self.rate = int(sd.query_devices(device)["default_samplerate"])
        self.stream = sd.InputStream(device=device, samplerate=self.rate, channels=1,
            dtype="float32", blocksize=int(.03*self.rate), callback=self.callback)
        try:
            self.stream.start()
        except Exception:
            self.stop()
            raise
        self.mode = "test"
        self.message = "Escuchando en modo prueba"

    def callback(self, data, frames, timing, status):
        try:
            self.audio.put_nowait(data[:,0].copy())
        except queue.Full:
            self.overflow = True
        if status:
            self.overflow = True

    def stop(self):
        self.set_mode("off")
        stream, self.stream = self.stream, None
        self.rms = 0
        self.message = "Micrófono apagado"
        if stream is not None:
            stream.close()

    def train(self):
        counts = Counter(r["name"] for r in self.rows)
        valid = [r for r in self.rows if counts[r["name"]] >= 5]
        self.names = [r["name"] for r in valid]
        self.actions = {r["name"]:r["action"] for r in self.rows}
        self.model = (np.array([r["features"] for r in valid], dtype=float)
                      if len(set(self.names)) >= 2 else None)

    def save(self, rows):
        self.path.parent.mkdir(exist_ok=True)
        atomic_save_profiles(self.path, rows)
        self.rows = rows
        self.train()

    def arm(self, name):
        if not self.stream or not name.strip():
            raise ValueError("Iniciá el micrófono y escribí el nombre del sonido.")
        self.set_mode("test")
        self.target = name.strip()
        self.deadline = time.monotonic()+12
        self.message = "Vocalizá ahora · "+self.target

    def process(self, vector, now):
        if self.target:
            name, self.target = self.target, None
            self.save(self.rows+[dict(name=name, action=self.actions.get(name, ACTIONS[0]), features=vector)])
            self.message = "Muestra guardada · "+name
            return
        if self.model is None or now-self.last < self.cool:
            return
        distances = np.linalg.norm(self.model-vector, axis=1)
        votes = Counter()
        for i in np.argsort(distances)[:5]:
            votes[self.names[i]] += (float(distances[i]==0) if distances.min()==0 else 1/distances[i])
        name, weight = votes.most_common(1)[0]
        score = weight/sum(votes.values())
        action = self.actions[name]
        if score*100 < max(self.conf, 90 if self.mode=="wake" else 0):
            self.message = f"Rechazado · {name} ({score:.0%})"
            return
        if self.mode == "wake" and action not in (ACTIONS[10], ACTIONS[12]):
            return
        self.message = f"{name} ({score:.0%}) → {action}"
        self.last = now
        if self.mode in ("active", "wake"):
            if action == ACTIONS[10]:
                self.set_mode("active")
            elif action in ACTIONS[11:]:
                self.set_mode("wake")
            elif action not in ACTIONS[:2]:
                self.execute(action)

    def poll(self, draw=None):
        if not self.stream:
            return
        now = time.monotonic()
        if not self.stream.active or self.overflow:
            self.stop()
            self.message = "Audio interrumpido. Reiniciá el micrófono."
            return
        if self.target and not self.parts and now > self.deadline:
            self.reset()
            self.message = "Sin sonido en 12 s. Revisá el umbral."
        for _ in range(16):
            try:
                x = self.audio.get_nowait()
            except queue.Empty:
                break
            self.rms = float(np.sqrt(np.mean(x*x)))
            if draw:
                draw(x)
            loud = self.rms >= self.gate*(.65 if self.parts else 1)
            dt = len(x)/self.rate
            self.quiet = 0 if loud else self.quiet+dt
            if self.wait:
                self.wait = self.quiet < self.silence
                continue
            if not self.target and self.model is None:
                continue
            if not self.parts and not loud:
                self.pre.append(x)
                continue
            if not self.parts:
                self.parts = list(self.pre)
                self.pre.clear()
                self.duration = 0
            self.parts.append(x)
            self.duration += dt
            if self.quiet >= self.silence:
                data = np.concatenate(self.parts)[:-int(self.quiet*self.rate)]
                self.parts.clear()
                if self.duration-self.quiet >= .06:
                    self.process(features(data, self.rate), now)
            elif self.duration >= 6:
                self.reset(wait=True)
                if self.mode == "active":
                    self.release()
                self.message = "Sonido demasiado largo. Repetí la muestra."


import tkinter as tk
from tkinter import filedialog
from PIL import Image, ImageTk
from mouthclick_ui import PagedMenu, button, field, hint, label, compact_card, COLORS
from mouthclick_live_ui import WindowChrome


def microphone_options(sd, show_all=False):
    devices = sd.query_devices()
    apis = sd.query_hostapis()
    inputs = [(i,d) for i,d in enumerate(devices) if d["max_input_channels"]]
    if show_all:
        return {f"{i} · {d['name']}":i for i,d in inputs}
    for api in ("Windows WASAPI", "Windows DirectSound", "MME"):
        selected = [(i,d) for i,d in inputs if "hostapi" in d and apis[d["hostapi"]]["name"]==api]
        if selected:
            inputs = selected
            break
    result = {}
    for i,d in inputs:
        name = d["name"].strip()
        if name.casefold().startswith(("stereo mix","mezcla estéreo","controlador primario",
                "asignador de sonido","microsoft sound mapper","primary sound capture","midi ","loopback")):
            continue
        result[name if name not in result else f"{name} ({i})"] = i
    return result


class VoicePanel(tk.Toplevel):
    def __init__(self, master, profile, engine):
        import sounddevice as sd
        devices = microphone_options(sd)
        super().__init__(master)
        self.engine = engine
        self.devices = devices
        self.wave = deque(maxlen=200)
        self.spectrum = deque(maxlen=200)
        self.draw_at = 0
        ui = PagedMenu(self)
        self.title("MouthClick · Voz")
        header = self.winfo_children()[0]
        header.winfo_children()[0].configure(text="Voz · "+profile)
        header.winfo_children()[1].configure(text="Entrená al menos dos sonidos con cinco muestras cada uno. Incluí una categoría de ruido.")
        self.chrome = WindowChrome(self, self.close_mic, "MouthClick · Voz")
        self.protocol("WM_DELETE_WINDOW", self.close_mic)
        mic = ui.card("Micrófono")
        self.device = tk.StringVar(self, next((n for n,i in devices.items() if i==sd.default.device[0]), next(iter(devices),"")))
        self.selector = field(mic, "Entrada de audio", self.device, list(devices))
        self.all_inputs = False
        self.filter_button = button(mic,"Mostrar todas las entradas",self.change_filter)
        self.filter_button.pack(fill="x")
        self.mic = button(mic, "Iniciar micrófono", lambda:self.run(self.toggle))
        self.mic.pack(fill="x")
        self.level = label(mic, "RMS 0.000")
        self.level.pack()
        self.graph = tk.Canvas(mic, height=64, bg=COLORS["input"], highlightthickness=0)
        self.graph.pack(fill="both", expand=True)
        record = ui.card("Entrenamiento automático")
        self.name = tk.StringVar(self, "Ah")
        field(record, "Nombre del sonido", self.name)
        self.rec = button(record, "Grabar próxima vocalización", lambda:self.run(self.arm))
        self.rec.pack(fill="x", pady=4)
        button(record, "Importar muestras de Mac", lambda:self.run(self.load)).pack(fill="x")
        self.count = hint(record, "")
        mapping = ui.card("Acciones por sonido")
        self.sound = tk.StringVar(self)
        self.action = tk.StringVar(self)
        self.combo = field(mapping, "Sonido guardado", self.sound, [""])
        self.combo.bind("<<ComboboxSelected>>", lambda e:self.select())
        action = field(mapping, "Acción · se guarda al elegir", self.action, ACTIONS)
        action.bind("<<ComboboxSelected>>", lambda e:self.run(self.remap))
        self.summary = hint(mapping, "")
        tuning = ui.card("Detección")
        for title, key, low, high, step in [
            ("Umbral RMS","gate",.001,.5,.001), ("Silencio (s)","silence",.2,1.5,.1),
            ("Acuerdo (%)","conf",50,100,5), ("Entre acciones (s)","cool",.2,3,.1)]:
            row = tk.Frame(tuning, bg=tuning.cget("bg"))
            row.pack(fill="x", expand=True)
            value = label(row, "", bold=True)
            def adjust(delta, k=key, lo=low, hi=high, w=value, text=title):
                v = round(max(lo,min(hi,getattr(engine,k)+delta)),3)
                setattr(engine,k,v)
                w.configure(text=f"{text} · {v:g}")
            adjust(0)
            for sign, delta in [("+",step), ("−",-step)]:
                button(row, sign, lambda f=adjust,d=delta:f(d)).pack(side="right",padx=2)
            value.pack(side="left")
        self.status = label(ui.footer, "", wraplength=900)
        self.status.pack(fill="x")
        self.live = button(ui.footer,"Activar acciones reales",lambda:self.run(self.activate),primary=True)
        self.live.pack(side="left",expand=True,fill="x")
        button(ui.footer,"STOP · apagar",lambda:self.run(engine.stop)).pack(side="left",expand=True,fill="x")
        button(ui.footer,"Ocultar panel",self.withdraw).pack(side="left",expand=True,fill="x")
        for card in ui.cards:
            compact_card(card)
        ui.show_page(0)
        self.chrome.maximize()
        self.refresh()

    def run(self, fn):
        try:
            fn()
        except Exception as exc:
            self.engine.message = str(exc)
        self.refresh()

    def change_filter(self):
        import sounddevice as sd
        previous = self.devices.get(self.device.get())
        self.all_inputs = not self.all_inputs
        self.devices = microphone_options(sd,self.all_inputs)
        self.selector.configure(values=list(self.devices))
        self.device.set(next((n for n,i in self.devices.items() if i==previous),next(iter(self.devices),"")))
        self.filter_button.configure(text="Solo micrófonos" if self.all_inputs else "Mostrar todas las entradas")

    def toggle(self):
        if self.engine.stream:
            self.engine.stop()
        elif self.device.get() in self.devices:
            self.wave.clear()
            self.spectrum.clear()
            self.engine.start(self.devices[self.device.get()])
        else:
            raise ValueError("No hay micrófono disponible.")

    def close_mic(self):
        self.run(self.engine.stop)
        self.withdraw()

    def activate(self):
        e = self.engine
        e.set_mode("test" if e.mode=="active" else "active")
        e.message = "Esperando sonido"

    def arm(self):
        if self.engine.target:
            self.engine.reset()
            self.engine.message = "Grabación cancelada"
        else:
            self.engine.arm(self.name.get())

    def load(self):
        self.engine.stop()
        path = filedialog.askopenfilename(parent=self, filetypes=[("MouthClick Voice", "*.json")])
        if path:
            rows = read_samples(path)
            if not rows:
                raise ValueError("El archivo no tiene muestras.")
            existing = self.engine.rows
            self.engine.save(existing+[dict(r,action=self.engine.actions.get(r["name"],r["action"]))
                                       for r in rows if r not in existing])
            self.engine.message = "Muestras importadas"

    def select(self):
        name = self.sound.get()
        self.action.set(self.engine.actions.get(name,ACTIONS[0]))
        if name:
            self.name.set(name)
        self.summary.configure(text=f"{sum(r['name']==name for r in self.engine.rows)} muestras · mínimo 5")

    def remap(self):
        e = self.engine
        if e.stream:
            e.set_mode("test")
        e.save([dict(r,action=self.action.get()) if r["name"]==self.sound.get() else r for r in e.rows])
        e.message = "Acción guardada"

    def refresh(self):
        e = self.engine
        self.selector.configure(state="disabled" if e.stream else "readonly")
        self.filter_button.configure(state="disabled" if e.stream else "normal")
        self.mic.configure(text="Detener micrófono" if e.stream else "Iniciar micrófono")
        self.rec.configure(text="Cancelar grabación" if e.target else "Grabar próxima vocalización")
        self.live.configure(text="Volver a prueba" if e.mode=="active" else "Activar acciones reales")
        self.combo.configure(values=sorted(e.actions))
        if self.name.get() in e.actions:
            self.sound.set(self.name.get())
        elif not self.sound.get() and e.actions:
            self.sound.set(next(iter(e.actions)))
        if self.sound.get():
            self.action.set(e.actions[self.sound.get()])
        self.summary.configure(text=f"{sum(r['name']==self.sound.get() for r in e.rows)} muestras · mínimo 5")
        self.count.configure(text="Modelo listo" if e.model is not None else "Faltan muestras para entrenar")
        self.status.configure(text=dict(off="Apagado",test="Prueba",active="Activo",wake="Solo reactivación")[e.mode]+" · "+e.message)

    def add_block(self, x):
        self.wave.append(float(np.max(np.abs(x))))
        data = x[-1024:]
        power = np.abs(np.fft.rfft(data*np.hanning(len(data)), 1024))/512
        bins = min(513, int(8000*1024/self.engine.rate)+1)
        band = np.interp(np.linspace(0,bins-1,64), np.arange(bins), power[:bins])
        self.spectrum.append(np.clip((20*np.log10(band+1e-8)+85)/65,0,1))

    def poll(self):
        e = self.engine
        before = e.mode,e.message,e.target
        visible = self.winfo_viewable()
        e.poll(self.add_block if visible else None)
        if before != (e.mode,e.message,e.target):
            self.refresh()
        if visible and time.monotonic() >= self.draw_at:
            self.draw_at = time.monotonic()+.12
            self.level.configure(text=f"RMS {e.rms:.4f}")
            c = self.graph
            c.delete("all")
            mid = c.winfo_height()/4
            if self.spectrum:
                a = np.zeros((64,200),dtype=np.float32)
                a[:, -len(self.spectrum):] = np.array(self.spectrum).T[::-1]
                rgb = (np.clip(np.stack([2*a-.5,1.7*a-.15,2.2*a],axis=-1),0,1)*255).astype(np.uint8)
                image = Image.fromarray(rgb).resize((c.winfo_width(),max(1,int(mid*2))))
                self.photo = ImageTk.PhotoImage(image,master=self)
                c.create_image(0,int(mid*2),anchor="nw",image=self.photo)
            for i,peak in enumerate(reversed(self.wave)):
                x = c.winfo_width()*(1-i/200)
                h = mid*min(1,peak*4)
                c.create_line(x,mid-h,x,mid+h,fill=COLORS["green"],width=2)
