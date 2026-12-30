"""
小橘 · 无感体态守护桌宠（XiaoJu v2 主程序）
将像素桌宠小橘（XiaoJu v1 资产）与 PostureGuard v3 深度专注体态引擎深度融合：
  - 默认 2× (64px) 小巧像素体量贴合任务栏，支持右键菜单随时切换 2× / 3× / 4×
  - 体态联动：正常(idle+小动作) / 一阶 10s(alert+金色!) / 二阶 20s(warn+像素对话气泡+可选60%柔暗)
              坐直表扬(happy+红爱心) / 暂停与暂休(sleep+Zzz+熄灭摄像头指示灯) / 全屏看片打游戏自动隐藏
  - 右键点小橘本体或右下角托盘图标均可打开完整控制菜单
"""

import argparse
import gc
from pathlib import Path
import sys

from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from posture_engine import (
    BASE_DIR,
    CalibrationGuideOverlay,
    DailyStatsStore,
    DorsoPostureOverlay,
    PREVIEW_WIDTH,
    PostureWorker,
    SENSITIVITY_PRESETS,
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


class DebugPreviewWindow(QWidget):
    """可选调试预览窗口（默认隐藏；关闭仅缩回托盘，不退出程序）。"""

    hidden_by_user = pyqtSignal()
    calibrate_clicked = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("小橘体态守护 - 调试预览（关闭后缩回托盘）")
        self.setFixedWidth(PREVIEW_WIDTH + 20)

        self._video_label = QLabel("预览准备中...")
        self._video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._video_label.setMinimumSize(PREVIEW_WIDTH, int(PREVIEW_WIDTH * 0.75))
        self._video_label.setStyleSheet("background-color: #111; color: #ddd;")

        self._cal_btn = QPushButton("开始四角+双态校准（约 12 秒 / Ctrl+Alt+C）")
        self._cal_btn.clicked.connect(self.calibrate_clicked.emit)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addWidget(self._video_label)
        layout.addWidget(self._cal_btn)

    def update_frame(self, qimg: QImage) -> None:
        if self.isVisible():
            self._video_label.setPixmap(QPixmap.fromImage(qimg))

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()
        self.hidden_by_user.emit()


class XiaoJuAppController:
    """统一管理桌宠小橘、体态检测线程、渐进柔暗遮罩、四角校准引导与系统托盘。"""

    def __init__(self, app: QApplication, no_camera: bool = False) -> None:
        self._app = app
        self._no_camera = no_camera
        self._cleaned_up = False
        self._paused = False
        self._pet_user_visible = True
        self._last_hide_for_fullscreen = False
        self._cal_step_idx = -1

        self._cfg = load_config()
        self._stats = DailyStatsStore()
        self._atlas = XiaoJuAtlas(BASE_DIR / "assets")

        self._icons = {
            "normal": create_xiaoju_tray_icon(self._atlas, "#22C55E"),
            "warning": create_xiaoju_tray_icon(self._atlas, "#F59E0B"),
            "alert": create_xiaoju_tray_icon(self._atlas, "#EF4444"),
            "paused": create_xiaoju_tray_icon(self._atlas, "#94A3B8"),
            "error": create_xiaoju_tray_icon(self._atlas, "#EF4444"),
        }

        # 1. 创建全屏渐进柔暗层 & 四角校准引导层（都在小橘下方）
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

        # 引导式四角安全区 + 坏坐姿亲身示范校准序列（第 2 步留足 4 秒准备时间，避免仓促录错）
        self._cal_schedule = [
            (1800, "safe", "第 1/2 步：用【平时最舒服的自然坐姿】看左上角绿点", "不用刻意挺胸，小橘正在记住你的安全活动区", "tl", "#22C55E"),
            (1800, "safe", "第 1/2 步：自然坐着，眼神移到右上角绿点", "保持放松，和平时看网页/写代码一样即可", "tr", "#22C55E"),
            (1800, "safe", "第 1/2 步：自然坐着，眼神移到右下角绿点", "正在记录你自然看屏幕下方时的高度", "br", "#22C55E"),
            (1800, "safe", "第 1/2 步：自然坐着，眼神移到左下角绿点", "马上完成安全活动区采集", "bl", "#22C55E"),
            (1000, "bad_prep", "第 2/2 步准备（4秒）：请摆出【你觉得该提醒的】瘫坐或凑近姿势", "不用着急，4 秒后开始记录你的坏坐姿底线", "center", "#F59E0B"),
            (1000, "bad_prep", "第 2/2 步准备（3秒）：请摆出【你觉得该提醒的】瘫坐或凑近姿势", "可以明显塌腰或脸凑近屏幕一点", "center", "#F59E0B"),
            (1000, "bad_prep", "第 2/2 步准备（2秒）：请摆出【你觉得该提醒的】瘫坐或凑近姿势", "即将开始录制，保持住即可", "center", "#F59E0B"),
            (1000, "bad_prep", "第 2/2 步准备（1秒）：准备记录坏坐姿底线...", "保持不动", "center", "#F59E0B"),
            (1000, "bad", "正在记录你的糟糕坐姿底线... 3", "保持这个瘫坐/凑近姿势不动", "center", "#EF4444"),
            (1000, "bad", "正在记录你的糟糕坐姿底线... 2", "保持这个瘫坐/凑近姿势不动", "center", "#EF4444"),
            (1000, "bad", "正在记录你的糟糕坐姿底线... 1", "即将完成，请稍候", "center", "#EF4444"),
        ]

        self._cal_timer = QTimer()
        self._cal_timer.setSingleShot(True)
        self._cal_timer.timeout.connect(self._advance_calibration_step)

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
                self._pet.show_bubble(f"按 {self._hotkey_filter.calibrate_label} 校准坐姿呀～", auto_hide_ms=4200)
                self._tray.showMessage(
                    "小橘已就位！",
                    f"请按 {self._hotkey_filter.calibrate_label} 或右键小橘完成一次 12 秒四角+双态校准。",
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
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
    def menu(self) -> QMenu:
        return self._menu

    def _build_menu(self) -> QMenu:
        menu = QMenu()

        # 顶部状态与今日体态统计
        self._status_action = QAction("状态：小橘准备中...", menu)
        self._status_action.setEnabled(False)
        menu.addAction(self._status_action)

        self._stats_action = QAction(self._stats.summary_text(), menu)
        self._stats_action.setEnabled(False)
        menu.addAction(self._stats_action)
        menu.addSeparator()

        # 1. 核心体态控制
        self._calibrate_action = QAction(
            f"重新校准坐姿（四角+双态 / {self._hotkey_filter.calibrate_label}）", menu
        )
        self._calibrate_action.triggered.connect(self.start_guided_calibration)
        menu.addAction(self._calibrate_action)

        self._pause_action = QAction(f"暂停检测（{self._hotkey_filter.pause_label}）", menu)
        self._pause_action.triggered.connect(self.toggle_pause)
        menu.addAction(self._pause_action)

        self._snooze_action = QAction("暂休 30 分钟（小橘睡觉 & 关摄像头）", menu)
        self._snooze_action.triggered.connect(self.snooze_30_min)
        menu.addAction(self._snooze_action)

        # 2. 灵敏度三档
        sens_menu = QMenu("调整灵敏度", menu)
        sens_group = QActionGroup(sens_menu)
        sens_group.setExclusive(True)
        for key in ("low", "medium", "high"):
            act = QAction(SENSITIVITY_PRESETS[key]["label"], sens_menu)
            act.setCheckable(True)
            act.setChecked(key == self._cfg["sensitivity"])
            act.triggered.connect(lambda checked, k=key: checked and self.change_sensitivity(k))
            sens_group.addAction(act)
            sens_menu.addAction(act)
        menu.addMenu(sens_menu)

        # 3. 提醒模式（联动遮罩 vs 纯小橘）
        dim_menu = QMenu("提醒模式", menu)
        dim_group = QActionGroup(dim_menu)
        dim_group.setExclusive(True)

        act_both = QAction("小橘 + 渐进柔暗遮罩（推荐）", dim_menu)
        act_both.setCheckable(True)
        act_both.setChecked(self._cfg["enable_screen_dim"])
        act_both.triggered.connect(lambda checked: checked and self.set_screen_dim_enabled(True))
        dim_group.addAction(act_both)
        dim_menu.addAction(act_both)

        act_pet_only = QAction("仅小橘动作与气泡（不压暗屏幕）", dim_menu)
        act_pet_only.setCheckable(True)
        act_pet_only.setChecked(not self._cfg["enable_screen_dim"])
        act_pet_only.triggered.connect(lambda checked: checked and self.set_screen_dim_enabled(False))
        dim_group.addAction(act_pet_only)
        dim_menu.addAction(act_pet_only)
        menu.addMenu(dim_menu)

        menu.addSeparator()

        # 4. 小橘桌宠专属设置
        pet_menu = QMenu("小橘桌宠设置", menu)

        size_menu = QMenu("桌宠大小", pet_menu)
        size_group = QActionGroup(size_menu)
        size_group.setExclusive(True)
        for sc in (2, 3, 4):
            act = QAction(SCALE_LABELS[sc], size_menu)
            act.setCheckable(True)
            act.setChecked(sc == self._cfg["pet_scale"])
            act.triggered.connect(lambda checked, s=sc: checked and self.change_pet_scale(s))
            size_group.addAction(act)
            size_menu.addAction(act)
        pet_menu.addMenu(size_menu)

        self._walk_action = QAction("允许任务栏散步", pet_menu)
        self._walk_action.setCheckable(True)
        self._walk_action.setChecked(self._cfg["pet_walk_enabled"])
        self._walk_action.toggled.connect(self.toggle_pet_walk)
        pet_menu.addAction(self._walk_action)

        self._life_action = QAction("待机小动作（舔爪/哈欠/伸懒腰）", pet_menu)
        self._life_action.setCheckable(True)
        self._life_action.setChecked(self._cfg["pet_auto_life"])
        self._life_action.toggled.connect(self.toggle_pet_auto_life)
        pet_menu.addAction(self._life_action)

        self._ghost_action = QAction("鼠标穿透小橘（防误点）", pet_menu)
        self._ghost_action.setCheckable(True)
        self._ghost_action.setChecked(self._cfg["pet_click_through"])
        self._ghost_action.toggled.connect(self.toggle_pet_click_through)
        pet_menu.addAction(self._ghost_action)

        self._show_pet_action = QAction("显示小橘桌宠", pet_menu)
        self._show_pet_action.setCheckable(True)
        self._show_pet_action.setChecked(True)
        self._show_pet_action.toggled.connect(self.toggle_pet_visible)
        pet_menu.addAction(self._show_pet_action)

        menu.addMenu(pet_menu)

        # 5. 系统选项
        self._fullscreen_action = QAction("全屏视频/游戏自动暂停并隐藏小橘", menu)
        self._fullscreen_action.setCheckable(True)
        self._fullscreen_action.setChecked(self._cfg["auto_pause_fullscreen"])
        self._fullscreen_action.toggled.connect(self.toggle_fullscreen_autopause)
        menu.addAction(self._fullscreen_action)

        self._autostart_action = QAction("开机自动启动", menu)
        self._autostart_action.setCheckable(True)
        self._autostart_action.setChecked(get_autostart_enabled())
        self._autostart_action.toggled.connect(self.toggle_autostart)
        menu.addAction(self._autostart_action)

        self._preview_action = QAction("显示调试预览窗口", menu)
        self._preview_action.setCheckable(True)
        self._preview_action.setChecked(False)
        self._preview_action.toggled.connect(self.toggle_preview)
        menu.addAction(self._preview_action)

        menu.addSeparator()

        exit_action = QAction("退出", menu)
        exit_action.triggered.connect(self.quit_app)
        menu.addAction(exit_action)

        return menu

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(self._icons["normal"], self._app)
        self._tray.setToolTip("小橘 · 无感体态守护桌宠")
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _connect_signals(self) -> None:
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
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            # 双击托盘快速呼出/隐藏小橘或摸头
            if not self._pet_user_visible:
                self._show_pet_action.setChecked(True)
            else:
                self._pet.trigger_pet_happy()

    def _on_pet_state_changed(
        self, mode: str, bubble_msg: str, dim_stage: int, hide_pet_for_fullscreen: bool
    ) -> None:
        self._last_hide_for_fullscreen = hide_pet_for_fullscreen
        effective_hide = hide_pet_for_fullscreen or (not self._pet_user_visible)
        self._pet.apply_posture_state(mode, bubble_msg, hide_for_fullscreen=effective_hide)

        if self._cfg["enable_screen_dim"]:
            self._overlay.set_stage(dim_stage, bubble_msg if dim_stage > 0 else "")
        else:
            self._overlay.set_stage(0)

    def _on_status_changed(self, code: str, text: str) -> None:
        self._tray.setIcon(self._icons.get(code, self._icons["normal"]))
        self._tray.setToolTip(f"小橘体态守护 - {text}")
        self._status_action.setText(f"状态：{text}")

    def _on_profile_updated(self, new_profile: dict) -> None:
        self._cfg["profile"] = new_profile
        save_config(self._cfg)

    def _on_pet_position_saved(self, x_ratio: float) -> None:
        self._cfg["pet_x_ratio"] = round(float(x_ratio), 4)
        save_config(self._cfg)

    def start_guided_calibration(self) -> None:
        if self._no_camera:
            self._pet.show_bubble("当前为纯演示模式，未启用摄像头哦", auto_hide_ms=2000)
            return
        if self._paused:
            self._paused = False
            self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(False)
        self._worker.cancel_snooze()

        self._overlay.set_stage(0)
        self._cal_timer.stop()
        self._cal_step_idx = -1
        self._advance_calibration_step()

    def _advance_calibration_step(self) -> None:
        self._cal_step_idx += 1
        if self._cal_step_idx < len(self._cal_schedule):
            dur_ms, phase, title, sub, corner, color = self._cal_schedule[self._cal_step_idx]
            self._worker.set_calibration_phase(phase)
            self._guide.show_step(title, sub, corner=corner, accent_hex=color)
            self._cal_timer.start(dur_ms)
        else:
            self._guide.show_step("小橘正在记住你的专属体态边界...", "", corner=None, accent_hex="#38BDF8")
            self._worker.finalize_calibration()

    def _on_calibration_finished(self, success: bool, message: str) -> None:
        if success:
            self._guide.show_step(
                "校准成功！放松回到平时舒服的工作坐姿吧",
                message,
                corner=None,
                accent_hex="#22C55E",
                auto_hide_ms=2600,
            )
        elif "四角安全区" in message:
            self._guide.show_step(
                "四角安全区已保存（坏坐姿幅度偏小，已用默认余量）",
                f"{message} · 可随时按 {self._hotkey_filter.calibrate_label} 重校",
                corner=None,
                accent_hex="#F59E0B",
                auto_hide_ms=3600,
            )
        else:
            self._guide.show_step(
                message,
                f"按 {self._hotkey_filter.calibrate_label} 可重新校准",
                corner=None,
                accent_hex="#EF4444",
                auto_hide_ms=3000,
            )

    def toggle_pause(self) -> None:
        self._paused = not self._paused
        self._cal_timer.stop()
        self._worker.set_calibration_phase("idle")
        if self._paused:
            self._overlay.set_stage(0)
            self._pause_action.setText(f"恢复检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(True)
            if self._no_camera:
                self._pet.apply_posture_state("sleep")
            self._guide.show_step("已暂停检测（小橘去睡觉了，摄像头已关闭）", "", corner=None, accent_hex="#94A3B8", auto_hide_ms=1500)
        else:
            self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
            self._worker.set_manual_paused(False)
            if self._no_camera:
                self._pet.apply_posture_state("good")
            self._guide.show_step("小橘醒来继续守护你啦！", "", corner=None, accent_hex="#22C55E", auto_hide_ms=1400)

    def snooze_30_min(self) -> None:
        self._paused = False
        self._cal_timer.stop()
        self._worker.set_calibration_phase("idle")
        self._overlay.set_stage(0)
        self._pause_action.setText(f"暂停检测（{self._hotkey_filter.pause_label}）")
        self._worker.snooze_for(30)
        self._guide.show_step("小橘暂休 30 分钟（摄像头已关闭）", "", corner=None, accent_hex="#94A3B8", auto_hide_ms=1800)

    def change_sensitivity(self, level: str) -> None:
        self._cfg["sensitivity"] = level
        save_config(self._cfg)
        self._worker.set_sensitivity(level)
        self._guide.show_step(
            f"灵敏度已切换为：{SENSITIVITY_PRESETS[level]['label']}",
            "",
            corner=None,
            accent_hex="#38BDF8",
            auto_hide_ms=1600,
        )

    def set_screen_dim_enabled(self, enabled: bool) -> None:
        self._cfg["enable_screen_dim"] = enabled
        save_config(self._cfg)
        if not enabled:
            self._overlay.set_stage(0)
        msg = "已切换：小橘 + 渐进柔暗遮罩联动" if enabled else "已切换：仅小橘动作与气泡提醒（不压暗屏幕）"
        self._guide.show_step(msg, "", corner=None, accent_hex="#38BDF8", auto_hide_ms=1600)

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
        msg = "小橘已开启鼠标穿透（可从右下角托盘关闭）" if enabled else "小橘已恢复可点击摸头与拖动"
        self._guide.show_step(msg, "", corner=None, accent_hex="#38BDF8", auto_hide_ms=1600)

    def toggle_pet_visible(self, visible: bool) -> None:
        self._pet_user_visible = visible
        if visible and not self._last_hide_for_fullscreen:
            self._pet.show()
        else:
            self._pet.hide_bubble()
            self._pet.hide()

    def toggle_fullscreen_autopause(self, enabled: bool) -> None:
        self._cfg["auto_pause_fullscreen"] = enabled
        save_config(self._cfg)
        self._worker.set_auto_pause_fullscreen(enabled)
        msg = "已开启：全屏视频/游戏自动暂停并隐藏小橘" if enabled else "已关闭：全屏应用自动暂停"
        self._guide.show_step(msg, "", corner=None, accent_hex="#38BDF8", auto_hide_ms=1500)

    def toggle_autostart(self, enabled: bool) -> None:
        ok = set_autostart_enabled(enabled, target_script=Path(__file__).resolve())
        if not ok:
            self._autostart_action.blockSignals(True)
            self._autostart_action.setChecked(not enabled)
            self._autostart_action.blockSignals(False)
            self._guide.show_step("开机自启设置失败", "", corner=None, accent_hex="#EF4444", auto_hide_ms=1800)
            return
        msg = "已开启开机自动启动小橘" if enabled else "已取消开机自动启动"
        self._guide.show_step(msg, "", corner=None, accent_hex="#22C55E" if enabled else "#94A3B8", auto_hide_ms=1500)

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
        safe_log(f"错误：{message}")
        self._tray.showMessage("小橘体态守护 - 提示", message, QSystemTrayIcon.MessageIcon.Warning, 5000)

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True

        self._cal_timer.stop()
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
    parser.add_argument("--allow-multiple", action="store_true", help="允许同时多开（仅调试测试使用）")
    args, qt_args = parser.parse_known_args()

    instance_guard = None
    if not args.allow_multiple:
        instance_guard = SingleInstanceGuard()
        if not instance_guard.acquire():
            safe_log("检测到小橘已在运行，阻止重复启动。")
            show_already_running_notice()
            sys.exit(0)

    try:
        app = QApplication([sys.argv[0], *qt_args])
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
