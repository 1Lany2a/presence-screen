"""System tray icon: status, pause, immediate test, quit."""

from __future__ import annotations

from .i18n import tr

import logging
import os
from typing import Callable

import pystray
from .icon import draw
from .visual import system_theme

from .controller import PresenceController, State
from .settings import GEARS, RATES

log = logging.getLogger(__name__)

_COLORS = {
    State.PRESENT: (46, 204, 113),
    State.ABSENT: (241, 196, 15),
    State.CONCEALING: (241, 196, 15),
    State.HIDDEN: (110, 110, 110),
    State.DISARMED: (231, 76, 60),
    State.STARTING: (52, 152, 219),
}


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
        self.theme = controller.cfg.get("app", {}).get("theme") or system_theme()
        if settings:
            settings.on_theme = self._set_theme
        self.icon = pystray.Icon(
            "presence_screen",
            draw(self.theme == "dark", 64, (52, 152, 219)),
            tr("人走屏灭｜启动中"),
            menu=self._menu(),
        )

    # -- menu --------------------------------------------------------------
    def _menu(self) -> pystray.Menu:
        gears = tuple(
            pystray.MenuItem(
                tr(label),
                self._make_gear_setter(seconds),
                checked=self._make_gear_check(seconds),
                radio=True,
            )
            for label, seconds in GEARS
        )
        rates = tuple(
            pystray.MenuItem(
                tr(f"{label} 次/秒"),
                self._make_rate_setter(seconds),
                checked=self._make_rate_check(seconds),
                radio=True,
            )
            for label, seconds in RATES
        )
        items = [
            pystray.MenuItem(self._status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                tr("关闭屏幕"),
                lambda: self._set_action("off"),
                checked=lambda item: self.controller.action == "off",
                radio=True,
            ),
            pystray.MenuItem(
                tr("模糊屏幕"),
                lambda: self._set_action("blur"),
                checked=lambda item: self.controller.action == "blur",
                radio=True,
            ),
            pystray.MenuItem(
                tr("距离模糊"),
                lambda: self._set_action("distance"),
                checked=lambda item: self.controller.action == "distance",
                enabled=lambda item: self.controller.camera_ok,
                radio=True,
            ),
            pystray.MenuItem(tr("离开倒计时"), pystray.Menu(*gears),
                             enabled=lambda item: self.controller.action != "distance"),
            pystray.MenuItem(tr("检测频率"), pystray.Menu(*rates)),
            pystray.MenuItem(
                tr("人脸自动恢复"),
                self._toggle_auto_restore,
                checked=lambda item: self.controller.auto_restore,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(tr("暂停 30 分钟"), lambda: self.controller.pause(30 * 60)),
            pystray.MenuItem(tr("暂停 2 小时"), lambda: self.controller.pause(2 * 3600)),
            pystray.MenuItem(tr("暂停到退出"), lambda: self.controller.pause(None)),
            pystray.MenuItem(tr("恢复"), lambda: self.controller.resume()),
            pystray.Menu.SEPARATOR,
        ]
        if self.settings is not None:
            items.append(pystray.MenuItem(tr("打开设置…"), lambda: self.settings.open(), default=True))
        if self.preview is not None:
            items.append(
                pystray.MenuItem(
                    lambda item: tr("关闭预览窗口" if self.preview.is_open() else "打开预览窗口（看判定范围）"),
                    lambda: self.preview.toggle(),
                )
            )
        items.extend(
            [
                pystray.MenuItem(tr("立即测试遮盖（3 秒后恢复）"), self._force_cover),
                pystray.MenuItem(tr("打开日志文件夹"), self._open_logs),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(tr("退出"), self._quit),
            ]
        )
        return pystray.Menu(*items)

    def _make_gear_check(self, seconds: float):
        return lambda item: abs(self.controller.absence_seconds - seconds) < 0.0001

    def _make_rate_check(self, seconds: float):
        return lambda item: abs(self.controller.interval - seconds) < 0.0001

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
        mode = {"off": "关闭屏幕", "distance": "距离模糊"}.get(self.controller.action, "模糊屏幕")
        return tr(f"{mode} · {self.controller.status_text()}")

    def _force_cover(self) -> None:
        if self.dry_run:
            log.info("[dry-run] 托盘请求立即遮盖，未执行")
            return
        self.controller.request_cover_test()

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
    def _set_theme(self, theme):
        self.theme = theme
        self.update(self.controller.state, self.controller.detail)

    def update(self, state: State, detail: str) -> None:
        color = _COLORS.get(state, (52, 152, 219))
        paused = self.controller.paused
        try:
            self.icon.icon = draw(self.theme == "dark", 64, color, paused)
            self.icon.title = tr("人走屏灭") + " · " + tr(self.controller.status_text())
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
