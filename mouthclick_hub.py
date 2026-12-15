"""MouthClick HUB ESP32-S3, encrypted configuration protocol v1."""
import asyncio
import os
import queue
import secrets
import threading
from uuid import UUID

from mouthclick_ui import button, field, hint
import tkinter as tk

SERVICE, STATE, COMMAND, STATUS = [
    UUID(f"dc7a000{i}-8bf4-4f1c-a4e0-3a14ef76a801") for i in range(1,5)]
OPTIONS = ["Desactivado", "Click izquierdo", "Click derecho"]
INPUTS = ["SW1 · GPIO 4", "SW2 · GPIO 5", "Táctil · GPIO 6"]


def validate(data):
    if len(data)!=8 or data[0]!=1:
        raise ValueError("Respuesta incompatible con Hub v1.")
    return data


async def save_mapping(link, mapping):
    if len(mapping)!=3 or any(i not in range(3) for i in mapping):
        raise ValueError("Asignación inválida.")
    previous = validate(await link.read(STATE))
    token = secrets.randbelow(65535)+1
    if token == int.from_bytes(previous[4:6],"little"):
        token = token%65535+1
    tag = token.to_bytes(2,"little")
    await link.write(bytes([1,1,*mapping])+tag+b"\0")
    for _ in range(20):
        await asyncio.sleep(.1)
        reply = validate(await link.read(STATE))
        if reply[4:6] != tag:
            continue
        if reply[6] or not reply[7] or list(reply[1:4])!=list(mapping):
            raise ValueError("El Hub no confirmó el guardado en memoria.")
        return
    raise TimeoutError("Sin confirmación. Volvé a leer el Hub.")


async def bluetooth_state(enable=False):
    from winrt.windows.devices.radios import Radio, RadioKind, RadioState, RadioAccessStatus
    radios = [r for r in await Radio.get_radios_async() if r.kind == RadioKind.BLUETOOTH]
    if any(r.state == RadioState.ON for r in radios):
        return "on"
    if not radios:
        return "missing"
    radio = next((r for r in radios if r.state == RadioState.OFF), None)
    if radio is None:
        return "blocked"
    if not enable:
        return "off"
    if await Radio.request_access_async() != RadioAccessStatus.ALLOWED:
        return "blocked"
    if await radio.set_state_async(RadioState.ON) != RadioAccessStatus.ALLOWED:
        return "blocked"
    for _ in range(20):
        await asyncio.sleep(.15)
        if radio.state == RadioState.ON:
            return "on"
    return "off"


async def paired():
    from winrt.windows.devices.bluetooth import BluetoothLEDevice
    from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind
    query = BluetoothLEDevice.get_device_selector_from_pairing_state(True)
    devices = await DeviceInformation.find_all_async(query, [], DeviceInformationKind.ASSOCIATION_ENDPOINT)
    return {f"{d.name} · {d.id[-5:]}":d.id for d in devices
            if d.name.casefold().startswith("mouthclick") and d.pairing.is_paired}


async def discover(enable, notify):
    state = await bluetooth_state(enable)
    if state != "on":
        return state, {}
    known = await paired()
    notify("Bluetooth encendido · buscando Hub cercanos…")
    from bleak import BleakScanner
    try:
        nearby = await BleakScanner.discover(timeout=4, return_adv=True)
    except Exception:
        if known:
            return state, known
        raise
    for device, adv in nearby.values():
        name = adv.local_name or device.name or ""
        if not name.casefold().startswith("mouthclick") and str(SERVICE) not in adv.service_uuids:
            continue
        if any(device.address.casefold() in ident.casefold() for ident in known.values() if ident):
            continue
        known[f"{name or 'MouthClick HUB'} · {device.address[-5:]} · Sin emparejar"] = None
    return state, known


class Link:
    device = service = None

    async def connect(self, identifier):
        from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothCacheMode
        self.fresh = BluetoothCacheMode.UNCACHED
        self.device = await BluetoothLEDevice.from_id_async(identifier)
        if not self.device:
            raise ValueError("No se pudo abrir el Hub emparejado.")
        services = await self.device.get_gatt_services_for_uuid_async(SERVICE,self.fresh)
        if not services.services:
            raise ValueError("No se encontró el servicio de configuración v1.")
        self.service = services.services[0]
        result = await self.service.get_characteristics_async(self.fresh)
        self.chars = {c.uuid:c for c in result.characteristics}
        if not {STATE,COMMAND,STATUS}.issubset(self.chars):
            raise ValueError("Faltan características de configuración.")

    async def read(self, key):
        result = await self.chars[key].read_value_async(self.fresh)
        if result.status != 0:
            raise ValueError("No se pudo leer el Hub. Revisá el enlace Bluetooth.")
        return validate(bytes(result.value))

    async def write(self, data):
        from winrt.windows.storage.streams import DataWriter
        writer = DataWriter()
        writer.write_bytes(data)
        if await self.chars[COMMAND].write_value_async(writer.detach_buffer()) != 0:
            raise ValueError("El Hub rechazó la escritura.")

    def close(self):
        for resource in (self.service, self.device):
            if resource is not None:
                resource.close()


async def request(operation, identifier, mapping, cancel, notify):
    if operation in ("find","enable"):
        return await discover(operation=="enable",notify)
    link = Link()
    try:
        await link.connect(identifier)
        if cancel.is_set():
            return
        if operation=="read":
            data = await link.read(STATE)
            return [OPTIONS[i] for i in data[1:4]]
        if operation=="save":
            await save_mapping(link,mapping)
            return "Asignación confirmada en la memoria del Hub."
        try:
            for i in range(120):
                if cancel.is_set():
                    break
                if i%12==0:
                    await link.write(bytes([1,2,1,0,0,0,0,0]))
                await asyncio.sleep(.2)
                data = await link.read(STATUS)
                if data[3]&11 != 11:
                    raise ValueError("El Hub no confirmó la prueba. No pulses todavía.")
                notify("Prueba activa · "+(", ".join(name for j,name in enumerate(INPUTS)
                                                  if data[1] & (1<<j)) or "Sin pulsaciones"))
        finally:
            await link.write(bytes([1,2,0,0,0,0,0,0]))
        return "Prueba terminada. Soltá los pulsadores."
    finally:
        link.close()


def add_hub_cards(ui, window):
    connection = ui.card("Configurar Hub · ESP32-S3")
    selected = tk.StringVar(window)
    combo = field(connection,"Hub Bluetooth",selected,[""])
    mapping = ui.card("Entradas del Hub")
    values = [tk.StringVar(window,value="Pendiente de lectura") for _ in INPUTS]
    fields = [field(mapping,title,v,OPTIONS) for title,v in zip(INPUTS,values)]
    controls = ui.card("Guardar y probar")
    info = ui.card("Conexión Bluetooth")
    radio_label = hint(info,"Comprobando Bluetooth…")
    enable = button(info,"Encender Bluetooth",lambda:run("enable"),primary=True)
    settings = button(info,"Emparejar en Windows",lambda:os.startfile("ms-settings:bluetooth"))
    settings.pack(fill="x")
    hint(info,"En Windows elegí Agregar dispositivo → Bluetooth → MouthClick HUB. Volvé y pulsá Buscar Hub.")
    hint(controls,"Guardado en la placa. Esperá «Prueba activa» antes de pulsar. Si se pierde el enlace, los clics pueden volver tras 6 segundos.")
    devices = {}
    events = queue.Queue()
    cancel = threading.Event()
    busy = loaded = None

    def update():
        ready = bool(loaded and loaded==selected.get() and not busy)
        for w in fields:
            w.configure(state="readonly" if ready else "disabled")
        combo.configure(state="disabled" if busy or not devices else "readonly")
        enable.configure(state="disabled" if busy else "normal")
        find.configure(state="disabled" if busy else "normal")
        read.configure(state="normal" if devices.get(selected.get()) and not busy else "disabled")
        save.configure(state="normal" if ready else "disabled")
        test.configure(state="normal" if ready or busy=="test" else "disabled",
                       text="Finalizar prueba" if busy=="test" else "Probar pulsadores")

    def poll():
        nonlocal busy, loaded
        if not window.winfo_exists():
            return
        while not events.empty():
            kind,result = events.get_nowait()
            if kind=="progress":
                status.configure(text=result)
                continue
            if kind in ("find","enable"):
                state,result = result
                description = {"on":"Bluetooth encendido","off":"Bluetooth apagado",
                    "missing":"Windows no detecta adaptador Bluetooth",
                    "blocked":"Revisá los permisos de Bluetooth en Windows"}[state]
                radio_label.configure(text=description)
                if state=="off":
                    enable.pack(fill="x",before=settings)
                else:
                    enable.pack_forget()
                devices.clear()
                devices.update(result)
                combo.configure(values=list(devices))
                selected.set(next(iter(devices),"Sin Hub disponible"))
                if state!="on":
                    result = description
                elif not devices:
                    result = "Sin Hub detectado. Mantené MODE 5 segundos y volvé a buscar."
                elif devices.get(selected.get()):
                    result = "Elegí el Hub y pulsá Leer."
                else:
                    result = "Hub cercano. Emparejalo en Windows y volvé a buscar."
            elif kind=="error" and busy in ("find","enable"):
                selected.set("Búsqueda incompleta")
                radio_label.configure(text="Revisá Bluetooth en Windows")
            elif kind=="read":
                loaded = selected.get()
                for v,name in zip(values,result):
                    v.set(name)
                result = "Asignaciones leídas del Hub."
            status.configure(text=result)
            busy = None
            update()
        if busy:
            window.after(100,poll)

    def run(op):
        nonlocal busy, loaded
        if busy:
            cancel.set()
            return
        if op in ("find","enable","read"):
            loaded = None
            for v in values:
                v.set("Pendiente de lectura")
        if op in ("find","enable"):
            devices.clear()
            selected.set("Buscando Hub…")
        identifier = devices.get(selected.get())
        codes = [OPTIONS.index(v.get()) for v in values] if op=="save" else []
        busy = op
        cancel.clear()
        status.configure(text="Comunicando con Windows…")
        update()
        def worker():
            try:
                task = request(op, identifier, codes, cancel, lambda s:events.put(("progress",s)))
                result = asyncio.run(asyncio.wait_for(task,45 if op=="test" else 15))
                events.put((op,result))
            except Exception as exc:
                events.put(("error",str(exc) or "El Hub no respondió a tiempo."))
        threading.Thread(target=worker,daemon=True).start()
        window.after(100,poll)

    find = button(connection,"Buscar Hub",lambda:run("find"))
    read = button(connection,"Leer Hub",lambda:run("read"))
    save = button(controls,"Guardar en Hub",lambda:run("save"),primary=True)
    test = button(controls,"Probar pulsadores",lambda:run("test"))
    for w in (find,read,save,test):
        w.pack(fill="x")
    status = hint(controls,"Buscá el Hub para empezar.")
    def select_device(event):
        nonlocal loaded
        loaded = None
        for v in values:
            v.set("Pendiente de lectura")
        status.configure(text="Pulsá Leer Hub." if devices.get(selected.get()) else "Emparejalo en Windows y volvé a buscar.")
        update()
    combo.bind("<<ComboboxSelected>>",select_device)
    controls.bind("<Map>",lambda e:run("find") if not busy else None)
    controls.bind("<Unmap>",lambda e:cancel.set())
    controls.bind("<Destroy>",lambda e:cancel.set())
    update()
