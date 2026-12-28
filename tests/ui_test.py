"""Exercise the real Tk panel without moving the cursor or using any personal data."""

import copy
import ctypes
import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from presence_screen.blur import BlurOverlay
from presence_screen.config import DEFAULTS
from presence_screen.controller import PresenceController, State
from presence_screen.distance import DistanceTracker
from presence_screen.detector import Box
from presence_screen.face import FaceDetector
from presence_screen.first_run import _ProgressWindow, ensure_models
from presence_screen.hud import WatchHud
from presence_screen.preview import PreviewWindow
from presence_screen.settings import HEIGHT, WIDTH, SettingsWindow
from presence_screen.tray import Tray


def capture(root, path):
    """Print only the app client area, including on an occluded desktop."""
    root.update()
    w, h = root.winfo_width(), root.winfo_height()
    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    hwnd = root.winfo_id()
    dc = user.GetDC(hwnd)
    memory = gdi.CreateCompatibleDC(dc)
    bitmap = gdi.CreateCompatibleBitmap(dc, w, h)
    old = gdi.SelectObject(memory, bitmap)
    try:
        assert user.PrintWindow(hwnd, memory, 3)
        buf = ctypes.create_string_buffer(w*h*4)
        assert gdi.GetBitmapBits(bitmap, len(buf), buf) == len(buf)
        Image.frombytes("RGB", (w, h), buf.raw, "raw", "BGRX").save(path)
    finally:
        gdi.SelectObject(memory, old)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(hwnd, dc)


def click(widget):
    widget.update()
    for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
        widget.event_generate(event, x=5, y=5)
        widget.update()


def check_windows(root, controller):
    camera = Mock(fps=5)
    frame = np.full((480, 640, 3), (74, 66, 62), np.uint8)
    camera.latest.return_value = frame, 1
    with patch.object(Path, "exists", return_value=True):
        detector = FaceDetector(Path("unused"))
    detector.last_faces = [
        SimpleNamespace(box=Box(233, 154, 407, 326, .98, True, .02, 0)),
        SimpleNamespace(box=Box(19, 82, 125, 204, .88, False, .5, 28)),
    ]
    controller.detector = detector
    controller.frontal_count = 1
    controller.detail = "检测到人"
    controller._camera_ok = True
    preview = PreviewWindow(camera, controller)
    preview.dispatch = Mock()
    preview.open()
    preview.sync(root)
    view = preview._view
    assert view.photo is not None and view.last_frame == 1
    photo = view.photo
    view.refresh()
    assert view.photo is photo
    original = view.mask_key
    preview.show_angle(10)
    root.after(55, root.quit)
    root.mainloop()
    assert view.mask_key != original and view.last_frame == 1
    preview.show_angle(None)
    root.update()
    x = view.window.winfo_rootx()
    view.view.event_generate("<ButtonPress-1>", x=180, y=180)
    view.view.event_generate("<B1-Motion>", x=196, y=180)
    view.view.event_generate("<ButtonRelease-1>", x=196, y=180)
    root.update()
    assert view.window.winfo_rootx() == x+16
    preview.recolor("dark")
    assert preview._view is view and view.window.winfo_ismapped()
    assert np.all(frame == (74, 66, 62))
    if len(sys.argv) > 1:
        capture(view.window, Path(sys.argv[1]) / "preview.png")
    camera.latest.return_value = (None, 1)
    view.refresh()
    assert view.photo is None
    preview.close()
    preview.sync(root)
    assert preview._view is None
    hud = WatchHud()._render("有 2 个人正对着你的屏幕")
    assert hud.shape[2] == 4
    hint = Image.new("RGBA", (960, 300), "#eeeeee")
    BlurOverlay()._draw_hint(hint, "已离开 · 动一下鼠标或按键恢复")
    assert np.asarray(hint)[:, :, 0].min() < 60
    if len(sys.argv) > 1:
        Image.fromarray(hud[:, :, [2, 1, 0, 3]]).save(Path(sys.argv[1]) / "notice.png")


def check_progress():
    window = _ProgressWindow("人走屏灭 · 首次运行", "light")
    window.set("正在下载本人识别模型（18.0 / 36.9 MB）  第 2 次尝试", 18, 37)
    if len(sys.argv) > 1:
        capture(window.root, Path(sys.argv[1]) / "progress.png")
    click(window.cancel)
    assert window.cancelled.is_set() and not window.cancel.enabled
    window.close()
    with patch("presence_screen.models.missing", side_effect=lambda _, files: files), \
         patch("presence_screen.models.download") as download:
        assert ensure_models(DEFAULTS)
        assert download.call_count == 2


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    cfg = copy.deepcopy(DEFAULTS)
    cfg["app"]["theme"] = "light"
    controller = PresenceController(
        cfg, None, SimpleNamespace(max_angle_deg=25, last_faces=[]), dry_run=True,
        owner_store=SimpleNamespace(enrolled=False, created=""), recognizer=object(),
        distance=DistanceTracker(None),
    )
    controller.state = State.PRESENT
    preview = Mock()
    preview.is_open.return_value = False
    panel = SettingsWindow(controller, cfg, Path("unused"), "", Mock(), preview)
    root = panel._root = tk.Tk()
    root.withdraw()
    root.report_callback_exception = lambda _, exc, tb: errors.append(exc)
    errors = []
    saved = {}

    def snapshot(name):
        root.update()
        root.after(250, root.quit)
        root.mainloop()
        root.update()
        assert root.overrideredirect()
        assert not errors, errors
        assert root.winfo_width() == panel.ui.px(WIDTH)
        assert root.winfo_height() == panel.ui.px(HEIGHT)
        if len(sys.argv) > 1:
            out = Path(sys.argv[1])
            out.mkdir(parents=True, exist_ok=True)
            capture(root, out / (name + ".png"))

    def save(_, data):
        saved.update(copy.deepcopy(data))

    with patch("presence_screen.settings.save_config", save):
        panel._build(root, 1)
        root.deiconify()
        root.focus_force()
        snapshot("settings")
        unmaps = []
        root.bind("<Unmap>", lambda e: unmaps.append(1) if e.widget is root else None)
        panel.ui.animate = True
        start = root.winfo_rootx()
        panel.frame.event_generate("<ButtonPress-1>", x=100, y=26)
        panel.frame.event_generate("<B1-Motion>", x=116, y=26)
        panel.frame.event_generate("<ButtonRelease-1>", x=116, y=26)
        root.update()
        assert root.winfo_rootx() == start + 16
        group = panel._groups[0][1]
        click(group.buttons[300])
        root.after(45, root.quit)
        root.mainloop()
        assert 0 < group.position < group.target
        click(group.buttons[10])
        snapshot("reverse")
        assert group.position == 0 and group._motion is None
        assert group.buttons[10].winfo_x() == group.buttons[10].winfo_y()
        click(panel._modes["blur"])
        assert panel._modes["blur"].master._motion
        click(panel._groups[0][1].buttons[60])
        assert controller.action == saved["behavior"]["action"] == "blur"
        assert controller.absence_seconds == saved["behavior"]["absence_seconds"] == 60
        entry = panel._entries[0].entry
        entry.focus_force()
        root.update()
        entry.delete(0, "end")
        entry.insert(0, "37")
        panel._refresh_status()
        assert entry.get() == "37"
        entry.event_generate("<Return>")
        root.update()
        assert controller.absence_seconds == saved["behavior"]["absence_seconds"] == 37
        assert not any(btn.active for btn in panel._groups[0][1].buttons.values())
        entry.focus_force()
        root.update()
        entry.delete(0, "end")
        entry.insert(0, "invalid")
        entry.event_generate("<Return>")
        root.update()
        assert entry.get() == "37"
        click(panel._groups[1][1].buttons[2])
        assert controller.input_guard == saved["behavior"]["input_guard_seconds"] == 2
        click(panel._groups[2][1].buttons[0.2])
        assert controller.interval == saved["detector"]["interval_sec"] == 0.2
        panel._angle.event_generate("<ButtonPress-1>", x=210, y=15)
        panel._angle.event_generate("<ButtonRelease-1>", x=210, y=15)
        root.update()
        assert controller.detector.max_angle_deg == saved["detector"]["face"]["max_angle_deg"] > 40
        tray = Tray(controller, "", Mock(), True, panel, preview=preview)
        tray._set_action("off")
        tray._make_gear_setter(10)()
        panel._refresh_status()
        assert panel._modes["off"].active and panel._groups[0][1].buttons[10].active
        click(panel._modes["distance"])
        controller._apply_action_change()
        assert not next(i for i in tray.icon.menu if i.text in ("离开倒计时", "Away delay")).enabled
        snapshot("calibrate")
        click(panel._calibrate)
        assert panel._calibration_result
        controller.detector.last_faces = [SimpleNamespace(frontal=True, box=SimpleNamespace(x1=5, x2=125))]
        click(panel._calibrate)
        assert controller.distance.calibrated
        click(panel._preview_level)
        controller._sync_level_preview()
        controller.detector.last_faces[0].box.x2 = 75
        controller._apply_distance_blur(None, 0)
        panel._refresh_status()
        assert controller.preview_seconds and controller.distance_level == 3
        snapshot("level-preview")
        click(panel._tabs["privacy"])
        assert not controller.preview_seconds
        controller._sync_level_preview()
        click(panel._modes["off"])
        controller._apply_action_change()
        controller.detail = "检测到人"
        click(panel._tabs["privacy"])
        snapshot("privacy-light")
        click(panel._modes["distance"])
        click(panel._theme_btn)
        snapshot("distance")
        assert not unmaps
        click(panel._tabs["privacy"])
        assert panel._restore._motion is None and panel._multi._motion is None
        snapshot("privacy")
        assert panel._underline.winfo_x() == panel.ui.px(140)
        click(panel._multi)
        assert not controller.multi_notice and not saved["people"]["multi_notice"]
        click(panel._enroll)
        assert controller.enrolling
        click(panel._enroll)
        assert not controller.enrolling
        controller.owner.enrolled = True
        controller.enroll_result = ""
        controller.owner.created = "2026-12-11 12:34:56"
        panel._refresh_status()
        click(panel._owner_switch)
        assert not controller.require_owner and not saved["recognition"]["require_owner"]
        click(panel._restore)
        assert not controller.auto_restore and not panel._owner_switch.enabled
        click(panel._pause_btn)
        assert controller.paused
        click(panel._pause_btn)
        assert not controller.paused
        click(panel._preview_btn)
        preview.toggle.assert_called_once()
        click(panel._theme_btn)
        snapshot("owner")
        panel.frame.destroy()
        panel._body = None
        panel._build(root, 1.5)
        snapshot("scaled")
        click(panel._modes["off"])
        controller._camera_ok = False
        controller.camera_warning = "画面太暗 / 摄像头被遮挡 · 键鼠空闲 2 秒后关屏"
        panel._refresh_status()
        assert not panel._modes["distance"].enabled
        snapshot("camera")
        card = panel._modes["off"]
        assert card.coords(card.marker) == [0, panel.ui.px(4)]
        click(panel._theme_btn)
        snapshot("dark")
        assert not errors, errors
        check_windows(root, controller)
        with patch.object(root, "after"):
            panel.close()
            panel._pump()
            root.update()
            assert panel.frame is None and root.state() == "withdrawn"
            panel.open()
            panel._pump()
            root.update()
            assert root.state() == "normal" and panel._modes["off"].active
            assert not errors, errors
        root.destroy()
    check_progress()
    print("OK: landscape, presets, entry, slider, tray sync, calibration, owner, pause, preview and themes")


if __name__ == "__main__":
    main()
