"""小橘第五版 · 自然坐姿校准与本地测试面板。"""

from cat_ui import CatPanel
from reminder import Reminder
from PyQt6.QtGui import QCursor
from review_panel import DebugPreviewWindow
import argparse
import gc
from pathlib import Path
import sys

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QApplication,
    QSystemTrayIcon,
)

from posture_engine import (
    BASE_DIR,
    DATA_DIR,
    CalibrationGuideOverlay,
    DailyStatsStore,
    DorsoPostureOverlay,
    PostureWorker,
    SingleInstanceGuard,
    Win32HotkeyFilter,
    get_autostart_enabled,
    load_config,
    safe_log,
    save_config,
    set_autostart_enabled,
    show_already_running_notice,
)
from xiaoju_pet import XiaoJuAtlas, XiaoJuPetWidget, create_xiaoju_tray_icon

SCALE_LABELS = {
    2: "2× 小巧（64px，推荐）",
    3: "3× 适中（96px）",
    4: "4× 偏大（128px）",
}


class XiaoJuAppController:
    """统一管理桌宠小橘、体态检测线程、渐进柔暗遮罩、自然坐姿校准引导与系统托盘。"""

    def __init__(self, app: QApplication, no_camera: bool = False) -> None:
        self._app = app
        self._no_camera = no_camera
        self._cleaned_up = False
        self._paused = False
        self._pet_user_visible = True
        self._last_state = ("good", "", 0, False)
        self._last_hide_for_fullscreen = False

        DATA_DIR.mkdir(exist_ok=True)
        self._cfg = load_config()
        self.chime = Reminder(self._app, self._cfg)
        self._stats = DailyStatsStore()
        self._atlas = XiaoJuAtlas(BASE_DIR / "assets")

        self._icons = {
            "normal": create_xiaoju_tray_icon(self._atlas, "#22C55E"),
            "warning": create_xiaoju_tray_icon(self._atlas, "#F59E0B"),
            "alert": create_xiaoju_tray_icon(self._atlas, "#EF4444"),
            "paused": create_xiaoju_tray_icon(self._atlas, "#94A3B8"),
            "error": create_xiaoju_tray_icon(self._atlas, "#EF4444"),
        }

        # 1. 创建全屏渐进柔暗层 & 自然坐姿校准引导层（都在小橘下方）
        self._overlay = DorsoPostureOverlay()
        self._guide = CalibrationGuideOverlay()

        # 2. 创建小橘桌宠窗口（默认 2× 64px，贴合右下角任务栏）
        self._pet = XiaoJuPetWidget(
            atlas=self._atlas,
            scale=self._cfg["pet_scale"],
            walk_enabled=self._cfg["pet_walk_enabled"],
            auto_life=self._cfg["pet_auto_life"],
            click_through=self._cfg["pet_click_through"],
            initial_x_ratio=self._cfg["pet_x_ratio"],
        )

        self._preview = DebugPreviewWindow()
        self._worker = PostureWorker(self._cfg, self._stats)

        self._preview.profile = self._cfg["profile"]
        self._preview.level = self._cfg["sensitivity"]
        self._preview.custom = self._cfg.get("custom", {}).copy()
        self._preview.limits_changed.connect(self._on_limits)
        self._worker.metrics_ready.connect(self._preview.display)

        self._hotkey_filter = Win32HotkeyFilter(
            on_calibrate=self.start_guided_calibration,
            on_pause=self.toggle_pause,
        )
        self._app.installNativeEventFilter(self._hotkey_filter)
        self._hotkey_filter.register_all()

        self._menu = self._build_menu()
        self._setup_tray()
        self._connect_signals()

        self._app.aboutToQuit.connect(self.cleanup)

        # 显示小橘到任务栏上方
        self._pet.show()

        if not self._no_camera:
            self._worker.start()
            if self._cfg["profile"] is None:
                self._preview_action.setChecked(True)
                self._pet.show_bubble("自然坐好，让我记住你～", auto_hide_ms=3000)
            else:
                self._pet.show_bubble("小橘来陪你工作啦～", auto_hide_ms=2400)
        else:
            self._on_status_changed("paused", "纯桌宠演示模式（未开摄像头）")

    @property
    def pet(self) -> XiaoJuPetWidget:
        return self._pet

    @property
    def overlay(self) -> DorsoPostureOverlay:
        return self._overlay

    @property
    def menu(self):
        return self._menu

    def _build_menu(self):
        def action(text, initial=None, callback=None):
            a = QAction(text, self._app)
            if initial is not None:
                a.setCheckable(True)
                a.setChecked(initial)
                a.toggled.connect(callback)
            return a

        self._status_action = action("正在准备…")
        self._stats_action = action(self._stats.summary_text())
        self._pause_action = action("暂停检测")
        self._walk_action = action("散步", self._cfg["pet_walk_enabled"], self.toggle_pet_walk)
        self._life_action = action("小动作", self._cfg["pet_auto_life"], self.toggle_pet_auto_life)
        self._ghost_action = action(
            "穿透", self._cfg["pet_click_through"], self.toggle_pet_click_through
        )
        self._show_pet_action = action("显示小橘", True, self.toggle_pet_visible)
        self._fullscreen_action = action(
            "全屏暂停", self._cfg["auto_pause_fullscreen"], self.toggle_fullscreen_autopause
        )
        self._autostart_action = action("开机启动", get_autostart_enabled(), self.toggle_autostart)
        self._preview_action = action("看摄像头", False, self.toggle_preview)
        return CatPanel(self)

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(self._icons["normal"], self._app)
        self._tray.setToolTip("小橘 · 无感体态守护桌宠")

        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _connect_signals(self) -> None:
        self._worker.strong_reminder.connect(self.play_chime)
        self._worker.frame_ready.connect(self._preview.update_frame)
        self._worker.pet_state_changed.connect(self._on_pet_state_changed)
        self._worker.status_changed.connect(self._on_status_changed)
        self._worker.stats_updated.connect(self._stats_action.setText)
        self._worker.calibration_finished.connect(self._on_calibration_finished)
        self._worker.profile_updated.connect(self._on_profile_updated)
        self._worker.error_occurred.connect(self._on_error)

        self._pet.context_menu_requested.connect(self._show_context_menu_at)
        self._pet.position_ratio_changed.connect(self._on_pet_position_saved)

        self._preview.hidden_by_user.connect(self._on_preview_hidden)
        self._preview.calibrate_clicked.connect(self.start_guided_calibration)

    def _show_context_menu_at(self, global_pos: QPoint) -> None:
        self._menu.popup(global_pos)

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Context:
            self._menu.popup(QCursor.pos())
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            # 双击托盘快速呼出/隐藏小橘或摸头
            if not self._pet_user_visible:
                self._show_pet_action.setChecked(True)
            else:
                self._pet.trigger_pet_happy()

    def play_chime(self):
        if not (self._cleaned_up or self._paused or self._worker.is_snoozing()):
            self.chime.play()

    def change_sound(self, key, value):
        self._cfg[key] = value
        if key == "chime" and not value:
            self.chime.stop()
        save_config(self._cfg)

    def _on_pet_state_changed(
        self, mode: str, bubble_msg: str, dim_stage: int, hide_pet_for_fullscreen: bool
    ) -> None:
        self._last_state = (mode, bubble_msg, dim_stage, hide_pet_for_fullscreen)
        self._last_hide_for_fullscreen = hide_pet_for_fullscreen
        effective_hide = hide_pet_for_fullscreen or (not self._pet_user_visible)
        self._pet.apply_posture_state(mode, bubble_msg, hide_for_fullscreen=effective_hide)

        if self._cfg["enable_screen_dim"]:
            self._overlay.set_stage(dim_stage, bubble_msg if dim_stage > 0 else "")
        else:
            self._overlay.set_stage(0)

    def _on_status_changed(self, code: str, text: str) -> None:
        if not self._paused and not self._worker.is_snoozing():
            self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
        if code in ("paused", "error"):
            self._last_state = ("sleep", "", 0, self._last_hide_for_fullscreen)
            self._preview._video_label.setText(text)
            self._preview.last = {"status": text}
            self._preview.state.setText(text)
            if self._preview.isVisible():
                self._preview.display({"status": text})
        elif self._preview._video_label.text():
            self._preview._video_label.setText("等待摄像头画面…")
        self._tray.setIcon(self._icons.get(code, self._icons["normal"]))
        self._tray.setToolTip(f"小橘体态守护 - {text}")
        self._status_action.setText(f"状态：{text}")

    def _on_profile_updated(self, new_profile: dict) -> None:
        self._cfg["profile"] = new_profile
        self._preview.profile = new_profile
        save_config(self._cfg)

    def _on_pet_position_saved(self, x_ratio: float) -> None:
        self._cfg["pet_x_ratio"] = round(float(x_ratio), 4)
        save_config(self._cfg)

    def start_guided_calibration(self) -> None:
        if not self._preview._cal_btn.isEnabled():
            self._pet.show_bubble("检测停了，请点「看摄像头」查看原因", auto_hide_ms=2500)
            return
        if self._no_camera:
            self._pet.show_bubble("现在是演示模式，摄像头没开哦", auto_hide_ms=2000)
            return
        if self._paused:
            self._paused = False
            self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(False)
        self._last_state = ("calibrating", "", 0, False)
        self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
        self._overlay.set_stage(0)
        self._preview_action.setChecked(True)
        self._preview.showNormal()
        self._preview.raise_()
        self._worker.calibrate()

    def _on_limits(self, custom):
        self._cfg["custom"] = custom
        self._worker.update_limits(custom)
        save_config(self._cfg)

    def _on_calibration_finished(self, success, message):
        self._preview.show_message(message)
        self._pet.show_bubble(
            "记住你的坐姿啦～" if success else "没看清，再来一次吧～", auto_hide_ms=2500
        )

    def toggle_pause(self) -> None:
        self._paused = not (self._paused or self._worker.is_snoozing())
        self._worker.calibrate(False)
        if self._paused:
            self._overlay.set_stage(0)
            self._pause_action.setText(f"恢复检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(True)
            if self._no_camera:
                self._pet.apply_posture_state("sleep")
            self._guide.show_step(
                "已暂停检测（小橘去睡觉了，摄像头已关闭）",
                "",
                corner=None,
                accent_hex="#94A3B8",
                auto_hide_ms=1500,
            )
        else:
            self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(False)
            if self._no_camera:
                self._pet.apply_posture_state("good")
            self._guide.show_step(
                "小橘醒来继续守护你啦！", "", corner=None, accent_hex="#22C55E", auto_hide_ms=1400
            )

    def snooze_30_min(self) -> None:
        self._paused = False
        self._worker.calibrate(False)
        self._overlay.set_stage(0)
        self._pause_action.setText(f"结束暂休（{self._hotkey_filter.pause_label}）")
        self._worker.snooze_for(30)
        self._guide.show_step(
            "小橘暂休 30 分钟（摄像头已关闭）",
            "",
            corner=None,
            accent_hex="#94A3B8",
            auto_hide_ms=1800,
        )

    def change_sensitivity(self, level: str) -> None:
        self._cfg["sensitivity"] = level
        if hasattr(self, "_preview"):
            self._preview.level = level
        save_config(self._cfg)
        self._worker.set_sensitivity(level)

    def set_screen_dim_enabled(self, enabled: bool) -> None:
        self._cfg["enable_screen_dim"] = enabled
        save_config(self._cfg)
        _, reason, stage, _ = self._last_state
        if enabled and not self._paused and not self._worker.is_snoozing():
            self._overlay.set_stage(stage, reason if stage else "")
        else:
            self._overlay.set_stage(0)

    def change_pet_scale(self, scale: int) -> None:
        self._cfg["pet_scale"] = scale
        save_config(self._cfg)
        self._pet.set_scale(scale)
        self._pet.show_bubble(f"大小已切换为 {SCALE_LABELS[scale]}", auto_hide_ms=1500)

    def toggle_pet_walk(self, enabled: bool) -> None:
        self._cfg["pet_walk_enabled"] = enabled
        save_config(self._cfg)
        self._pet.set_walk_enabled(enabled)

    def toggle_pet_auto_life(self, enabled: bool) -> None:
        self._cfg["pet_auto_life"] = enabled
        save_config(self._cfg)
        self._pet.set_auto_life(enabled)

    def toggle_pet_click_through(self, enabled: bool) -> None:
        self._cfg["pet_click_through"] = enabled
        save_config(self._cfg)
        self._pet.set_click_through(enabled)

    def toggle_pet_visible(self, visible: bool) -> None:
        self._pet_user_visible = visible
        if visible and not self._last_hide_for_fullscreen:
            mode, message, _, _ = self._last_state
            self._pet.apply_posture_state(mode, message, hide_for_fullscreen=False)
        else:
            self._pet.hide_bubble()
            self._pet.hide()

    def toggle_fullscreen_autopause(self, enabled: bool) -> None:
        self._cfg["auto_pause_fullscreen"] = enabled
        save_config(self._cfg)
        self._worker.set_auto_pause_fullscreen(enabled)

    def toggle_autostart(self, enabled: bool) -> None:
        ok = set_autostart_enabled(enabled, target_script=Path(__file__).resolve())
        if not ok:
            self._autostart_action.blockSignals(True)
            self._autostart_action.setChecked(not enabled)
            self._autostart_action.blockSignals(False)
            self._guide.show_step(
                "开机自启设置失败", "", corner=None, accent_hex="#EF4444", auto_hide_ms=1800
            )
            return
        msg = "已开启开机自动启动小橘" if enabled else "已取消开机自动启动"
        self._guide.show_step(
            msg, "", corner=None, accent_hex="#22C55E" if enabled else "#94A3B8", auto_hide_ms=1500
        )

    def toggle_preview(self, visible: bool) -> None:
        self._worker.set_preview_enabled(visible)
        if visible:
            self._preview.show()
            self._preview.raise_()
            self._preview.activateWindow()
        else:
            self._preview.hide()

    def _on_preview_hidden(self) -> None:
        self._preview_action.blockSignals(True)
        self._preview_action.setChecked(False)
        self._preview_action.blockSignals(False)
        self._worker.set_preview_enabled(False)

    def _on_error(self, message: str) -> None:
        self._guide.hide()
        self._overlay.set_stage(0)
        self._on_status_changed("error", message)
        self._preview._cal_btn.setEnabled(False)
        safe_log(f"错误：{message}")
        self._tray.showMessage(
            "小橘体态守护 - 提示", message, QSystemTrayIcon.MessageIcon.Warning, 5000
        )

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.chime.stop()

        self._menu.hide()
        self._hotkey_filter.unregister_all()
        self._guide.hide()
        self._overlay.set_stage(0)
        self._overlay.close()
        self._preview.hide()
        self._pet.shutdown()
        self._tray.hide()

        if self._worker.isRunning():
            self._worker.stop()
            if not self._worker.wait(5000):
                safe_log("等待检测线程超时，强制结束。")
                self._worker.terminate()
                self._worker.wait(1000)

        self._stats.flush()
        gc.collect()
        safe_log("小橘已安全退出，摄像头与引擎已彻底释放。")

    def quit_app(self) -> None:
        self.cleanup()
        self._app.quit()


def main() -> None:
    parser = argparse.ArgumentParser(description="小橘 · 无感体态守护桌宠")
    parser.add_argument("--no-camera", action="store_true", help="纯桌宠模式（不打开摄像头）")
    parser.add_argument(
        "--allow-multiple", action="store_true", help="允许同时多开（仅调试测试使用）"
    )
    args, qt_args = parser.parse_known_args()

    instance_guard = None
    if not args.allow_multiple:
        instance_guard = SingleInstanceGuard()
        if not instance_guard.acquire():
            safe_log("检测到小橘已在运行，阻止重复启动。")
            show_already_running_notice()
            sys.exit(0)

    try:
        from PyQt6.QtGui import QIcon
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XiaoJu.PostureGuard")
        app = QApplication([sys.argv[0], *qt_args])
        app.setApplicationName("小橘")
        app.setWindowIcon(QIcon(str(BASE_DIR / "assets" / "xiaoju.ico")))
        app.setQuitOnLastWindowClosed(False)

        if not QSystemTrayIcon.isSystemTrayAvailable():
            safe_log("当前系统不支持系统托盘。")
            sys.exit(1)

        controller = XiaoJuAppController(app, no_camera=args.no_camera)  # noqa: F841
        sys.exit(app.exec())
    finally:
        if instance_guard is not None:
            instance_guard.release()


if __name__ == "__main__":
    main()
