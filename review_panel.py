"""Live scores, user-adjustable thresholds and local, image-free test notes."""

from pathlib import Path
import json, time
from datetime import datetime
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QWidget,
    QGridLayout,
    QProgressBar,
)
from posture_core import RULES, PRESETS

from posture_engine import DATA_DIR
LOG = DATA_DIR / "测试记录.jsonl"
from cat_ui import Switch, Limits, label, button, row, box, title, shell


class DebugPreviewWindow(QWidget):
    hidden_by_user = pyqtSignal()
    calibrate_clicked = pyqtSignal()
    limits_changed = pyqtSignal(dict)

    def __init__(self):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("小橘 · 我的坐姿")
        self.setFixedWidth(506)
        self.custom = {}
        self.profile = None
        self.last = {}
        self.log_at = 0
        self.message_until = 0
        self.level = "medium"
        self.stack = shell(self)
        title(self.stack, "小橘  /  我的坐姿", self.close)
        self.preset = label("让脸和双肩都出现在画面里，保持平时舒服的坐姿。", "sub")
        self.stack.addWidget(self.preset)
        self._video_label = label("正在连接摄像头…", "feed")
        self._video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._video_label.setFixedSize(472, 290)
        self._video_label.setWordWrap(True)
        self.stack.addWidget(self._video_label)
        self.state = label("正在准备…", "status")
        self.state.setWordWrap(True)
        self.stack.addWidget(self.state)
        self.note = label("黄线是眼睛，绿线是双肩。画面不会保存。", "sub")
        self.note.setWordWrap(True)
        self.stack.addWidget(self.note)
        actions = row(self.stack)
        self._cal_btn = button("记住我的坐姿  ·  约 9 秒", self.calibrate_clicked.emit, "primary")
        actions.addWidget(self._cal_btn, 1)
        actions.addWidget(button("调整提醒", self.edit, "soft"))
        self.more = button("看详情", self.expand, "flat")
        actions.addWidget(self.more)
        self.details = QWidget()
        inner = box(self.details)
        self.stack.addWidget(self.details)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        inner.addLayout(grid)
        self.rows = {}
        for j, name in enumerate(("看哪里", "变化", "提醒线", "")):
            grid.addWidget(label(name, "sub"), 0, j)
        for i, (k, (name, *_)) in enumerate(RULES.items(), 1):
            l = label(name)
            v = label("—")
            limit = label("—", "sub")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setFixedSize(120, 7)
            bar.setTextVisible(False)
            for j, w in enumerate((l, v, limit, bar)):
                grid.addWidget(w, i, j)
            self.rows[k] = l, v, limit, bar
        stripe = row(inner)
        self.record = Switch(
            False,
            lambda _: self.show_message(
                "只记录数值，不保存画面。" if self.record.isChecked() else "已停止记录"
            ),
        )
        self.record.setAccessibleName("记录测试数值")
        stripe.addWidget(self.record)
        stripe.addWidget(label("记录数值", "sub"))
        stripe.addStretch()
        for caption, tag in (("误报", "误报"), ("漏报", "漏报"), ("标记", "标记此刻")):
            stripe.addWidget(button(caption, lambda n=tag: self.mark(n)))
        self.details.hide()

    def expand(self):
        show = self.details.isHidden()
        self.details.setVisible(show)
        self.more.setText("收起" if show else "看详情")
        height = self.screen().availableGeometry().height()
        self._video_label.setFixedHeight(max(62, min(165, height - 486)) if show else 290)
        self.preset.setVisible(not show)
        self.stack.setSpacing(7 if show else 12)
        self.layout().invalidate()
        self.layout().activate()
        if not show:
            self.record.setChecked(False)
        self.setFixedHeight(min(630, max(530, height - 12)) if show else 518)
        screen = self.screen().availableGeometry()
        self.move(
            max(screen.left(), min(self.x(), screen.right() - self.width())),
            max(screen.top(), min(self.y(), screen.bottom() - self.height())),
        )

    def edit(self):
        dlg = Limits(self)
        if dlg.exec():
            self.custom = dlg.custom.copy()
            self.limits_changed.emit(self.custom.copy())
        dlg.deleteLater()

    def update_frame(self, img):
        if self.isVisible():
            self._video_label.setPixmap(
                QPixmap.fromImage(img).scaled(
                    self._video_label.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def show_message(self, text):
        self.note.setText(text)
        self.message_until = time.monotonic() + 4

    def mark(self, tag):
        if not self.record.isChecked():
            self.show_message("请先打开左下角的「记录数值」。")
        elif self.write(tag):
            self.show_message(
                time.strftime("%H:%M:%S") + "  已记录 · " + tag + "    文件：测试记录.jsonl"
            )

    def write(self, tag):
        try:
            LOG.parent.mkdir(exist_ok=True)
            if LOG.exists() and LOG.stat().st_size > 3000000:
                LOG.replace(LOG.with_name("测试记录_上一份.jsonl"))
            with LOG.open("a", encoding="utf8") as stream:
                stream.write(
                    json.dumps(
                        dict(
                            time=datetime.now().isoformat(timespec="milliseconds"),
                            tag=tag,
                            **self.last,
                        ),
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            return True
        except OSError:
            self.show_message("无法写入本地测试记录，请检查目录权限。")
            return False

    def display(self, info):
        if not self.isVisible():
            return
        self.last = info
        self.level = info.get("level", self.level)
        self.preset.setText(
            ("侧倾会马上提醒，其他姿势持续 %d 秒再提醒。" % PRESETS[self.level]["first"])
            if self.profile
            else "让脸和双肩都出现在画面里，像平时一样自然坐好。"
        )
        if self.profile:
            self._cal_btn.setText("重新校准  ·  约 9 秒")
        self.state.setText(info["status"])

        active = info.get("active", [])
        self.state.setStyleSheet("color:#ff8b78;" if active else "color:#a4e2be;")
        if time.monotonic() > self.message_until:
            self.note.setText(
                info.get("quality")
                or (
                    f"这个姿势已持续 {info.get('seconds', 0):.1f} 秒"
                    if info.get("active") and not self.details.isHidden()
                    else "黄线是眼睛，绿线是双肩。画面不会保存。"
                )
            )
        for k, (name, value, limit, bar) in self.rows.items():
            unit = RULES[k][1]
            d = info.get("values", {}).get(k)
            bound = info.get("limits", {}).get(k)
            score = (
                0 if d is None else abs(d) if k in ("tilt", "roll", "shift", "lean") else max(0, d)
            )
            value.setText("—" if d is None else f"{score:.1f}{unit}")
            limit.setText("—" if not bound else f"{bound:g}{unit}")
            bar.setValue(min(100, int(100 * score / bound)) if bound else 0)
            if bar.property("over") != (k in active):
                bar.setProperty("over", k in active)
                bar.style().unpolish(bar)
                bar.style().polish(bar)
                value.setStyleSheet("color:#ff8b78;" if k in active else "")
        if self.record.isChecked() and time.monotonic() >= self.log_at:
            self.write("")
            self.log_at = time.monotonic() + 0.5

    def closeEvent(self, event):
        event.ignore()
        self.hide()
        self.record.setChecked(False)
        self._video_label.setText("等待摄像头画面…")
        self.hidden_by_user.emit()
