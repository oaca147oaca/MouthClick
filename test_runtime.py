"""Run with `py -3.11 -m unittest test_runtime`; no real camera or input events."""
import ast
import ctypes
import io
import json
import math
import os
import sys
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import cv2
import numpy as np
from mouthclick_runtime import (ActionAudio, FACE_POINTS, RANGES, SettingsSession,
                               atomic_save_profiles, point_pixels, validated, wave_bytes, gain_index, step_gain)
from mouthclick_runtime import BrowGestures, profile_save_name, LatestFrameCapture
from mouthclick_alignment import alignment_state

SOURCE = Path(__file__).with_name("mouthclick_mvp_opticalflow.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def isolated_app():
    mouse = Mock()
    mouse.size.return_value = (1920, 1080)
    mouse.position.return_value = (500, 500)
    native = Mock()
    native.windll.user32.GetAsyncKeyState.return_value = 0
    env = dict(os=os, sys=sys, json=json, math=math, ctypes=native, time=time, queue=queue, cv2=cv2, np=np, BrowGestures=BrowGestures, profile_save_name=profile_save_name,
               pyautogui=mouse, FACE_POINTS=FACE_POINTS, RANGES=RANGES, validated=validated,
               point_pixels=point_pixels, atomic_save_profiles=atomic_save_profiles, gain_index=gain_index, step_gain=step_gain,
               keyboard=SimpleNamespace(Key=SimpleNamespace(**{name: name for name in
                   ["esc"]+[f"f{i}" for i in range(1,13)]})))
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "cap" for t in node.targets):
            break
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CONFIG" for t in node.targets):
            env["CONFIG"] = {**env["normalize_profile"]({}), "_profile_name": "Test"}
        elif isinstance(node, (ast.Assign, ast.FunctionDef)):
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<isolated app>", "exec"), env)
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("report_status", "present_camera"):
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<isolated app>", "exec"), env)
    return env


class RuntimeTests(unittest.TestCase):
    def test_default_winks_and_optional_switch_coexist(self):
        app = self.app
        app["pointer_over_controls"] = Mock(return_value=False)
        app["execute_action"] = Mock()
        app["execute_gesture"]("wink_left")
        app["CONFIG"]["f13"] = "Click derecho"
        switch = Mock()
        switch.name = "f13"
        app["on_press"](switch)
        app["execute_gesture"]("wink_left")
        app["execute_gesture"]("wink_right")
        self.assertEqual([c.args[0] for c in app["execute_action"].call_args_list],
                         ["Click izquierdo","Click derecho"] * 2)
        self.assertEqual(app["normalize_profile"]({"wink_left":"Nada"})["wink_left"],"Nada")

    def test_hub_single_press_pause_and_probe(self):
        app = self.app
        app['CONFIG'].update(f13='Click derecho', f14='Click izquierdo')
        action = app['execute_action'] = Mock()
        first, second = Mock(), Mock()
        first.name, second.name = 'f13', 'f14'
        for key in (first, first, second):
            app['queue_hotkey'](key)
        app['process_hotkeys']()
        self.assertEqual([item.args[0] for item in action.call_args_list], ['Click derecho', 'Click izquierdo'])
        app['release_hub_key'](first)
        app['queue_hotkey'](first)
        app['process_hotkeys']()
        self.assertEqual(action.call_count, 3)
        app['PAUSED'] = True
        app['on_press'](first)
        app['PAUSED'] = False
        menu = app['main_menu_window'] = Mock()
        menu.probe_signal.return_value = True
        app['on_press'](second)
        menu.probe_signal.assert_called_once_with('f14')
        self.assertEqual(action.call_count, 3)
        menu.probe_signal.return_value = False
        app['CONFIG']['f14'] = 'Arrastrar'
        app['on_press'](second)
        action.assert_called_with('Drag toggle')

    def test_extended_wink_scale_preserves_existing_profiles(self):
        from mouthclick_runtime import WINK_LEVELS
        app = self.app
        self.assertEqual(WINK_LEVELS, app["WINK_DIFF_LEVELS"])
        self.assertEqual(WINK_LEVELS[len(WINK_LEVELS)//2], "muy estricto")
        legacy = [.78, .72, .66, .60, .54]
        self.assertEqual([app["WINK_CLOSED_RATIO_BY_LEVEL"][level] for level in WINK_LEVELS[:5]], legacy)
        ratios = [app["WINK_CLOSED_RATIO_BY_LEVEL"][level] for level in WINK_LEVELS]
        self.assertTrue(all(a > b for a, b in zip(ratios, ratios[1:])))
        for level in WINK_LEVELS:
            settings = validated(app["normalize_profile"]({"wink_diff_sens": level}))
            app["apply_runtime_settings"](settings)
            self.assertEqual(app["runtime_snapshot"]()["wink_diff_sens"], level)
            self.assertEqual(app["WINK_CLOSED_RATIO_THR"], app["WINK_CLOSED_RATIO_BY_LEVEL"][level])

    def test_camera_switch_transaction(self):
        for outcome in ("success", "open_failure", "no_frames", "save_failure", "unchanged"):
            with self.subTest(outcome=outcome):
                app = isolated_app()
                old, raw, candidate = Mock(), Mock(), Mock()
                candidate.read.return_value = (outcome != "no_frames", np.ones((2, 2)))
                clock = Mock()
                clock.monotonic.side_effect = [0, 0, 5]
                app.update(cap=old, CAMERA_INDEX=0, LatestFrameCapture=Mock(return_value=candidate),
                           open_camera=Mock(return_value=None if outcome == "open_failure" else raw),
                           save_profiles=Mock(side_effect=OSError("disk") if outcome == "save_failure" else None),
                           stop_drag=Mock(), reset_tracking=Mock(), reset_wink_calibration=Mock(), time=clock)
                config = {"camera": 0 if outcome == "unchanged" else 1}
                if outcome in ("open_failure", "no_frames", "save_failure"):
                    with self.assertRaises((ValueError, OSError)):
                        app["save_menu_profiles"]({"Test": config}, config)
                    self.assertIs(app["cap"], old)
                    self.assertEqual(app["CAMERA_INDEX"], 0)
                    old.release.assert_not_called()
                    if outcome != "open_failure": candidate.release.assert_called_once()
                    if outcome != "save_failure": app["save_profiles"].assert_not_called()
                else:
                    app["save_menu_profiles"]({"Test": config}, config)
                    app["save_profiles"].assert_called_once()
                    if outcome == "success":
                        self.assertIs(app["cap"], candidate)
                        self.assertEqual(app["CAMERA_INDEX"], 1)
                        old.release.assert_called_once()
                        app["reset_tracking"].assert_called_once()
                    else:
                        app["open_camera"].assert_not_called()
                        old.release.assert_not_called()

    def test_alignment_requires_face_center_size_and_visible_eyes(self):
        self.assertFalse(alignment_state(None)[0])
        points=[SimpleNamespace(x=.5,y=.5) for _ in range(478)]
        for index,x,y in [(10,.5,.2),(152,.5,.8),(234,.3,.5),(454,.7,.5),
                          (33,.35,.4),(133,.45,.4),(160,.38,.38),(158,.42,.38),(153,.42,.42),(144,.38,.42),
                          (362,.55,.4),(263,.65,.4),(385,.58,.38),(387,.62,.38),(373,.62,.42),(380,.58,.42)]:
            points[index]=SimpleNamespace(x=x,y=y)
        self.assertTrue(alignment_state(points)[0])
        # A smaller face at a comfortable distance remains acceptable.
        comfortable = [SimpleNamespace(x=.5+(p.x-.5)*.5, y=.57+(p.y-.5)*.5) for p in points]
        self.assertTrue(alignment_state(comfortable)[0])
        distant = [SimpleNamespace(x=.5+(p.x-.5)*.3, y=.5+(p.y-.5)*.3) for p in points]
        self.assertFalse(alignment_state(distant)[0])
        close = [SimpleNamespace(x=.5+(p.x-.5)*1.2, y=.5+(p.y-.5)*1.2) for p in points]
        self.assertFalse(alignment_state(close)[0])
        for p in points:p.x+=.2
        self.assertFalse(alignment_state(points)[0])
        for p in points:p.x-=.2
        for index in (160,158,153,144):points[index].y=.4
        self.assertFalse(alignment_state(points)[0])
    def test_tiny_alternating_camera_noise_does_not_move_cursor(self):
        app = self.app
        app["current_gray_frame"] = np.zeros((480,640),np.uint8)
        app["on_mouse"](cv2.EVENT_LBUTTONDOWN,200.,150.,None,None)
        fake = Mock(wraps=cv2)
        app["cv2"] = fake
        for i in range(100):
            delta = .16 if i%2 else -.16
            point = app["tracking_point"]+np.array([[[delta,delta]]],np.float32)
            fake.calcOpticalFlowPyrLK.return_value=(point,np.array([[1]]),None)
            app["update_optical_tracking"](app["current_gray_frame"],time.time())
        app["pyautogui"].moveTo.assert_not_called()
        # A deliberate small movement now passes instead of the previous strong damping.
        point = app["tracking_point"]+np.array([[[.24,.24]]],np.float32)
        fake.calcOpticalFlowPyrLK.return_value=(point,np.array([[1]]),None)
        app["update_optical_tracking"](app["current_gray_frame"],time.time())
        app["pyautogui"].moveTo.assert_called_once()
        app["pyautogui"].moveTo.reset_mock()
        point = app["tracking_point"]+np.array([[[1.,1.]]],np.float32)
        fake.calcOpticalFlowPyrLK.return_value=(point,np.array([[1]]),None)
        app["update_optical_tracking"](app["current_gray_frame"],time.time())
        app["pyautogui"].moveTo.assert_called_once()

    def test_release_does_not_synthesize_unpressed_right_button(self):
        app = self.app
        app["release_all_inputs"](False)
        app["pyautogui"].mouseUp.assert_called_once_with(button="left")
        app["ctypes"].windll.user32.GetAsyncKeyState.return_value = 0x8000
        app["release_all_inputs"](False)
        app["pyautogui"].mouseUp.assert_called_with(button="right")

    def test_default_profile_is_copied_on_change(self):
        base = self.app["normalize_profile"]({})
        profiles = {"Por Defecto": base, "Personalizado 1": base}
        self.assertEqual(profile_save_name(profiles,"Por Defecto",base),"Por Defecto")
        self.assertEqual(profile_save_name(profiles,"Por Defecto",{**base,"gain_x":80}),"Personalizado 2")
        self.assertNotEqual(base["gain_x"],80)

    def test_brows_require_hold_and_neutral_before_repeat(self):
        detector = BrowGestures()
        for i in range(45):
            self.assertIsNone(detector.update(1,1,i/30))
        self.assertIsNone(detector.update(1.4,1,2))
        self.assertEqual(detector.update(1.4,1,2.4), "brow_raise")
        self.assertIsNone(detector.update(1.4,1,3))
        detector.update(1,1,4)
        detector.update(.8,.8,5)
        self.assertEqual(detector.update(.8,.8,5.4), "brow_frown")
        self.assertIsNone(detector.update(.8,.8,6))

    def test_startup_prefers_saved_profile_and_allows_config(self):
        app = self.app
        app["load_profiles"] = Mock(return_value={"Octavio": {}, "Otro": {"startup_default": True,"setup_complete":True}})
        app["show_gui_menu"] = Mock(return_value={"menu": True})
        app["sys"] = SimpleNamespace(argv=["app"])
        self.assertEqual(app["startup_config"]()["_profile_name"], "Otro")
        app["load_profiles"].return_value = {"Octavio": {"setup_complete":True}}
        self.assertEqual(app["startup_config"]()["_profile_name"], "Octavio")
        app["sys"].argv.append("--config")
        self.assertEqual(app["startup_config"](), {"menu": True})
        app["load_profiles"].return_value = {"Por Defecto": {"startup_default":True}}
        self.assertEqual(app["startup_config"](), {"menu": True})
        app["sys"].argv = ["app"]
        app["load_profiles"].return_value = {"Default": {}}
        self.assertEqual(app["startup_config"](), {"menu": True})

    def test_pause_cancels_menu_again_and_blocks_right_click(self):
        app = self.app
        app["floating_keyboard_root"] = Mock()
        app["toggle_pause"]()
        app["floating_keyboard_root"].after.assert_called_once()
        app["dismiss_paused_menu"]()
        self.assertEqual(app["pyautogui"].press.call_count, 2)
        app["do_right_click"]()
        app["execute_gesture"]("wink_right")
        app["pyautogui"].click.assert_not_called()
        app["toggle_pause"]()
        app["dismiss_paused_menu"]()
        self.assertEqual(app["pyautogui"].press.call_count, 2)

    def setUp(self):
        self.app = isolated_app()
        self.current = self.app["runtime_snapshot"]()

    def test_profile_migration_and_invalid_values(self):
        p = self.app["normalize_profile"]({"sensitivity":"media-alta", "gain_x":float("nan"), "face_point":"old"})
        self.assertEqual(p["sens_x"], "alta")
        self.assertEqual(p["gain_x"],74)
        self.assertEqual(p["face_point"],"Punta de nariz")
        self.assertEqual(self.app["normalize_profile"](None)["gain_y"],52)

    def test_invalid_preview_is_atomic(self):
        apply = Mock()
        session=SettingsSession(self.current,apply,Mock())
        for value in ("", "nan", "inf", -1, 999):
            with self.assertRaises(ValueError): session.preview({"gain_x":value})
        apply.assert_not_called()
        self.assertEqual(session.values,self.current)

    def test_preview_cancel_restores_all_values(self):
        session=SettingsSession(self.current,self.app["apply_runtime_settings"],Mock())
        session.preview(dict(gain_x=77.5,gain_y=83,face_point="Pera / mentón",wink_diff_sens="sensible",
                             mouth_threshold=.07,dwell_time=1.2,dwell_radius=12,deadzone=.4,
                             smoothing=.3,stabilize=True,dwell_enabled=True,sound_enabled=False))
        self.assertEqual(self.app["REL_GAIN_X"],77.5)
        self.assertTrue(self.app["SELECTING_POINT"])
        self.assertEqual(self.app["CLICK_ARM_RATIO"],.07)
        session.cancel()
        self.assertEqual(self.app["runtime_snapshot"](),self.current)
        session.save.assert_not_called()

    def test_save_reload_preserves_other_profiles_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"profiles.json"
            original={"Test":{"camera":2,"mouth":"Doble click","custom":"preserve"},"Other":{"custom":42}}
            atomic_save_profiles(p,original)
            self.app["PROFILES_FILE"]=str(p)
            session=SettingsSession(self.current,self.app["apply_runtime_settings"],self.app["save_runtime_settings"])
            session.preview({"gain_x":87.3,"face_point":"Entrecejo"})
            session.commit()
            saved=json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(saved["Other"],original["Other"])
            self.assertEqual(saved["Test"]["custom"],"preserve")
            self.assertEqual(saved["Test"]["camera"],2)
            self.assertEqual(saved["Test"]["mouth"],"Doble click")
            self.assertNotIn("_profile_name",saved["Test"])
            loaded=self.app["normalize_profile"](saved["Test"])
            self.assertEqual(loaded["gain_x"],87.3)
            self.assertEqual(loaded["face_point"],"Entrecejo")

    def test_failed_save_allows_cancel(self):
        save=Mock(side_effect=OSError("disk full"))
        session=SettingsSession(self.current,self.app["apply_runtime_settings"],save)
        session.preview({"gain_x":90})
        with self.assertRaises(OSError): session.commit()
        self.assertFalse(session.closed)
        session.cancel()
        self.assertEqual(self.app["REL_GAIN_X"],self.current["gain_x"])

    def test_atomic_write_failure_keeps_original(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"profiles.json"
            path.write_text('{"original":true}')
            with patch("mouthclick_runtime.os.replace",side_effect=OSError("denied")):
                with self.assertRaises(OSError): atomic_save_profiles(path,{"new":1})
            self.assertEqual(path.read_text(),'{"original":true}')
            self.assertEqual(len(list(Path(folder).iterdir())),1)

    def test_four_landmarks_and_frame_clamping(self):
        landmarks=[SimpleNamespace(x=i/500,y=i/500) for i in range(478)]
        for name,index in FACE_POINTS.items():
            self.assertEqual(point_pixels(landmarks,name,640,480),(index/500*640,index/500*480))
        landmarks[1]=SimpleNamespace(x=-1,y=2)
        self.assertEqual(point_pixels(landmarks,"Punta de nariz",640,480),(0,479))

    def test_point_acquisition_does_not_move_mouse(self):
        app=self.app
        app["current_gray_frame"]=np.zeros((480,640),np.uint8)
        app["last_face_anchor"]=(200.,150.)
        app["on_mouse"](cv2.EVENT_LBUTTONDOWN,200.,150.,None,None)
        np.testing.assert_array_equal(app["tracking_point"],[[[200,150]]])
        app["pyautogui"].moveTo.assert_not_called()
        self.assertFalse(app["SELECTING_POINT"])

    def test_hidden_preview_does_not_render_or_poll_opencv(self):
        self.app["cv2"]=Mock()
        self.app["present_camera"](np.zeros((3,3,3),np.uint8),"test")
        self.app["cv2"].imshow.assert_not_called()
        self.app["cv2"].waitKey.assert_not_called()

    def test_sound_all_click_paths_and_disabled_option(self):
        app=self.app
        app["action_audio"]=Mock()
        with patch.object(time,"sleep"):
            for name in ("do_click","do_right_click","do_double_click","start_drag","stop_drag"):
                app[name]()
        self.assertEqual(app["action_audio"].play.call_count,5)
        app["action_audio"].reset_mock()
        app["execute_action"]("Click izquierdo")
        app["action_audio"].play.assert_called_once_with("Click izquierdo")
        app["SOUND_ENABLED"]=False
        app["action_audio"].reset_mock()
        app["do_click"]()
        app["action_audio"].play.assert_not_called()

    def test_shortcuts_preview_can_be_discarded(self):
        app=self.app
        session=SettingsSession(self.current,app["apply_runtime_settings"],Mock())
        app["on_press"]("f4")
        self.assertNotEqual(app["REL_GAIN_X"],self.current["gain_x"])
        session.cancel()
        self.assertEqual(app["runtime_snapshot"](),self.current)

    def test_fine_gain_shortcuts_are_monotonic_and_bounded(self):
        levels=[42.,62.,74.,88.,104.]
        for value in (5,42,65,83.4,104,177.2,400):
            self.assertGreaterEqual(step_gain(value,levels,1,8),value)
            self.assertLessEqual(step_gain(value,levels,-1,8),value)
            self.assertLessEqual(step_gain(value,levels,1,8),400)
            self.assertGreaterEqual(step_gain(value,levels,-1,8),5)

    def test_sound_worker_does_not_block_caller(self):
        started, release=threading.Event(),threading.Event()
        backend=SimpleNamespace(SND_MEMORY=4,PlaySound=lambda *args:(started.set(),release.wait(2)))
        audio=ActionAudio(backend)
        try:
            audio.play("Click izquierdo")
            self.assertTrue(started.wait(1))
            audio.play("Doble click")
            audio.play("Click derecho")
            self.assertLessEqual(audio.pending.qsize(),1)
        finally:
            audio.close()
            release.set()
            audio.worker.join(2)

    def test_release_escape_does_not_feed_back(self):
        app = self.app
        app["pyautogui"].press.side_effect = lambda key: app["ui_commands"].put("esc")
        app["release_all_inputs"](close_context_menu=True)
        app["process_hotkeys"]()
        self.assertTrue(app["ui_commands"].empty())
        app["pyautogui"].press.assert_called_once_with("esc")
        self.assertTrue(app["RUNNING"])

    def test_hotkeys_leave_time_for_ui(self):
        for _ in range(64):
            self.app["ui_commands"].put("unused")
        self.app["process_hotkeys"](limit=5)
        self.assertEqual(self.app["ui_commands"].qsize(), 59)

    def test_hotkey_queue_is_bounded_and_ignores_typing(self):
        app=self.app
        for _ in range(1000):
            app["queue_hotkey"](SimpleNamespace(char="a"))
        self.assertTrue(app["ui_commands"].empty())
        for _ in range(1000):
            app["queue_hotkey"]("f1")
        self.assertEqual(app["ui_commands"].qsize(),64)
        app["queue_hotkey"]("f12")
        keys=[app["ui_commands"].get_nowait() for _ in range(64)]
        self.assertEqual(keys[-1],"f12")

    def test_capture_keeps_latest_frame_and_stops(self):
        class Camera:
            count=0
            released=False
            def read(self):
                time.sleep(.002)
                self.count+=1
                return True,self.count
            def release(self):
                self.released=True
        camera=Camera()
        capture=LatestFrameCapture(camera)
        try:
            ok,first=capture.read()
            self.assertTrue(ok)
            time.sleep(.04)
            ok,last=capture.read()
            self.assertGreater(last,first+1)
            self.assertLessEqual(camera.count-last,1)
        finally:
            capture.release()
        self.assertTrue(camera.released)
        self.assertFalse(capture.worker.is_alive())
        self.assertIsNone(capture.latest)

    def test_pause_resume_and_exit(self):
        app = self.app
        app["floating_actions_root"] = Mock()
        app["toggle_pause"]()
        self.assertTrue(app["PAUSED"])
        app["floating_actions_root"].set_paused.assert_called_with(True)
        app["toggle_pause"]()
        self.assertFalse(app["PAUSED"])
        self.assertTrue(app["RUNNING"])
        app["request_exit"]()
        self.assertFalse(app["RUNNING"])
        app["pyautogui"].press.assert_called_once_with("esc")

    def test_gesture_fixes_bubble_without_clicking_desktop(self):
        app = self.app
        bubble = Mock(moving=True)
        app["floating_actions_root"] = bubble
        app["GESTURE_ACTIONS"]["wink_left"] = "Click izquierdo"
        app["execute_gesture"]("wink_left")
        bubble.stop_moving.assert_called_once()
        app["pyautogui"].click.assert_not_called()

    def test_rest_prompt_timeout_and_explicit_resume(self):
        app = self.app
        app["ConfirmAction"] = Mock(side_effect=lambda *args: Mock())
        app["DWELL_ENABLED"] = True
        app["GESTURE_ACTIONS"]["mouth"] = "Click izquierdo"
        with patch.object(time, "monotonic", return_value=10) as clock:
            app["toggle_pause"]()
            app["update_rest_prompt"]()
            self.assertIsNone(app["rest_prompt"])
            clock.return_value = 310
            app["update_rest_prompt"]()
            dialog = app["rest_prompt"]
            dialog.winfo_containing.return_value = dialog.accept_button
            app["answer_rest_prompt"](None, 1)
            app["answer_rest_prompt"](None, 20)
            dialog.accept_button.invoke.assert_not_called()
            clock.return_value = 340
            app["update_rest_prompt"]()
            self.assertTrue(app["PAUSED"])
            self.assertIsNone(app["rest_prompt"])
            clock.return_value = 640
            app["update_rest_prompt"]()
            dialog = app["rest_prompt"]
            dialog.winfo_containing.return_value = None
            app["answer_rest_prompt"]("mouth", 22)
            dialog.accept_button.invoke.assert_not_called()
            dialog.winfo_containing.return_value = dialog.accept_button
            dialog.accept_button.invoke.side_effect = app["ConfirmAction"].call_args.args[-1]
            app["answer_rest_prompt"]("mouth", 23)
            self.assertFalse(app["PAUSED"])
            self.assertIsNone(app["rest_prompt"])
            app["pyautogui"].click.assert_not_called()

    def test_confirmation_defers_pause_and_exit(self):
        app = self.app
        dialog = Mock()
        dialog.winfo_exists.return_value = False
        app["ConfirmAction"] = Mock(return_value=dialog)
        app["on_press"]("f11")
        self.assertFalse(app["PAUSED"])
        app["ConfirmAction"].call_args.args[-1]()
        self.assertTrue(app["PAUSED"])
        app["on_press"]("f11")
        self.assertFalse(app["PAUSED"])
        app["on_press"]("f12")
        self.assertTrue(app["RUNNING"])
        app["ConfirmAction"].call_args.args[-1]()
        self.assertFalse(app["RUNNING"])

    def test_typing_m_and_b_does_not_open_camera_or_hide_bubble(self):
        app = self.app
        app["toggle_camera_window"] = Mock()
        app["toggle_floating_actions"] = Mock()
        for char in "mMbB":
            app["on_press"](SimpleNamespace(char=char))
        app["toggle_camera_window"].assert_not_called()
        app["toggle_floating_actions"].assert_not_called()
        self.assertFalse(app["CAMERA_VISIBLE"])

    def test_bubble_action_only_shows(self):
        app = self.app
        bubble = Mock()
        app["floating_actions_root"] = bubble
        for _ in range(2):
            app["toggle_floating_actions"]()
        self.assertTrue(app["FLOATING_ACTIONS_VISIBLE"])
        self.assertEqual(bubble.deiconify.call_count, 2)
        bubble.withdraw.assert_not_called()

    def test_drag_mode_repeated_pickup_drop_and_disable(self):
        app = self.app
        app["action_debounced"] = Mock(return_value=False)
        app["GESTURE_ACTIONS"]["wink_left"] = "Click izquierdo"
        app["toggle_drag_mode"]()
        for _ in range(2):
            app["execute_gesture"]("wink_left")
            self.assertTrue(app["drag_active"])
            app["execute_gesture"]("wink_left")
            self.assertFalse(app["drag_active"])
            self.assertTrue(app["drag_mode"])
        app["execute_gesture"]("wink_left")
        app["toggle_drag_mode"]()
        self.assertFalse(app["drag_active"])
        app["execute_gesture"]("wink_left")
        app["pyautogui"].click.assert_called_once()

    def test_office_and_controls_keep_normal_click(self):
        app = self.app
        app["action_debounced"] = Mock(return_value=False)
        original = dict(app["GESTURE_ACTIONS"])
        app["toggle_drag_mode"]()
        app["toggle_office_mode"]()
        self.assertFalse(app["drag_mode"])
        app["execute_gesture"]("wink_left")
        app["pyautogui"].hotkey.assert_called_with("ctrl", "c")
        app["execute_gesture"]("wink_right")
        app["pyautogui"].hotkey.assert_called_with("ctrl", "v")
        app["execute_gesture"]("mouth")
        app["pointer_over_controls"] = Mock(return_value=True)
        app["execute_gesture"]("wink_right")
        self.assertEqual(app["pyautogui"].hotkey.call_count, 2)
        self.assertEqual(app["pyautogui"].click.call_count, 2)
        app["toggle_office_mode"]()
        self.assertEqual(original, app["GESTURE_ACTIONS"])
        app["toggle_drag_mode"]()
        app["execute_action"]("Drag toggle")
        self.assertFalse(app["drag_active"])
        app["execute_action"]("Click derecho")
        self.assertEqual(app["pyautogui"].click.call_count, 4)

    def test_sound_is_valid_wav(self):
        with wave.open(io.BytesIO(wave_bytes([(880,90)]))) as wav:
            self.assertEqual(wav.getnchannels(),1)
            self.assertEqual(wav.getsampwidth(),2)
            self.assertGreater(wav.getnframes(),1900)

    def test_loop_face_loss_and_reacquisition_without_preview(self):
        app=self.app
        face=SimpleNamespace(landmark=[SimpleNamespace(x=.5,y=.5) for _ in range(478)])
        outcomes=[[],[face],[face],[],[face]]
        app["face_mesh"]=SimpleNamespace(process=Mock(side_effect=[SimpleNamespace(multi_face_landmarks=x) for x in outcomes]))
        app["cap"]=SimpleNamespace(read=Mock(return_value=(True,np.zeros((480,640,3),np.uint8))))
        app["detect_gesture"]=Mock(return_value=None)
        app["update_optical_tracking"]=Mock()
        app["report_status"]=Mock()
        app["DWELL_ENABLED"]=True
        app["last_move_time"]=0
        ticks=[]
        def tick():
            ticks.append(1)
            if len(ticks)>len(outcomes): app["RUNNING"]=False
        app["update_floating_keyboard"]=tick
        loop=next(n.body[0] for n in TREE.body if isinstance(n,ast.Try) and isinstance(n.body[0],ast.While))
        exec(compile(ast.Module(body=[loop],type_ignores=[]),"<simulated frames>","exec"),app)
        # Only one continuous tracking step; the first/reacquired frames initialize without moving.
        self.assertEqual(app["update_optical_tracking"].call_count,1)
        app["pyautogui"].moveTo.assert_not_called()
        app["pyautogui"].click.assert_not_called()
        self.assertEqual(app["face_mesh"].process.call_count,5)
        self.assertFalse(app["SELECTING_POINT"])

    def test_optical_tracking_moves_within_screen(self):
        app=self.app
        app["current_gray_frame"]=np.zeros((480,640),np.uint8)
        app["last_face_anchor"]=(200.,150.)
        app["on_mouse"](cv2.EVENT_LBUTTONDOWN,200.,150.,None,None)
        fake=Mock(wraps=cv2)
        fake.calcOpticalFlowPyrLK.return_value=(np.array([[[201.,151.]]],np.float32),np.array([[1]]),None)
        app["cv2"]=fake
        app["update_optical_tracking"](app["current_gray_frame"],time.time())
        app["pyautogui"].moveTo.assert_called_once()
        x,y=app["pyautogui"].moveTo.call_args.args
        self.assertTrue(500<x<640 and 500<y<640)


if __name__ == "__main__":
    unittest.main()
