"""小橘的桌面控制面板。所有开关直接绑定到原来的操作。"""

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QWidget,
    QFrame,
    QLabel,
    QPushButton,
    QAbstractButton,
    QApplication,
    QVBoxLayout,
    QHBoxLayout,
    QStackedWidget,
    QButtonGroup,
    QDialog,
    QSlider,
)
from posture_core import RULES, PRESETS, thresholds

CSS = """
QWidget {background:transparent; color:#fff0db; font:14px 'Microsoft YaHei UI';}
QFrame#shell {background:#221e24; border:1px solid #54434a; border-radius:19px;}
QFrame#card {background:#322c32;border:1px solid #41363c;border-radius:13px;}
QFrame#tabs {background:#18161b;border-radius:11px;}
QLabel#title {font-size:21px;font-weight:bold;color:#fff1db;}
QLabel#sub {font-size:13px;color:#cbbbc0;}
QLabel#cap {font-size:13px;font-weight:bold;color:#ffb474;}
QLabel#status {font-size:16px;font-weight:bold;color:#a4e2be;}
QLabel#feed {background:#151317;border-radius:10px;color:#cbbbc0;}
QPushButton {padding:7px 11px; border-radius:9px;background:#43383f; color:#fae9dc; border:1px solid #52444a;}
QPushButton:hover{background:#57454b;border-color:#a16a54;}
QPushButton:pressed{background:#695154;}
QPushButton#soft {background:#533a32;color:#ffc891;border:0;}
QPushButton#soft:hover{background:#714b39;}
QPushButton#flat,QPushButton#tab {background:transparent;border:none;color:#d6c4c7;}
QPushButton#flat:hover,QPushButton#tab:hover {background:#45363d;color:#fff2de;}
QPushButton#tab:checked{background:#493333;color:#ffc088;font-weight:bold;}
QPushButton#primary,QPushButton#choice:checked {background:#ffb061;color:#321e18;font-weight:bold;border:1px solid #ffb061;}
QPushButton#primary:hover,QPushButton#choice:checked:hover{background:#ffc681;}
QPushButton:disabled {color:#9c8589; background:#302933;}
QSlider::groove:horizontal{background:#54464f;border-radius:3px;height:6px;}
QSlider::sub-page:horizontal{background:#ffaf64;border-radius:3px;}
QSlider::handle:horizontal{background:#ffe1ae;border:2px solid #ffac62;width:12px;margin:-5px 0;border-radius:8px;}
QProgressBar {border:none;background:#51464b;border-radius:3px;}
QProgressBar::chunk {background:#8ed6b4;border-radius:3px;}
QProgressBar[over="true"]::chunk {background:#ff866c;}
QToolTip{background:#322b32;color:#fff0da;border:1px solid #554449;padding:5px;}
"""


def box(parent=None, horiz=False, margin=0, gap=9):
    b = (QHBoxLayout if horiz else QVBoxLayout)(parent)
    b.setContentsMargins(margin, margin, margin, margin)
    b.setSpacing(gap)
    return b


def label(text, role=""):
    q = QLabel(text)
    q.setObjectName(role)
    q.setTextFormat(Qt.TextFormat.PlainText)
    return q


def button(text, fn, role=""):
    b = QPushButton(text)
    b.setObjectName(role)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setAutoDefault(False)
    b.clicked.connect(lambda _: fn())
    return b


def shell(w):
    w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    w.setStyleSheet(CSS)
    host = QFrame()
    host.setObjectName("shell")
    box(w).addWidget(host)
    return box(host, margin=17, gap=12)


def card(stack, margin=12):
    host = QFrame()
    host.setObjectName("card")
    stack.addWidget(host)
    return box(host, margin=margin, gap=9)


def row(stack):
    line = box(horiz=True)
    stack.addLayout(line)
    return line


def choices(stack, items, selected, fn, tab=False):
    bg = QFrame()
    bg.setObjectName("tabs" if tab else "none")
    line = box(bg, True, 4 if tab else 0, 4)
    group = QButtonGroup(bg)
    stack.addWidget(bg)
    for key, caption in items:
        b = button(caption, lambda v=key: fn(v), "tab" if tab else "choice")
        b.setCheckable(True)
        group.addButton(b)
        b.setChecked(key == selected)
        line.addWidget(b, 1)
    return group


class Switch(QAbstractButton):
    def __init__(self, checked, callback):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(callback)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#ffe5bf"), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffab60" if self.isChecked() else "#655660"))
        p.drawRoundedRect(1, 1, 40, 22, 11, 11)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#42261e" if self.isChecked() else "#efe3db"))
        p.drawEllipse(22 if self.isChecked() else 4, 4, 16, 16)


def switch(stack, name, checked, fn):
    line = row(stack)
    line.addWidget(label(name))
    line.addStretch()
    q = Switch(checked, fn)
    q.setAccessibleName(name)
    line.addWidget(q)
    return q


class DragTitle(QLabel):
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()


def title(stack, text, close):
    h = row(stack)
    l = DragTitle(text)
    l.setObjectName("title")
    h.addWidget(l, 1)
    b = button("×", close, "flat")
    b.setFixedSize(32, 32)
    b.setAccessibleName("关闭")
    h.addWidget(b)


class Limits(QDialog):
    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("小橘 · 单独调整")
        self.setFixedWidth(498)
        layout = shell(self)
        title(layout, "多明显才提醒？", self.reject)
        layout.addWidget(label("往左调，轻微变化就提醒。往右调，多留一点活动空间。", "sub"))
        self.fields = {}
        self.custom = owner.custom.copy()
        default = (
            thresholds(owner.profile, owner.level, {})
            if owner.profile
            else {k: round(v[2] * PRESETS[owner.level]["factor"], 1) for k, v in RULES.items()}
        )
        panel = card(layout)
        for k, (name, unit, _, lo, hi) in RULES.items():
            line = row(panel)
            caption = label(name)
            caption.setFixedWidth(96)
            line.addWidget(caption)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(10 * lo, 10 * hi)
            slider.setAccessibleName(name)
            slider.setPageStep(10)
            slider.setSingleStep(1)
            slider.setValue(round(10 * self.custom.get(k, default[k])))
            line.addWidget(slider, 1)
            value = label("", "cap")
            value.setFixedWidth(57)
            value.setAlignment(Qt.AlignmentFlag.AlignCenter)
            line.addWidget(value)
            reset = button("自动", lambda key=k: self.restore(key), "flat")
            reset.setFixedWidth(58)
            line.addWidget(reset)
            self.fields[k] = (slider, value, reset, default[k], unit)
            slider.valueChanged.connect(lambda n, key=k: self.update_value(key, n))
            self.refresh(k)
        layout.addWidget(label("单独调过的项目会保留。点「还原」就能跟随整体灵敏度。", "sub"))
        actions = row(layout)
        actions.addWidget(button("全部恢复自动", self.reset, "flat"))
        actions.addStretch()
        actions.addWidget(button("取消", self.reject))
        actions.addWidget(button("保存调整", self.accept, "primary"))

    def refresh(self, key):
        slider, l, b, d, u = self.fields[key]
        l.setText(f"{slider.value() / 10:g}{u}")
        b.setEnabled(key in self.custom)
        b.setText("还原" if key in self.custom else "自动")

    def update_value(self, k, n):
        self.custom[k] = n / 10
        self.refresh(k)

    def restore(self, k):
        self.custom.pop(k, None)
        s, _, _, default, _ = self.fields[k]
        s.blockSignals(True)
        s.setValue(round(10 * default))
        s.blockSignals(False)
        self.refresh(k)

    def reset(self):
        for k in self.fields:
            self.restore(k)


class CatPanel(QWidget):
    def __init__(self, c):
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.c = c
        self.setFixedWidth(374)
        self.setWindowTitle("小橘 · 设置")
        stack = shell(self)
        header = row(stack)
        self.cat = label("")
        self.cat.setFixedSize(58, 58)
        header.addWidget(self.cat)
        details = box(gap=3)
        header.addLayout(details, 1)
        details.addWidget(label("小橘在这里", "title"))
        self.today = label(c._stats_action.text(), "sub")
        details.addWidget(self.today)
        c._stats_action.changed.connect(lambda: self.today.setText(c._stats_action.text()))
        close = button("×", self.hide, "flat")
        close.setFixedSize(32, 32)
        close.setAccessibleName("关闭设置")
        header.addWidget(close)
        self.tabs = QStackedWidget()
        self.nav = choices(
            stack, [(0, "坐姿"), (1, "小橘"), (2, "偏好")], 0, self.tabs.setCurrentIndex, True
        )
        stack.addWidget(self.tabs)

        def page():
            p = QWidget()
            self.tabs.addWidget(p)
            return box(p, gap=11)

        first = page()
        main = card(first)
        self.state = label("准备中", "status")
        self.state.setFixedHeight(43)
        self.state.setWordWrap(True)
        main.addWidget(self.state)
        actions = row(main)
        self.pause = button("暂停", c.toggle_pause, "primary")
        actions.addWidget(self.pause, 1)
        actions.addWidget(button("休息 30 分钟", lambda: self.leave(c.snooze_30_min)), 1)
        line = row(first)
        line.addWidget(label("提醒灵敏度"))
        line.addStretch()
        line.addWidget(button("单独调整  ›", lambda: self.leave(c._preview.edit), "flat"))
        self.levels = choices(
            first,
            [("low", "宽松"), ("medium", "适中"), ("high", "敏感")],
            c._cfg["sensitivity"],
            self.level,
        )
        self.explain = label("", "sub")
        first.addWidget(self.explain)
        quick = row(first)
        self.view = button("看摄像头", lambda: self.leave(self.open_preview), "soft")
        quick.addWidget(self.view, 1)
        quick.addWidget(
            button("重新校准", lambda: self.leave(c.start_guided_calibration), "soft"), 1
        )
        first.addStretch()
        second = page()
        second.addWidget(label("桌宠大小", "cap"))
        choices(second, [(2, "小"), (3, "中"), (4, "大")], c._cfg["pet_scale"], c.change_pet_scale)
        opts = card(second)

        def bind(layout, name, act):
            q = switch(layout, name, act.isChecked(), act.setChecked)
            act.toggled.connect(q.setChecked)
            return q

        bind(opts, "显示小橘", c._show_pet_action)
        bind(opts, "在任务栏散步", c._walk_action)
        bind(opts, "偶尔打哈欠、伸懒腰", c._life_action)
        bind(opts, "鼠标可以穿过小橘", c._ghost_action)
        tip = label("隐藏或穿透后，右键任务栏托盘里的小橘就能改回来。", "sub")
        tip.setWordWrap(True)
        second.addWidget(tip)
        second.addStretch()
        third = page()
        opts = card(third)
        opts.addWidget(label("提醒与启动", "cap"))
        switch(opts, "持续坐歪时压暗屏幕", c._cfg["enable_screen_dim"], c.set_screen_dim_enabled)
        bind(opts, "全屏时暂停并隐藏小橘", c._fullscreen_action)
        bind(opts, "开机时自动启动", c._autostart_action)
        sound = card(third)
        enabled = switch(
            sound,
            "强提醒时轻响一声",
            c._cfg.get("chime", True),
            lambda on: c.change_sound("chime", on),
        )
        volume = row(sound)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(5, 100)
        slider.setValue(c._cfg.get("volume", 35))
        slider.setAccessibleName("提示音量")
        volume.addWidget(slider, 1)
        percent = label(f"{slider.value()}%", "cap")
        percent.setFixedWidth(42)
        volume.addWidget(percent)
        slider.valueChanged.connect(lambda n: percent.setText(f"{n}%"))
        slider.valueChanged.connect(lambda n: c.change_sound("volume", n))

        def preview():
            if not c.chime.play(preview=True):
                sound_test.setText("声音不可用")

        sound_test = button("试听", preview, "soft")
        volume.addWidget(sound_test)
        if c.chime.effect is None:
            enabled.setDisabled(True)
            sound_test.setText("声音不可用")
        keys = card(third)

        for text, key in [
            ("暂停或继续", c._hotkey_filter.pause_label),
            ("重新校准", c._hotkey_filter.calibrate_label),
        ]:
            l = row(keys)
            l.addWidget(label(text))
            l.addStretch()
            l.addWidget(label(key, "sub"))
        third.addStretch()
        foot = row(stack)
        foot.addWidget(label("小橘  5.2   ·   画面只在本机处理", "sub"))
        foot.addStretch()
        foot.addWidget(button("退出小橘", lambda: self.leave(c.quit_app), "flat"))
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def leave(self, fn):
        self.hide()
        QTimer.singleShot(0, fn)

    def level(self, k):
        self.c.change_sensitivity(k)
        self.refresh()

    def open_preview(self):
        self.c._preview_action.setChecked(True)
        self.c._preview.showNormal()
        self.c._preview.raise_()
        self.c._preview.activateWindow()

    def refresh(self):
        c = self.c
        paused = c._paused or c._worker.is_snoozing()
        self.pause.setText("继续检测" if paused else "暂停检测")
        self.state.setText(c._status_action.text().removeprefix("状态："))
        self.state.setStyleSheet(
            "color:#ff9883;" if c._last_state[0] in ("warn", "alert") else "color:#a6e6c1;"
        )
        t = PRESETS[c._cfg["sensitivity"]]
        self.explain.setText(f"侧倾马上提醒，其他姿势持续 {t['first']} 秒再提醒。")
        frames = c._atlas.frames["sleep" if paused else "happy"]
        self.cat.setPixmap(frames[(getattr(self, "frame", 0) // 2) % len(frames)].scaled(58, 58))
        self.frame = getattr(self, "frame", 0) + 1

    def popup(self, pos):
        self.refresh()
        self.adjustSize()
        geo = (QApplication.screenAt(pos) or QApplication.primaryScreen()).availableGeometry()
        x = max(geo.left() + 4, min(pos.x() - self.width() // 2, geo.right() - self.width() - 4))
        y = max(geo.top() + 4, min(pos.y() - self.height() - 9, geo.bottom() - self.height() - 4))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)
