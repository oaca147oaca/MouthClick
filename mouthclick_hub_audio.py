"""Observe the ESP32-S3's physical mouse presses through Windows Raw Input."""
import ctypes as c
from ctypes import wintypes as w


def is_hub(path):
    # Windows BLE HID mouse path, matching the prototype's PnP report.
    return path.upper().startswith(
        "\\\\?\\HID#{00001812-0000-1000-8000-00805F9B34FB}_DEV_VID&02FFFF_PID&0101_REV&0101_")


def play_buttons(flags, play):
    # RAWMOUSE reports transitions. Ignore button-up, motion and wheel events.
    if flags & 1:
        play("Click izquierdo")
    if flags & 4:
        play("Click derecho")


class Device(c.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT), ("flags", w.DWORD), ("target", w.HWND)]


class Header(c.Structure):
    _fields_ = [("kind", w.DWORD), ("size", w.DWORD), ("device", w.HANDLE), ("param", w.WPARAM)]


class MousePacket(c.Structure):
    # First two DWORDs of RAWMOUSE: motion flags + padding, then button flags/data.
    _fields_ = [("header", Header), ("motion", w.DWORD), ("buttons", w.USHORT),
                ("data", w.USHORT), ("remaining", w.DWORD * 4)]


class HubAudio:
    """Message-only window serviced by the existing Tk event pump."""
    def __init__(self, play):
        self.play = play
        self.devices = {}
        self.user = u = c.WinDLL("user32", use_last_error=True)
        self.common = com = c.WinDLL("comctl32", use_last_error=True)
        ptr = c.c_size_t
        args = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        proc = c.WINFUNCTYPE(c.c_ssize_t, *args, ptr, ptr)
        self.callback = proc(self._message)
        com.SetWindowSubclass.argtypes = (w.HWND, proc, ptr, ptr)
        com.RemoveWindowSubclass.argtypes = (w.HWND, proc, ptr)
        com.DefSubclassProc.argtypes = args
        com.DefSubclassProc.restype = c.c_ssize_t
        u.CreateWindowExW.restype = w.HWND
        u.CreateWindowExW.argtypes = (w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,
                                     c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,w.LPVOID)
        u.DestroyWindow.argtypes = (w.HWND,)
        u.RegisterRawInputDevices.argtypes = (c.POINTER(Device),w.UINT,w.UINT)
        u.GetRawInputData.argtypes = (w.HANDLE,w.UINT,w.LPVOID,c.POINTER(w.UINT),w.UINT)
        u.GetRawInputDeviceInfoW.argtypes = (w.HANDLE,w.UINT,w.LPVOID,c.POINTER(w.UINT))
        self.packet = MousePacket()
        self.window = u.CreateWindowExW(0,"STATIC","",0,0,0,0,0,-3,None,None,None)
        if not self.window:
            raise c.WinError(c.get_last_error())
        # INPUTSINK + DEVNOTIFY: listen even while another app has focus.
        device = Device(1,2,0x2100,self.window)
        if not com.SetWindowSubclass(self.window,self.callback,1,0) or not u.RegisterRawInputDevices(
                c.byref(device),1,c.sizeof(device)):
            error = c.WinError(c.get_last_error())
            u.DestroyWindow(self.window)
            raise error

    def _message(self, hwnd, msg, wp, lp, subclass, ref):
        if msg == 0xFE:  # WM_INPUT_DEVICE_CHANGE, handles can be reused
            self.devices.pop(lp,None)
        elif msg == 0xFF:
            packet = self.packet
            size = w.UINT(c.sizeof(packet))
            count = self.user.GetRawInputData(lp,0x10000003,c.byref(packet),c.byref(size),c.sizeof(Header))
            if count == c.sizeof(packet) and packet.header.kind == 0 and packet.buttons & 5:
                self._press(packet.header.device,packet.buttons)
        return self.common.DefSubclassProc(hwnd,msg,wp,lp)

    def _press(self, handle, flags):
        if not handle:
            return
        if handle not in self.devices:
            path = c.create_unicode_buffer(1024)
            size = w.UINT(len(path))
            if self.user.GetRawInputDeviceInfoW(handle,0x20000007,path,c.byref(size)) <= 0:
                return
            self.devices[handle] = is_hub(path.value)
        if self.devices[handle]:
            play_buttons(flags,self.play)

    def close(self):
        if self.window:
            remove = Device(1,2,1,None)
            self.user.RegisterRawInputDevices(c.byref(remove),1,c.sizeof(remove))
            self.common.RemoveWindowSubclass(self.window,self.callback,1)
            self.user.DestroyWindow(self.window)
            self.window = None
