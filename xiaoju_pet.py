"""
桌宠小橘（XiaoJu）PyQt6 像素精灵渲染与交互模块
特性：
  - 严格最近邻整数缩放（无任何抗锯齿模糊），默认 2× (64×64px) 小巧贴合任务栏，支持 2× / 3× / 4× 切换
  - 像素级精准点击热区：主窗口紧贴 32×32 小橘本体并应用 QPixmap.mask() 透明穿透，
    头顶浮动特效（！/ 爱心 / Zzz）由独立 100% 鼠标穿透浮层渲染，绝不挡底层按钮或滚动条
  - 独立鼠标穿透像素风对话气泡，自动贴合屏幕左右边界不裁字
  - 支持左键拖拽（悬空蹬腿 + 松手重力落回任务栏）、单击摸头撒娇、待机慢速小动作/任务栏散步、右键完整菜单
"""

import json
import random
import time
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QRegion,
    QTransform,
)
from PyQt6.QtWidgets import QApplication, QWidget

from posture_engine import apply_win32_click_through, apply_win32_window_flags

SPRITE_SIZE = 32
PAD_TOP = 21  # 预留给头顶 ! / 爱心 / Zzz 特效（绘制在独立穿透浮层中）
PAD_SIDE = 6
CANVAS_W = SPRITE_SIZE + PAD_SIDE * 2  # 44 逻辑像素（完整含特效画布）
CANVAS_H = SPRITE_SIZE + PAD_TOP  # 46 逻辑像素

PET_PRAISE_LINES = (
    "呼噜呼噜～",
    "喵～继续加油！",
    "摸摸头，好开心～",
    "小橘陪你一起工作！",
)


class XiaoJuAtlas:
    """加载 assets/atlas.json 与全套 32×32 精灵表 + 像素特效。"""

    def __init__(self, assets_dir: Path) -> None:
        self.assets_dir = Path(assets_dir)
        atlas_path = self.assets_dir / "atlas.json"
        if not atlas_path.exists():
            raise FileNotFoundError(f"未找到小橘素材索引文件：{atlas_path}")

        self.meta = json.loads(atlas_path.read_text(encoding="utf-8"))
        self.animations: dict = self.meta["animations"]
        self.fx_meta: dict = self.meta["fx"]

        self.frames: dict[str, list[QPixmap]] = {}
        self.frame_images: dict[str, list[QImage]] = {}
        self.fx_pixmaps: dict[str, list[QPixmap]] = {}
        self._region_cache: dict[tuple[str, int, int, int], QRegion] = {}
        self._load_all()

    def _load_all(self) -> None:
        for anim_name, info in self.animations.items():
            sheet_path = self.assets_dir / info["sheet"]
            sheet = QPixmap(str(sheet_path))
            if sheet.isNull():
                raise FileNotFoundError(f"加载小橘精灵表失败：{sheet_path}")
            count = int(info["frames"])
            sliced = []
            sliced_imgs = []
            for idx in range(count):
                frame_pm = sheet.copy(idx * SPRITE_SIZE, 0, SPRITE_SIZE, SPRITE_SIZE)
                sliced.append(frame_pm)
                sliced_imgs.append(frame_pm.toImage())
            self.frames[anim_name] = sliced
            self.frame_images[anim_name] = sliced_imgs

        for fx_name, items in self.fx_meta.items():
            pix_list = []
            for item in items:
                p = self.assets_dir / item["file"]
                pm = QPixmap(str(p))
                if pm.isNull():
                    raise FileNotFoundError(f"加载小橘特效失败：{p}")
                pix_list.append(pm)
            self.fx_pixmaps[fx_name] = pix_list

    def get_hit_region(self, anim_name: str, frame_idx: int, facing: int, scale: int) -> QRegion:
        """缓存指定动作帧的精确像素遮罩 QRegion（透明像素自动穿透，不挡底层鼠标）。"""
        frames = self.frames.get(anim_name)
        if not frames:
            return QRegion(0, 0, SPRITE_SIZE * scale, SPRITE_SIZE * scale)
        idx = frame_idx % len(frames)
        key = (anim_name, idx, facing, scale)
        cached = self._region_cache.get(key)
        if cached is not None:
            return cached

        pm = frames[idx]
        if facing == -1:
            pm = pm.transformed(QTransform().scale(-1, 1), Qt.TransformationMode.FastTransformation)
        scaled = pm.scaled(
            SPRITE_SIZE * scale,
            SPRITE_SIZE * scale,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        region = QRegion(scaled.mask())
        self._region_cache[key] = region
        return region


def create_xiaoju_tray_icon(atlas: XiaoJuAtlas, status_hex: str) -> QIcon:
    """使用小橘像素头像 + 右下角状态彩点生成系统托盘图标。"""
    size = 64
    canvas = QPixmap(size, size)
    canvas.fill(Qt.GlobalColor.transparent)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

    idle0 = atlas.frames["idle"][0]
    painter.drawPixmap(0, 0, size, size, idle0)

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor(status_hex))
    painter.setPen(QPen(QColor("#1E1B18"), 3))
    painter.drawEllipse(size - 22, size - 22, 18, 18)
    painter.end()
    return QIcon(canvas)


class PetFxOverlay(QWidget):
    """独立 100% 鼠标穿透的头顶像素特效层（绘制 ! / 爱心 / Zzz，待机无特效时自动隐藏）。"""

    def __init__(self, atlas: XiaoJuAtlas) -> None:
        super().__init__()
        self._atlas = atlas
        self._anim = "idle"
        self._frame_idx = 0
        self._facing = -1
        self._scale = 2

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_click_through(int(self.winId()))

    def sync(
        self,
        pet_x: int,
        pet_y: int,
        anim: str,
        frame_idx: int,
        facing: int,
        scale: int,
        pet_visible: bool,
    ) -> None:
        self._anim = anim
        self._frame_idx = frame_idx
        self._facing = facing
        self._scale = scale

        meta = self._atlas.animations.get(anim, {})
        active_fx = [tr for tr in meta.get("fx", []) if tr.get("fx") != "bubble"]
        if not pet_visible or (not active_fx and anim != "warn"):
            if self.isVisible():
                self.hide()
            return

        self.setFixedSize(CANVAS_W * scale, CANVAS_H * scale)
        self.move(pet_x - PAD_SIDE * scale, pet_y - PAD_TOP * scale)
        if not self.isVisible():
            self.show()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        draw_active_fx(painter, self._atlas, self._anim, self._frame_idx, self._facing, self._scale)


def draw_alarm(p, anim, frame, facing, scale):
    """Draw manga anger veins and impact strokes in the transparent, click-through layer."""
    p.save()
    p.scale(scale, scale)
    if facing < 0:
        p.translate(CANVAS_W, 0)
        p.scale(-1, 1)
    pulse = frame % 4 in (1, 2)
    p.translate(0, 0 if pulse else 2)
    red = QColor("#ff3647" if pulse else "#f54843")
    border = QColor("#541325")
    cream = QColor("#fff2cb")

    def pixels(points):
        for size, color in [(2, border), (1, cream), (0, red)]:
            for x, y, w, h in points:
                p.fillRect(x - size, y - size, w + size * 2, h + size * 2, color)

    # Four inward-facing, bent red strokes.
    points = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            for x, y in ((3, 8), (3, 7), (3, 6), (3, 5), (4, 4), (5, 3), (6, 3), (7, 3), (8, 3)):
                points.append((14 + sx * x - 1, 12 + sy * y - 1, 2, 2))
    pixels(points)
    marks = [(30, 4, 5, 9), (31, 13, 3, 3), (31, 19, 3, 3)]
    if anim == "warn":
        marks.extend([(38, 6, 3, 9), (38, 18, 3, 3)])
    pixels(marks)
    p.fillRect(31, 5, 1, 6, cream)
    if pulse:
        p.fillRect(3, 19, 2, 4, red)
        p.fillRect(2, 20, 4, 2, red)
    p.restore()


def draw_active_fx(
    painter: QPainter, atlas: XiaoJuAtlas, anim: str, frame_idx: int, facing: int, scale: int
) -> None:
    """在以 (PAD_SIDE*s, PAD_TOP*s) 为精灵原点的画布上绘制当前帧像素特效。"""
    meta = atlas.animations.get(anim, {})
    frames = atlas.frames.get(anim)
    if not frames:
        return
    idx = frame_idx % len(frames)
    if anim in ("alert", "warn"):
        draw_alarm(painter, anim, idx, facing, scale)
        return

    for tr in meta.get("fx", []):
        fx_name = tr.get("fx")
        if fx_name == "bubble":
            continue
        y_spec = tr.get("y")
        y_val = y_spec[idx % len(y_spec)] if isinstance(y_spec, list) else y_spec
        if y_val is None:
            continue
        fx_list = atlas.fx_pixmaps.get(fx_name)
        if not fx_list:
            continue
        fx_pm = fx_list[int(tr.get("frame", 0)) % len(fx_list)]
        fx_w, fx_h = fx_pm.width(), fx_pm.height()
        raw_x = int(tr.get("x", 0))
        draw_x = (PAD_SIDE + (raw_x if facing == 1 else SPRITE_SIZE - raw_x - fx_w)) * scale
        draw_y = (PAD_TOP + int(y_val)) * scale
        painter.drawPixmap(draw_x, draw_y, fx_w * scale, fx_h * scale, fx_pm)


class PetSpeechBubble(QWidget):
    """小橘头顶像素风对话气泡（永远置顶、鼠标穿透、自动防屏幕边缘裁切）。"""

    def __init__(self) -> None:
        super().__init__()
        self._text = ""
        self._pointer_x_ratio = 0.5

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_click_through(int(self.winId()))

    def show_bubble(
        self, text: str, anchor_center_x: int, anchor_top_y: int, auto_hide_ms: int = 0
    ) -> None:
        self._text = text
        self._hide_timer.stop()

        fm = QFontMetrics(self._font)
        text_w = fm.horizontalAdvance(text)
        text_h = fm.height()

        pad_x, pad_y = 11, 6
        tail_h = 8
        shadow_pad = 4
        w = max(84, text_w + pad_x * 2 + 6 + shadow_pad)
        h = text_h + pad_y * 2 + 6 + tail_h + shadow_pad
        self.resize(w, h)

        self.reposition(anchor_center_x, anchor_top_y)
        self.update()
        if not self.isVisible():
            self.show()

        if auto_hide_ms > 0:
            self._hide_timer.start(auto_hide_ms)

    def reposition(self, anchor_center_x: int, anchor_top_y: int) -> None:
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen is not None else None

        desired_x = anchor_center_x - self.width() // 2
        desired_y = anchor_top_y - self.height() + 2

        if geo is not None:
            clamped_x = max(geo.left() + 8, min(geo.right() - self.width() - 8, desired_x))
            clamped_y = max(geo.top() + 8, desired_y)
        else:
            clamped_x, clamped_y = desired_x, desired_y

        rel_x = anchor_center_x - clamped_x
        self._pointer_x_ratio = max(0.16, min(0.84, rel_x / max(1, self.width())))

        self.move(int(clamped_x), int(clamped_y))
        self.update()

    def hide_bubble(self) -> None:
        self._hide_timer.stop()
        self.hide()

    def paintEvent(self, event) -> None:
        if not self._text:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        tail_h = 7
        shadow_off = 3
        box_w = self.width() - shadow_off - 1
        box_h = self.height() - tail_h - shadow_off - 1

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(74, 42, 30, 72))
        painter.drawRoundedRect(shadow_off, shadow_off, box_w, box_h, 3, 3)

        painter.setBrush(QColor("#FFFDF8"))
        painter.setPen(QPen(QColor("#4A2A1E"), 2))
        painter.drawRoundedRect(1, 1, box_w - 1, box_h - 1, 3, 3)

        px = float(int(box_w * self._pointer_x_ratio))
        bh = float(box_h)
        th = float(tail_h)
        outer_tri = QPolygonF(
            [
                QPointF(px - 6.0, bh - 1.0),
                QPointF(px + 6.0, bh - 1.0),
                QPointF(px, bh + th),
            ]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#4A2A1E"))
        painter.drawPolygon(outer_tri)

        inner_tri = QPolygonF(
            [
                QPointF(px - 4.0, bh - 2.0),
                QPointF(px + 4.0, bh - 2.0),
                QPointF(px, bh + th - 3.0),
            ]
        )
        painter.setBrush(QColor("#FFFDF8"))
        painter.drawPolygon(inner_tri)

        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setPen(QColor("#3A2218"))
        painter.setFont(self._font)
        painter.drawText(
            QRectF(2, 1, box_w - 3, box_h - 2), Qt.AlignmentFlag.AlignCenter, self._text
        )


class XiaoJuPetWidget(QWidget):
    """常驻 Windows 任务栏上方的小橘像素桌宠窗口（精确紧贴 32×32 本体 + 像素级透明穿透）。"""

    context_menu_requested = pyqtSignal(QPoint)
    position_ratio_changed = pyqtSignal(float)

    def __init__(
        self,
        atlas: XiaoJuAtlas,
        scale: int = 2,
        walk_enabled: bool = True,
        auto_life: bool = True,
        click_through: bool = False,
        initial_x_ratio: float = 0.86,
    ) -> None:
        super().__init__()
        self._atlas = atlas
        self._scale = scale if scale in (2, 3, 4) else 2
        self._walk_enabled = walk_enabled
        self._auto_life = auto_life
        self._click_through = click_through
        self._x_ratio = max(0.02, min(0.96, float(initial_x_ratio)))

        self._facing = -1
        self._posture_mode = "good"
        self._current_anim = "idle"
        self._frame_idx = 0
        self._last_frame_ms = time.monotonic() * 1000.0
        self._last_life_at = time.monotonic()
        self._next_life_delay = random.uniform(11.0, 20.0)
        self._walk_end_at = 0.0
        self._hidden_for_fullscreen = False

        self._dragging = False
        self._drag_moved = False
        self._drag_press_global = QPoint()
        self._drag_offset = QPoint()
        self._prev_anim_before_drag = "idle"
        self._falling = False
        self._fall_vy = 0.0

        self._fx_overlay = PetFxOverlay(atlas)
        self._bubble = PetSpeechBubble()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self._apply_scale_size(reposition=True)

        self._last_tick = time.monotonic()
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(33)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_timer.start()

    @property
    def current_scale(self) -> int:
        return self._scale

    @property
    def current_anim(self) -> str:
        return self._current_anim

    @property
    def speech_bubble(self) -> PetSpeechBubble:
        return self._bubble

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_window_flags(int(self.winId()), click_through=self._click_through)
        self._sync_aux_overlays()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._fx_overlay.hide()

    def is_point_on_cat_body(self, local_x: int, local_y: int) -> bool:
        """检查本地坐标是否落在小橘本体非透明像素内（用于单测验证像素热区）。"""
        region = self._atlas.get_hit_region(
            self._current_anim, self._frame_idx, self._facing, self._scale
        )
        return region.contains(QPoint(int(local_x), int(local_y)))

    def _update_pixel_mask(self) -> None:
        """应用逐像素透明窗口遮罩，只让小橘本体像素响应鼠标，四周透明区域彻底穿透。"""
        region = self._atlas.get_hit_region(
            self._current_anim, self._frame_idx, self._facing, self._scale
        )
        if not region.isEmpty():
            self.setMask(region)

    def _taskbar_ground_y(self) -> int:
        screen = QApplication.primaryScreen()
        if screen is None:
            return 600
        geo = screen.availableGeometry()
        return geo.bottom() - self.height() + self._scale

    def _clamp_x(self, x: int) -> int:
        screen = QApplication.primaryScreen()
        if screen is None:
            return max(0, x)
        geo = screen.availableGeometry()
        return max(geo.left() + 4, min(geo.right() - self.width() - 4, x))

    def _apply_scale_size(self, reposition: bool = False) -> None:
        self.setFixedSize(SPRITE_SIZE * self._scale, SPRITE_SIZE * self._scale)
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if reposition:
                x = geo.left() + int((geo.width() - self.width()) * self._x_ratio)
            else:
                x = self.x()
            self.move(self._clamp_x(x), self._taskbar_ground_y())
        self._update_pixel_mask()
        self._sync_aux_overlays()
        self.update()

    def set_scale(self, scale: int) -> None:
        if scale not in (2, 3, 4) or scale == self._scale:
            return
        self._scale = scale
        self._apply_scale_size(reposition=False)

    def set_walk_enabled(self, enabled: bool) -> None:
        self._walk_enabled = enabled
        if not enabled and self._current_anim == "walk":
            self._set_anim("idle")

    def set_auto_life(self, enabled: bool) -> None:
        self._auto_life = enabled

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        if self.isVisible():
            apply_win32_window_flags(int(self.winId()), click_through=enabled)

    def set_facing(self, facing: int) -> None:
        self._facing = 1 if facing >= 0 else -1
        self._update_pixel_mask()
        self._sync_aux_overlays()
        self.update()

    def _sync_aux_overlays(self) -> None:
        visible = self.isVisible() and not self._hidden_for_fullscreen
        self._fx_overlay.sync(
            self.x(),
            self.y(),
            self._current_anim,
            self._frame_idx,
            self._facing,
            self._scale,
            visible,
        )
        if self._bubble.isVisible():
            anchor_x = self.x() + self.width() // 2
            anchor_y = (
                self.y() - (22 if self._posture_mode in ("alert", "warn") else 10) * self._scale
            )
            self._bubble.reposition(anchor_x, anchor_y)

    def show_bubble(self, text: str, auto_hide_ms: int = 0) -> None:
        if self._hidden_for_fullscreen or not self.isVisible():
            return
        anchor_x = self.x() + self.width() // 2
        anchor_y = self.y() - (22 if self._posture_mode in ("alert", "warn") else 10) * self._scale
        self._bubble.show_bubble(text, anchor_x, anchor_y, auto_hide_ms=auto_hide_ms)

    def hide_bubble(self) -> None:
        self._bubble.hide_bubble()

    def _set_anim(self, anim_name: str, reset: bool = True) -> None:
        if anim_name not in self._atlas.animations:
            return
        self._current_anim = anim_name
        if reset:
            self._frame_idx = 0
            self._last_frame_ms = time.monotonic() * 1000.0
        self._update_pixel_mask()
        self._sync_aux_overlays()
        self.update()

    def apply_posture_state(
        self, mode: str, bubble_msg: str = "", hide_for_fullscreen: bool = False
    ) -> None:
        self._hidden_for_fullscreen = hide_for_fullscreen
        if hide_for_fullscreen:
            self._bubble.hide_bubble()
            self._fx_overlay.hide()
            self.hide()
            return
        if not self.isVisible():
            self.show()

        self._posture_mode = mode
        if self._dragging:
            return

        if mode == "good":
            if self._current_anim in ("alert", "warn", "sleep"):
                self._set_anim("idle")
                self._last_life_at = time.monotonic()
            if not self._bubble._hide_timer.isActive():
                self._bubble.hide_bubble()
        elif mode == "calibrating":
            self._set_anim("idle")
            self._bubble.hide_bubble()
        elif mode == "alert":
            self._set_anim("alert")
            if bubble_msg:
                self.show_bubble(bubble_msg, auto_hide_ms=0)
            else:
                self._bubble.hide_bubble()
        elif mode == "warn":
            self._set_anim("warn")
            if bubble_msg:
                self.show_bubble(bubble_msg, auto_hide_ms=0)
        elif mode == "praise":
            self._set_anim("happy")
            self.show_bubble(bubble_msg or "坐直啦，好棒～", auto_hide_ms=2400)
        elif mode == "sleep":
            self._set_anim("sleep")
            self._bubble.hide_bubble()

    def trigger_pet_happy(self) -> None:
        if self._posture_mode in ("alert", "warn", "calibrating"):
            return
        self._set_anim("happy")
        self.show_bubble(random.choice(PET_PRAISE_LINES), auto_hide_ms=2000)

    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = min(0.08, max(0.001, now - self._last_tick))
        self._last_tick = now

        if self._hidden_for_fullscreen:
            return

        meta = self._atlas.animations[self._current_anim]
        now_ms = now * 1000.0
        if now_ms - self._last_frame_ms >= meta["ms"]:
            self._last_frame_ms = now_ms
            self._frame_idx += 1
            if self._frame_idx >= meta["frames"]:
                if meta["loop"]:
                    self._frame_idx = 0
                else:
                    if self._posture_mode == "praise":
                        self._posture_mode = "good"
                    if self._posture_mode == "sleep":
                        self._set_anim("sleep")
                    else:
                        self._set_anim("idle")
                        self._last_life_at = now
                        self._next_life_delay = random.uniform(12.0, 24.0)
            self._update_pixel_mask()
            self._sync_aux_overlays()
            self.update()

        if self._falling and not self._dragging:
            ground_y = self._taskbar_ground_y()
            self._fall_vy += 1800.0 * dt
            next_y = int(self.y() + self._fall_vy * dt)
            if next_y >= ground_y:
                self.move(self._clamp_x(self.x()), ground_y)
                self._falling = False
                self._fall_vy = 0.0
                self._save_x_ratio()
            else:
                self.move(self.x(), next_y)
            self._sync_aux_overlays()

        if (
            self._posture_mode == "good"
            and not self._dragging
            and not self._falling
            and self._auto_life
            and self._current_anim == "idle"
            and (now - self._last_life_at) >= self._next_life_delay
        ):
            self._last_life_at = now
            self._next_life_delay = random.uniform(12.0, 24.0)
            pool = ["lick", "yawn", "stretch"]
            if self._walk_enabled:
                pool.append("walk")
            pick = random.choice(pool)
            self._set_anim(pick)
            if pick == "walk":
                self._facing = random.choice((-1, 1))
                self._walk_end_at = now + random.uniform(2.2, 4.2)

        if self._current_anim == "walk" and not self._dragging and not self._falling:
            if now >= self._walk_end_at:
                self._set_anim("idle")
                self._last_life_at = now
                self._save_x_ratio()
            else:
                speed = 24.0 * self._scale
                nx = self.x() + int(round(self._facing * speed * dt))
                screen = QApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    min_x = geo.left() + 12
                    max_x = geo.right() - self.width() - 12
                    if nx <= min_x:
                        nx = min_x
                        self._facing = 1
                    elif nx >= max_x:
                        nx = max_x
                        self._facing = -1
                self.move(nx, self._taskbar_ground_y())
                self._sync_aux_overlays()

    def _save_x_ratio(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        span = max(1, geo.width() - self.width())
        self._x_ratio = max(0.02, min(0.96, (self.x() - geo.left()) / span))
        self.position_ratio_changed.emit(self._x_ratio)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._falling = False
            self._drag_press_global = event.globalPosition().toPoint()
            self._drag_offset = self._drag_press_global - self.pos()
            self._prev_anim_before_drag = (
                self._current_anim if self._current_anim != "drag" else "idle"
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self.context_menu_requested.emit(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            gpos = event.globalPosition().toPoint()
            if not self._drag_moved and (gpos - self._drag_press_global).manhattanLength() >= 6:
                self._drag_moved = True
                self._set_anim("drag")
                self._bubble.hide_bubble()
            if self._drag_moved:
                target = gpos - self._drag_offset
                screen = QApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    nx = max(geo.left(), min(geo.right() - self.width(), target.x()))
                    ny = max(geo.top(), min(self._taskbar_ground_y(), target.y()))
                    self.move(nx, ny)
                else:
                    self.move(target)
                self._sync_aux_overlays()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._drag_moved:
                self._falling = self.y() < self._taskbar_ground_y()
                self._fall_vy = 0.0
                if not self._falling:
                    self._save_x_ratio()
                if self._posture_mode == "alert":
                    self._set_anim("alert")
                elif self._posture_mode == "warn":
                    self._set_anim("warn")
                elif self._posture_mode == "sleep":
                    self._set_anim("sleep")
                else:
                    self._set_anim(self._prev_anim_before_drag)
            else:
                self.trigger_pet_happy()
            event.accept()

    def render_frame_to_pixmap(self) -> QPixmap:
        """导出完整帧（本体 + 头顶像素特效）为透明底 QPixmap，用于视觉质检。"""
        s = self._scale
        pm = QPixmap(CANVAS_W * s, CANVAS_H * s)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        frames = self._atlas.frames.get(self._current_anim)
        if frames:
            sprite = frames[self._frame_idx % len(frames)]
            if self._facing == -1:
                sprite = sprite.transformed(
                    QTransform().scale(-1, 1), Qt.TransformationMode.FastTransformation
                )
            painter.drawPixmap(PAD_SIDE * s, PAD_TOP * s, SPRITE_SIZE * s, SPRITE_SIZE * s, sprite)
            draw_active_fx(
                painter, self._atlas, self._current_anim, self._frame_idx, self._facing, s
            )
        painter.end()
        return pm

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        frames = self._atlas.frames.get(self._current_anim)
        if not frames:
            return
        sprite = frames[self._frame_idx % len(frames)]
        if self._facing == -1:
            sprite = sprite.transformed(
                QTransform().scale(-1, 1), Qt.TransformationMode.FastTransformation
            )
        s = self._scale
        painter.drawPixmap(0, 0, SPRITE_SIZE * s, SPRITE_SIZE * s, sprite)

    def shutdown(self) -> None:
        self._tick_timer.stop()
        self._fx_overlay.hide()
        self._fx_overlay.close()
        self._bubble.hide_bubble()
        self._bubble.close()
        self.hide()
        self.close()
