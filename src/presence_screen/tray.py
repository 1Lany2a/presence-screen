"""System tray icon: status, pause, immediate test, quit."""

from __future__ import annotations

import logging
import os
import threading
from typing import Callable

import pystray
from PIL import Image, ImageDraw

from . import screen
from .controller import PresenceController, State

log = logging.getLogger(__name__)

_COLORS = {
    State.PRESENT: (46, 204, 113),
    State.ABSENT: (241, 196, 15),
    State.HIDDEN: (110, 110, 110),
    State.DISARMED: (231, 76, 60),
    State.STARTING: (52, 152, 219),
}


def _make_image(color: tuple[int, int, int], paused: bool) -> Image.Image:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 60, 60), fill=(28, 30, 34, 255))
    draw.ellipse((14, 14, 50, 50), fill=color + (255,))
    if paused:
        draw.rectangle((24, 18, 30, 46), fill=(255, 255, 255, 255))
        draw.rectangle((34, 18, 40, 46), fill=(255, 255, 255, 255))
    return image


class Tray:
    def __init__(
        self,
        controller: PresenceController,
        log_dir: str,
        on_quit: Callable[[], None],
        dry_run: bool = False,
        settings=None,
        persist: Callable[[str, float], None] | None = None,
        preview=None,
    ) -> None:
        self.controller = controller
        self.log_dir = log_dir
        self.on_quit = on_quit
        self.dry_run = dry_run
        self.settings = settings
        self.persist = persist
        self.preview = preview
        self.icon = pystray.Icon(
            "presence_screen",
            _make_image((52, 152, 219), False),
            "人走屏灭｜启动中",
            menu=self._menu(),
        )

    # -- menu --------------------------------------------------------------
    def _menu(self) -> pystray.Menu:
        gears = tuple(
            pystray.MenuItem(
                label,
                self._make_gear_setter(seconds),
                checked=self._make_gear_check(seconds),
                radio=True,
            )
            for label, seconds in (
                ("10 秒", 10.0),
                ("30 秒", 30.0),
                ("1 分钟", 60.0),
                ("5 分钟", 300.0),
            )
        )
        rates = tuple(
            pystray.MenuItem(
                label,
                self._make_rate_setter(seconds),
                checked=self._make_rate_check(seconds),
                radio=True,
            )
            for label, seconds in (
                ("4 次/秒", 0.25),
                ("2 次/秒", 0.5),
                ("1 次/秒", 1.0),
            )
        )
        items = [
            pystray.MenuItem(self._status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "无人时：关闭屏幕",
                lambda: self._set_action("off"),
                checked=lambda item: self.controller.action == "off",
                radio=True,
            ),
            pystray.MenuItem(
                "无人时：模糊屏幕",
                lambda: self._set_action("blur"),
                checked=lambda item: self.controller.action == "blur",
                radio=True,
            ),
            pystray.MenuItem(
                "按距离模糊",
                lambda: self._set_action("distance"),
                checked=lambda item: self.controller.action == "distance",
                radio=True,
            ),
            pystray.MenuItem("判定时间", pystray.Menu(*gears)),
            pystray.MenuItem("刷新频率", pystray.Menu(*rates)),
            pystray.MenuItem(
                "有人时自动恢复屏幕",
                self._toggle_auto_restore,
                checked=lambda item: self.controller.auto_restore,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("暂停 30 分钟", lambda: self.controller.pause(30 * 60)),
            pystray.MenuItem("暂停 2 小时", lambda: self.controller.pause(2 * 3600)),
            pystray.MenuItem("暂停到退出", lambda: self.controller.pause(None)),
            pystray.MenuItem("恢复", lambda: self.controller.resume()),
            pystray.Menu.SEPARATOR,
        ]
        if self.settings is not None:
            items.append(pystray.MenuItem("打开设置…", lambda: self.settings.open(), default=True))
        if self.preview is not None:
            items.append(
                pystray.MenuItem(
                    lambda item: "关闭预览窗口" if self.preview.is_open() else "打开预览窗口（看判定范围）",
                    lambda: self.preview.toggle(),
                )
            )
        items.extend(
            [
                pystray.MenuItem("立即测试遮盖（3 秒后恢复）", self._force_cover),
                pystray.MenuItem("打开日志文件夹", self._open_logs),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出", self._quit),
            ]
        )
        return pystray.Menu(*items)

    def _make_gear_check(self, seconds: float):
        return lambda item: abs(self.controller.absence_seconds - seconds) < 0.5

    def _make_rate_check(self, seconds: float):
        return lambda item: abs(self.controller.interval - seconds) < 0.02

    def _make_rate_setter(self, seconds: float):
        def _set() -> None:
            self.controller.set_interval(seconds)
            self._persist()

        return _set

    def _make_gear_setter(self, seconds: float):
        def _set() -> None:
            self.controller.set_absence_seconds(seconds)
            self._persist()

        return _set

    def _set_action(self, action: str) -> None:
        self.controller.set_action(action)
        self._persist()

    def _toggle_auto_restore(self) -> None:
        self.controller.set_auto_restore(not self.controller.auto_restore)
        self._persist()

    def _persist(self) -> None:
        if self.persist is not None:
            try:
                self.persist(
                    action=self.controller.action,
                    absence_seconds=self.controller.absence_seconds,
                    auto_restore=self.controller.auto_restore,
                    interval_sec=self.controller.interval,
                )
            except TypeError:  # older callback signature
                self.persist(self.controller.action, self.controller.absence_seconds)
            except Exception:  # pragma: no cover
                log.warning("保存配置失败", exc_info=True)

    def _status_text(self, _item: object = None) -> str:
        mode = {"off": "关屏", "distance": "按距离模糊"}.get(self.controller.action, "模糊")
        return f"状态：{self.controller.status_text()}｜无人时{mode}"

    def _force_cover(self) -> None:
        if self.dry_run:
            log.info("[dry-run] 托盘请求立即遮盖，未执行")
            return
        if self.controller.action in ("blur", "distance"):
            overlay = self.controller.overlay
            if overlay is not None and overlay.show():
                log.info("托盘自检：已模糊，3 秒后恢复")
                threading.Timer(3.0, overlay.hide).start()
            else:
                log.warning("托盘自检：模糊遮罩显示失败")
            return
        if screen.monitor_off():
            log.info("托盘自检：已关屏，3 秒后自动唤醒")
            threading.Timer(3.0, screen.wake_display).start()
        else:
            log.warning("托盘自检：关屏广播失败")

    def _open_logs(self) -> None:
        try:
            os.startfile(self.log_dir)  # type: ignore[attr-defined]
        except OSError:
            log.warning("无法打开日志目录: %s", self.log_dir)

    def _quit(self) -> None:
        log.info("收到退出请求")
        self.on_quit()
        self.icon.stop()

    # -- lifecycle ---------------------------------------------------------
    def update(self, state: State, detail: str) -> None:
        color = _COLORS.get(state, (52, 152, 219))
        paused = self.controller.paused
        if paused:
            color = (155, 89, 182)
        try:
            self.icon.icon = _make_image(color, paused)
            self.icon.title = f"人走屏灭｜{self.controller.status_text()}"
            self.icon.menu = self._menu()
            self.icon.update_menu()
        except Exception:  # pragma: no cover - UI best effort
            log.debug("tray update failed", exc_info=True)

    def run(self) -> None:
        self.icon.run(self._setup)

    def _setup(self, icon: pystray.Icon) -> None:
        icon.visible = True
        self.update(self.controller.state, self.controller.detail)
        log.info("托盘已就绪（若看不到图标，点任务栏 ^ 展开，或在“任务栏设置-其他系统托盘图标”里打开）")
