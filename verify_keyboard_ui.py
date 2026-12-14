import tkinter as tk
from unittest.mock import Mock
from test_runtime import isolated_app
from mouthclick_ui import style_floating, COLORS
app=isolated_app()
app.update(tk=tk, style_floating=style_floating, centered_geometry=lambda w,h,**kw:f'{w}x{h}+0+0', make_window_no_activate=Mock(), FLOATING_KEYBOARD_VISIBLE=True)
root=app['create_floating_keyboard']()
assert root is not None
try:
    root.update()
    def children(w):
        for c in w.winfo_children():
            yield c
            yield from children(c)
    keys={w.cget('text'):w for w in children(root) if isinstance(w,tk.Button)}
    app['floating_keyboard_buffer_var'].set('Texto conservado')
    w,h=root.winfo_width(),root.winfo_height()
    keys['Alto +'].invoke();root.update()
    assert root.winfo_width()==w and root.winfo_height()>h
    h=root.winfo_height()
    root.geometry('+160+0');root.update()
    right=root.winfo_x()+root.winfo_width()
    button_x=keys['Ancho +'].winfo_rootx()
    keys['Ancho +'].invoke();root.update()
    assert root.winfo_height()==h and root.winfo_width()>w
    assert root.winfo_x()+root.winfo_width()==right
    assert keys['Ancho +'].winfo_rootx()==button_x
    keys['Ancho -'].invoke();root.update()
    assert root.winfo_width()==w
    assert keys['Ancho +'].winfo_rootx()==button_x
    root.geometry('+0+0');root.update()
    button_x=keys['Ancho +'].winfo_rootx()
    keys['Ancho +'].invoke();root.update()
    assert root.winfo_width()==w
    assert keys['Ancho +'].winfo_rootx()==button_x
    assert app['floating_keyboard_buffer_var'].get()=='Texto conservado'
    q=keys['Q'];q.event_generate('<Enter>');root.update()
    assert q.cget('background')==COLORS['red']
    q.event_generate('<Leave>');root.update()
    assert q.cget('background')==COLORS['input']
    assert app['floating_keyboard_root'] is root
    print('PASS: independent width/height, preserved root/buffer, key hover')
finally:
    root.destroy()
