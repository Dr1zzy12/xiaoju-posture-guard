"""小橘第三版 · 采集、设备生命周期与桌面适配。"""

import posture_core as core
import ctypes
from ctypes import wintypes
from datetime import date
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

import cv2

# mediapipe 1.5.0 导入时会顺带加载用不到的 drawing_utils -> matplotlib；
# 若环境未安装 matplotlib（如 Python 3.15），注入轻量空模块即可省去 30MB+ 内存并秒启。
try:
    import matplotlib  # noqa: F401
except ModuleNotFoundError:
    import types as _types

    _mpl = _types.ModuleType("matplotlib")
    _mpl_plt = _types.ModuleType("matplotlib.pyplot")
    _mpl.pyplot = _mpl_plt
    sys.modules["matplotlib"] = _mpl
    sys.modules["matplotlib.pyplot"] = _mpl_plt

import mediapipe as mp
from PyQt6.QtCore import (
    QAbstractNativeEventFilter,
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    Qt,
    QThread,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QWidget

# ==================== 基础配置 ====================
APP_NAME = "XiaoJu_PostureGuard_v2"
CAMERA_INDEX = 0
PREVIEW_WIDTH = 440
SENSITIVITY_PRESETS = core.PRESETS
MAX_FULL_DIM_ALPHA = 0.60
STAGE1_FADE_MS = 1800
STAGE2_FADE_MS = 4000
RECOVERY_FADE_MS = 480

POSE_VISIBILITY_THRESHOLD = 0.55

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "XiaoJu"
CONFIG_PATH = DATA_DIR / "xiaoju_config.json"
STATS_PATH = DATA_DIR / "xiaoju_stats.json"
FACE_MODEL_PATH = BASE_DIR / "face_landmarker.task"
POSE_MODEL_PATH = BASE_DIR / "pose_landmarker_lite.task"
IDX_NOSE_TIP = 1
IDX_RIGHT_EYE_OUTER = 33
IDX_LEFT_EYE_OUTER = 263
POSE_LEFT_SHOULDER = 11
POSE_RIGHT_SHOULDER = 12
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
HOTKEY_ID_CALIBRATE = 1201
HOTKEY_ID_PAUSE = 1202
# ==================================================


def safe_log(message: str) -> None:
    if sys.stdout is not None:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class SingleInstanceGuard:
    """Windows 命名互斥锁：防止双击启动多次导致两只小橘互相抢摄像头。"""

    def __init__(self, mutex_name: str = "Local\\XiaoJu_PostureGuard_v2_SingleInstance") -> None:
        self._name = mutex_name
        self._handle = None
        self._already_running = False

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.GetLastError.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, self._name)
        if not handle:
            return True
        ERROR_ALREADY_EXISTS = 183
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            self._already_running = True
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if sys.platform == "win32" and self._handle:
            try:
                kernel32 = ctypes.windll.kernel32
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def show_already_running_notice() -> None:
    """重复启动时的轻量原生提示（无需拉起整套界面）。"""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            user32.MessageBoxW.argtypes = [
                wintypes.HWND,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                ctypes.c_uint,
            ]
            user32.MessageBoxW.restype = ctypes.c_int
            MB_OK = 0x00000000
            MB_ICONINFORMATION = 0x00000040
            MB_TOPMOST = 0x00040000
            user32.MessageBoxW(
                None,
                "小橘已经在后台运行啦！\n若要切换到第五版，请先右键托盘小橘，点击退出，再启动第三版。",
                "小橘体态守护",
                MB_OK | MB_ICONINFORMATION | MB_TOPMOST,
            )
        except Exception:
            pass


def apply_win32_window_flags(hwnd: int, click_through: bool = True) -> None:
    """设置 Win32 永远置顶、无任务栏图标、可选鼠标穿透（支持动态切换穿透/可拖拽）。"""
    if sys.platform != "win32":
        return

    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_TOOLWINDOW = 0x00000080

    ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if click_through:
        new_style = (
            ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        )
    else:
        new_style = (
            (ex_style | WS_EX_LAYERED | WS_EX_TOOLWINDOW) & ~WS_EX_TRANSPARENT & ~WS_EX_NOACTIVATE
        )

    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)

    HWND_TOPMOST = ctypes.c_void_p(-1)
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    user32.SetWindowPos(
        hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
    )


def apply_win32_click_through(hwnd: int) -> None:
    apply_win32_window_flags(hwnd, click_through=True)


def is_fullscreen_app_active() -> bool:
    """精确检测第三方全屏应用（视频/游戏/PPT），自动排除自身进程、桌面与普通最大化窗口。"""
    if sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.windll.shell32
        shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
        shell32.SHQueryUserNotificationState.restype = ctypes.c_long
        state = ctypes.c_int(0)
        if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (3, 4):
            return True

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False

        fg_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
        if fg_pid.value == os.getpid():
            return False

        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetClassNameW(hwnd, cls_buf, 128)
        if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", ctypes.c_ulong),
            ]

        win_rect = RECT()
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
            return False

        user32.MonitorFromWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        hmon = user32.MonitorFromWindow(hwnd, 2)
        if not hmon:
            return False

        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False

        mr = mi.rcMonitor
        return bool(
            win_rect.left <= mr.left
            and win_rect.top <= mr.top
            and win_rect.right >= mr.right
            and win_rect.bottom >= mr.bottom
        )
    except Exception:
        return False


def get_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart_enabled(enabled: bool, target_script: Path | None = None) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                python_dir = Path(sys.executable).resolve().parent
                pythonw = python_dir / "pythonw.exe"
                exe_path = str(pythonw if pythonw.exists() else Path(sys.executable).resolve())
                script_path = str((target_script or (BASE_DIR / "xiaoju_app.py")).resolve())
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{exe_path}" "{script_path}"')
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as exc:
        safe_log(f"设置开机自启失败：{exc}")
        return False


def load_config() -> dict:
    default_cfg = {
        "sensitivity": "medium",
        "auto_pause_fullscreen": True,
        "enable_screen_dim": True,  # True=小橘+柔暗遮罩联动；False=纯小橘提醒不压暗屏幕
        "pet_scale": 2,  # 默认 2× (64px)，小巧不挡工作区；可选 2 / 3 / 4
        "pet_walk_enabled": True,  # 待机时允许在任务栏上慢悠悠散步
        "pet_auto_life": True,  # 待机时偶尔舔爪/打哈欠/伸懒腰
        "pet_click_through": False,  # 鼠标穿透小橘（默认可点击撸猫和拖动）
        "pet_x_ratio": 0.86,  # 默认停靠在屏幕右下角偏左（任务栏上方）
        "profile": None,
        "chime": True,
        "volume": 35,
    }

    source_path = CONFIG_PATH if CONFIG_PATH.exists() else None
    if source_path is None:
        return default_cfg

    try:
        data = json.loads(source_path.read_text(encoding="utf-8"))
        cfg = dict(default_cfg)
        sens = data.get("sensitivity", "medium")
        if sens in SENSITIVITY_PRESETS:
            cfg["sensitivity"] = sens
        cfg["auto_pause_fullscreen"] = bool(data.get("auto_pause_fullscreen", True))
        cfg["enable_screen_dim"] = bool(data.get("enable_screen_dim", True))
        scale = int(data.get("pet_scale", 2))
        cfg["pet_scale"] = scale if scale in (2, 3, 4) else 2
        cfg["pet_walk_enabled"] = bool(data.get("pet_walk_enabled", True))
        cfg["pet_auto_life"] = bool(data.get("pet_auto_life", True))
        cfg["pet_click_through"] = bool(data.get("pet_click_through", False))
        x_ratio = float(data.get("pet_x_ratio", 0.86))
        cfg["pet_x_ratio"] = max(0.02, min(0.96, x_ratio))

        cfg["chime"]=bool(data.get("chime",True))
        if isinstance(data.get("volume"),(float,int)):
            cfg["volume"]=max(5,min(100,int(data["volume"])))
        profile = data.get("profile")
        cfg["profile"] = profile if core.valid(profile) else None
        cfg["custom"] = {
            k: float(v)
            for k, v in data.get("custom", {}).items()
            if k in core.RULES
            and isinstance(v, (float, int))
            and core.RULES[k][3] <= v <= core.RULES[k][4]
        }
        return cfg
    except Exception:
        return default_cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
        )
        tmp.replace(CONFIG_PATH)
    except Exception as exc:
        safe_log(f"保存配置失败：{exc}")


class DailyStatsStore:
    def __init__(self, stats_path: Path | None = None) -> None:
        self._path = stats_path or STATS_PATH
        self._lock = threading.Lock()
        self._day = date.today().isoformat()
        self._good_sec = 0.0
        self._bad_sec = 0.0
        self._reminders = 0
        self._dirty = False
        self._last_save = time.monotonic()
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("date") == self._day:
                self._good_sec = float(data.get("good_seconds", 0.0))
                self._bad_sec = float(data.get("bad_seconds", 0.0))
                self._reminders = int(data.get("reminders", 0))
        except Exception:
            pass

    def _rollover_if_needed(self) -> None:
        today = date.today().isoformat()
        if today != self._day:
            self._day = today
            self._good_sec = 0.0
            self._bad_sec = 0.0
            self._reminders = 0
            self._dirty = True

    def add_duration(self, is_good: bool, seconds: float) -> None:
        if seconds <= 0 or seconds > 5.0:
            return
        with self._lock:
            self._rollover_if_needed()
            if is_good:
                self._good_sec += seconds
            else:
                self._bad_sec += seconds
            self._dirty = True
            if time.monotonic() - self._last_save >= 30.0:
                self._save_unlocked()

    def record_reminder(self) -> None:
        with self._lock:
            self._rollover_if_needed()
            self._reminders += 1
            self._dirty = True
            self._save_unlocked()

    def summary_text(self) -> str:
        with self._lock:
            self._rollover_if_needed()
            total = self._good_sec + self._bad_sec
            if total < 5.0:
                return f"今天已提醒 {self._reminders} 次"
            ratio = int(round((self._good_sec / total) * 100))
            return f"今天坐好 {ratio}% 的时间  ·  提醒 {self._reminders} 次"

    def _save_unlocked(self) -> None:
        try:
            payload = {
                "date": self._day,
                "good_seconds": round(self._good_sec, 1),
                "bad_seconds": round(self._bad_sec, 1),
                "reminders": self._reminders,
            }
            self._path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._dirty = False
            self._last_save = time.monotonic()
        except Exception:
            pass

    def flush(self) -> None:
        with self._lock:
            if self._dirty:
                self._save_unlocked()


class HybridPostureDetector:
    """MediaPipe Face Landmarker + Google Pose Landmarker Lite 混合离线引擎。"""

    def __init__(self) -> None:
        self._last_center = None
        self._retry_at = 0.0
        self._face_mode = ""
        self._face = None
        self._pose = None

        if hasattr(mp, "solutions") and hasattr(mp.solutions, "face_mesh"):
            self._face_mode = "face_mesh"
            self._face = mp.solutions.face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=1,
                refine_landmarks=False,
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5,
            )
        else:
            if not FACE_MODEL_PATH.exists():
                raise FileNotFoundError(f"缺少离线人脸模型文件：{FACE_MODEL_PATH}")
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            self._face_mode = "face_landmarker"
            face_opts = mp_vision.FaceLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_buffer=FACE_MODEL_PATH.read_bytes()),
                running_mode=mp_vision.RunningMode.IMAGE,
                num_faces=1,
                min_face_detection_confidence=0.5,
                min_face_presence_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            self._face = mp_vision.FaceLandmarker.create_from_options(face_opts)

        if POSE_MODEL_PATH.exists():
            try:
                from mediapipe.tasks import python as mp_python
                from mediapipe.tasks.python import vision as mp_vision

                pose_opts = mp_vision.PoseLandmarkerOptions(
                    base_options=mp_python.BaseOptions(
                        model_asset_buffer=POSE_MODEL_PATH.read_bytes()
                    ),
                    running_mode=mp_vision.RunningMode.IMAGE,
                    num_poses=1,
                    min_pose_detection_confidence=0.5,
                    min_pose_presence_confidence=0.5,
                    min_tracking_confidence=0.5,
                )
                self._pose = mp_vision.PoseLandmarker.create_from_options(pose_opts)
                safe_log("Pose Lite 动作引擎已加载（Face + Pose 混合双引擎就绪）。")
            except Exception as exc:
                safe_log(f"Pose Lite 加载失败，自动降级为纯 Face 模式：{exc}")
                self._pose = None

    @property
    def has_pose_engine(self) -> bool:
        return self._pose is not None

    @staticmethod
    def _lm_visible(lm) -> bool:
        vis = getattr(lm, "visibility", 1.0)
        pres = getattr(lm, "presence", 1.0)
        if vis is None:
            vis = 1.0
        if pres is None:
            pres = 1.0
        return (
            vis >= POSE_VISIBILITY_THRESHOLD
            and pres >= POSE_VISIBILITY_THRESHOLD
            and 0.0 <= lm.x <= 1.0
            and 0.0 <= lm.y <= 1.0
        )

    def _detect_pose_metrics(self, mp_image, width: int, height: int):
        self._anchor = None
        self._body_present = False
        if self._pose is None:
            return None
        res = self._pose.detect(mp_image)
        if not res.pose_landmarks:
            return None
        pose_lms = res.pose_landmarks[0]

        # A subset can establish presence but cannot supply a reliable shoulder slope.
        seen = {i for i in (0, 2, 5, 7, 8, 11, 12, 13, 14, 23, 24) if self._lm_visible(pose_lms[i])}
        head = seen & {0, 2, 5, 7, 8}
        torso = seen & {11, 12, 13, 14, 23, 24}
        self._body_present = (
            len(head) >= 3
            or (len(head) >= 2 and len(torso) >= 1)
            or (len(torso) >= 3 and bool(torso & {11, 12}))
        )
        if 0 in head and len(head) >= 2:
            self._anchor = (pose_lms[0].x, pose_lms[0].y)

        sh_l = pose_lms[POSE_LEFT_SHOULDER]
        sh_r = pose_lms[POSE_RIGHT_SHOULDER]
        if not (self._lm_visible(sh_l) and self._lm_visible(sh_r)):
            return None

        p1 = (sh_l.x * width, sh_l.y * height)
        p2 = (sh_r.x * width, sh_r.y * height)
        left_pt, right_pt = (p1, p2) if p1[0] <= p2[0] else (p2, p1)

        dx = right_pt[0] - left_pt[0]
        dy = right_pt[1] - left_pt[1]
        shoulder_width = math.hypot(dx, dy)
        if shoulder_width < width * 0.14:
            return None

        shoulder_angle_deg = math.degrees(math.atan2(dy, dx))
        shoulder_mid_y = (left_pt[1] + right_pt[1]) * 0.5

        return dict(
            width=shoulder_width / width,
            cx=(left_pt[0] + right_pt[0]) / (2 * width),
            cy=shoulder_mid_y / width,
            tilt=shoulder_angle_deg,
            line=(tuple(map(int, left_pt)), tuple(map(int, right_pt))),
        )

    def _find_face(self, rgb, image=None):
        if self._face_mode == "face_mesh":
            faces = self._face.process(rgb).multi_face_landmarks
            return faces[0].landmark if faces else None
        if image is None:
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        faces = self._face.detect(image).face_landmarks
        return faces[0] if faces else None

    def detect(self, bgr_frame):
        h, w = bgr_frame.shape[:2]
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        pose = self._detect_pose_metrics(image, w, h)
        lm = self._find_face(rgb, image)
        x0 = y0 = 0
        rw, rh = w, h
        now = time.monotonic()
        if lm is None and now >= self._retry_at:
            # Only a search hint is retained. All landmark positions must come from this frame.
            self._retry_at = now + 0.25
            if self._anchor:
                cx, cy = self._anchor
            elif self._last_center and now - self._last_center[2] < 3:
                cx, cy, _ = self._last_center
            elif pose:
                cx, cy = pose["cx"], pose["cy"] * w / h - 0.38 * pose["width"] * w / h
            else:
                cx, cy = 0.5, 0.58
            rw, rh = int(w * 0.62), int(h * 0.74)
            x0 = max(0, min(w - rw, int(cx * w - rw / 2)))
            y0 = max(0, min(h - rh, int(cy * h - rh / 2)))
            lm = self._find_face(rgb[y0 : y0 + rh, x0 : x0 + rw].copy())
        face = None
        if lm:

            def point(i):
                return x0 + lm[i].x * rw, y0 + lm[i].y * rh

            a, b = sorted((point(IDX_RIGHT_EYE_OUTER), point(IDX_LEFT_EYE_OUTER)))
            eye = math.dist(a, b)
            head = math.dist(point(10), point(152))
            x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if eye > 12 and head > 20 and 0 <= x < w and 0 <= y < h:
                self._retry_at = 0.0
                self._last_center = (x / w, y / h, now)
                face = dict(
                    size=math.sqrt(eye * head) / w,
                    x=x / w,
                    y=y / w,
                    roll=math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])),
                    turn=(point(IDX_NOSE_TIP)[0] - x) / eye,
                    line=(tuple(map(int, a)), tuple(map(int, b))),
                )
        if not (face or pose or self._body_present):
            return None
        return dict(
            face=face, pose=pose, present=self._body_present, reacquired=bool(face and rw != w)
        )

    def close(self) -> None:
        if self._face is not None:
            try:
                self._face.close()
            except Exception:
                pass
            self._face = None
        if self._pose is not None:
            try:
                self._pose.close()
            except Exception:
                pass
            self._pose = None


class DorsoPostureOverlay(QWidget):
    """Dorso 式极简渐进柔暗层（100% 鼠标穿透、不抢焦点、支持用户一键开关）。"""

    def __init__(self) -> None:
        super().__init__()
        self._progress = 0.0
        self._target_stage = 0
        self._reason_text = ""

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

        self._anim = QPropertyAnimation(self, b"stageProgress", self)
        self._anim.finished.connect(self._on_animation_finished)
        self._sync_screen_geometry()

    def _get_stage_progress(self) -> float:
        return self._progress

    def _set_stage_progress(self, value: float) -> None:
        self._progress = max(0.0, min(2.0, float(value)))
        self.update()

    stageProgress = pyqtProperty(float, fget=_get_stage_progress, fset=_set_stage_progress)

    def _sync_screen_geometry(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.virtualGeometry())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_click_through(int(self.winId()))

    def set_stage(self, stage: int, reason: str = "") -> None:
        stage = max(0, min(2, int(stage)))
        if reason:
            self._reason_text = reason

        if stage == self._target_stage:
            if stage > 0 and self.isVisible():
                self.update()
            return

        self._target_stage = stage
        target_val = float(stage)
        current_val = self._progress

        if stage == 0:
            if not self.isVisible() or current_val <= 0.005:
                self._anim.stop()
                self._progress = 0.0
                self.hide()
                return
            self._anim.stop()
            duration = max(
                120, min(RECOVERY_FADE_MS, int(RECOVERY_FADE_MS * (current_val / 2.0) + 120))
            )
            self._anim.setDuration(min(RECOVERY_FADE_MS, duration))
            self._anim.setStartValue(current_val)
            self._anim.setEndValue(0.0)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim.start()
        else:
            self._sync_screen_geometry()
            if not self.isVisible():
                self.show()
            self._anim.stop()
            base_ms = STAGE1_FADE_MS if stage == 1 else STAGE2_FADE_MS
            delta = abs(target_val - current_val)
            self._anim.setDuration(max(300, int(base_ms * max(0.3, delta))))
            self._anim.setStartValue(current_val)
            self._anim.setEndValue(target_val)
            self._anim.setEasingCurve(QEasingCurve.Type.InOutSine)
            self._anim.start()

    def _on_animation_finished(self) -> None:
        if self._target_stage == 0 and self._progress <= 0.01:
            self._progress = 0.0
            self.hide()

    def paintEvent(self, event) -> None:
        if self._progress <= 0.005:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        screen = QApplication.primaryScreen()
        p_rect = screen.geometry().translated(-rect.topLeft()) if screen is not None else rect

        edge_strength = min(1.0, self._progress)
        full_strength = max(0.0, self._progress - 1.0)

        if edge_strength > 0.0:
            edge_alpha = int(108 * edge_strength * (1.0 - 0.5 * full_strength))
            band = max(56, int(min(p_rect.width(), p_rect.height()) * 0.075))
            r, g, b = 42, 34, 26

            for grad_rect, p1, p2 in (
                (
                    (p_rect.left(), p_rect.top(), p_rect.width(), band),
                    (0, p_rect.top()),
                    (0, p_rect.top() + band),
                ),
                (
                    (p_rect.left(), p_rect.bottom() - band, p_rect.width(), band),
                    (0, p_rect.bottom()),
                    (0, p_rect.bottom() - band),
                ),
                (
                    (p_rect.left(), p_rect.top(), band, p_rect.height()),
                    (p_rect.left(), 0),
                    (p_rect.left() + band, 0),
                ),
                (
                    (p_rect.right() - band, p_rect.top(), band, p_rect.height()),
                    (p_rect.right(), 0),
                    (p_rect.right() - band, 0),
                ),
            ):
                lg = QLinearGradient(float(p1[0]), float(p1[1]), float(p2[0]), float(p2[1]))
                lg.setColorAt(0.0, QColor(r, g, b, edge_alpha))
                lg.setColorAt(1.0, QColor(r, g, b, 0))
                painter.fillRect(*grad_rect, lg)

        if full_strength > 0.0:
            center = rect.center()
            radius = max(rect.width(), rect.height()) * 0.75
            center_a = int(255 * MAX_FULL_DIM_ALPHA * 0.85 * full_strength)
            outer_a = int(255 * MAX_FULL_DIM_ALPHA * full_strength)

            rg = QRadialGradient(float(center.x()), float(center.y()), radius)
            rg.setColorAt(0.0, QColor(18, 22, 32, center_a))
            rg.setColorAt(1.0, QColor(8, 10, 16, outer_a))
            painter.fillRect(rect, rg)

            text_alpha = int(185 * full_strength)
            if text_alpha > 12:
                painter.setPen(QColor(220, 228, 240, text_alpha))
                painter.setFont(QFont("Microsoft YaHei UI", 12))
                hint = self._reason_text or "换个舒服的姿势吧～"
                bottom_box = QRectF(p_rect.left(), p_rect.bottom() - 68, p_rect.width(), 36)
                painter.drawText(bottom_box, Qt.AlignmentFlag.AlignCenter, hint)


class CalibrationGuideOverlay(QWidget):
    """快捷操作提示浮层（鼠标穿透，不抢焦点）。"""

    def __init__(self) -> None:
        super().__init__()
        self._title = ""
        self._subtitle = ""
        self._accent = QColor("#22C55E")
        self._target_corner = None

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

        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.hide)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_win32_click_through(int(self.winId()))

    def show_step(
        self,
        title: str,
        subtitle: str = "",
        corner: str | None = None,
        accent_hex: str = "#22C55E",
        auto_hide_ms: int = 0,
    ) -> None:
        self._title = title
        self._subtitle = subtitle
        self._target_corner = corner
        self._accent = QColor(accent_hex)
        self._auto_hide.stop()

        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.availableGeometry())

        self.update()
        if not self.isVisible():
            self.show()

        if auto_hide_ms > 0:
            self._auto_hide.start(auto_hide_ms)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()

        card_w, card_h = 560, 82 if self._subtitle else 58
        card_rect = QRectF((rect.width() - card_w) / 2, 40, card_w, card_h)
        painter.setBrush(QColor(16, 20, 32, 236))
        painter.setPen(QPen(self._accent, 2))
        painter.drawRoundedRect(card_rect, 16, 16)

        painter.setPen(QColor(245, 248, 255))
        painter.setFont(QFont("Microsoft YaHei UI", 13, QFont.Weight.DemiBold))
        if self._subtitle:
            painter.drawText(
                QRectF(card_rect.left() + 16, card_rect.top() + 12, card_rect.width() - 32, 28),
                Qt.AlignmentFlag.AlignCenter,
                self._title,
            )
            painter.setPen(QColor(185, 200, 224))
            painter.setFont(QFont("Microsoft YaHei UI", 10))
            painter.drawText(
                QRectF(card_rect.left() + 16, card_rect.top() + 44, card_rect.width() - 32, 24),
                Qt.AlignmentFlag.AlignCenter,
                self._subtitle,
            )
        else:
            painter.drawText(card_rect, Qt.AlignmentFlag.AlignCenter, self._title)

        if self._target_corner is not None:
            pad_x, pad_y = 76, 76
            pos_map = {
                "tl": (pad_x, pad_y),
                "tr": (rect.width() - pad_x, pad_y),
                "br": (rect.width() - pad_x, rect.height() - pad_y),
                "bl": (pad_x, rect.height() - pad_y),
                "center": (rect.width() // 2, rect.height() // 2),
            }
            cx, cy = pos_map.get(self._target_corner, (rect.width() // 2, rect.height() // 2))

            halo = QRadialGradient(float(cx), float(cy), 42.0)
            c_outer = QColor(self._accent)
            c_outer.setAlpha(0)
            c_mid = QColor(self._accent)
            c_mid.setAlpha(120)
            halo.setColorAt(0.0, c_mid)
            halo.setColorAt(1.0, c_outer)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(cx - 42, cy - 42, 84, 84)

            painter.setBrush(self._accent)
            painter.setPen(QPen(QColor(255, 255, 255), 3))
            painter.drawEllipse(cx - 14, cy - 14, 28, 28)


class Win32HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, on_calibrate, on_pause) -> None:
        super().__init__()
        self._on_calibrate = on_calibrate
        self._on_pause = on_pause
        self._registered_ids = []
        self.calibrate_label = "Ctrl+Alt+C"
        self.pause_label = "Ctrl+Alt+P"

    def register_all(self) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        user32.RegisterHotKey.restype = wintypes.BOOL
        base_mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT

        for vk, label in ((ord("C"), "Ctrl+Alt+C"), (ord("K"), "Ctrl+Alt+K")):
            if user32.RegisterHotKey(None, HOTKEY_ID_CALIBRATE, base_mods, vk):
                self._registered_ids.append(HOTKEY_ID_CALIBRATE)
                self.calibrate_label = label
                break
        else:
            self.calibrate_label = "未注册"

        for vk, label in ((ord("P"), "Ctrl+Alt+P"), (0x20, "Ctrl+Alt+Space")):
            if user32.RegisterHotKey(None, HOTKEY_ID_PAUSE, base_mods, vk):
                self._registered_ids.append(HOTKEY_ID_PAUSE)
                self.pause_label = label
                break
        else:
            self.pause_label = "未注册"

    def unregister_all(self) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        for hk_id in self._registered_ids:
            user32.UnregisterHotKey(None, hk_id)
        self._registered_ids.clear()

    def nativeEventFilter(self, event_type, message):
        if sys.platform == "win32" and event_type in (
            b"windows_generic_MSG",
            b"windows_dispatcher_MSG",
        ):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    if msg.wParam == HOTKEY_ID_CALIBRATE:
                        QTimer.singleShot(0, self._on_calibrate)
                        return True, 0
                    if msg.wParam == HOTKEY_ID_PAUSE:
                        QTimer.singleShot(0, self._on_pause)
                        return True, 0
            except Exception:
                pass
        return False, 0


class PostureWorker(QThread):
    """后台体态检测线程，向小橘桌宠与遮罩层发射统一联动信号。"""

    frame_ready = pyqtSignal(QImage)
    # pet_state_changed(mode, reason_bubble, dim_stage, hide_pet_for_fullscreen)
    # mode: "good" | "alert" | "warn" | "praise" | "sleep" | "calibrating"
    pet_state_changed = pyqtSignal(str, str, int, bool)
    status_changed = pyqtSignal(str, str)
    stats_updated = pyqtSignal(str)
    calibration_finished = pyqtSignal(bool, str)
    strong_reminder = pyqtSignal()
    profile_updated = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)

    def __init__(self, initial_cfg: dict, stats: DailyStatsStore) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stats = stats

        self._running = True
        self._manual_paused = False
        self._snooze_until = 0.0
        self._auto_pause_fullscreen = initial_cfg["auto_pause_fullscreen"]
        self._preview_enabled = False

        self._sensitivity = initial_cfg["sensitivity"]
        self._profile = initial_cfg["profile"]

        self._request = 0
        self._calibrating = False
        self._custom = initial_cfg.get("custom", {}).copy()

    metrics_ready = pyqtSignal(dict)

    def calibrate(self, enabled=True):
        with self._lock:
            self._request += 1
            self._calibrating = enabled
            if enabled:
                self._snooze_until = 0
                self._manual_paused = False
        self._wake_event.set()

    def update_limits(self, custom):
        with self._lock:
            self._custom = custom.copy()

    def set_manual_paused(self, paused: bool) -> None:
        with self._lock:
            self._manual_paused = paused
            if not paused:
                self._snooze_until = 0.0
        self._wake_event.set()

    def is_snoozing(self):
        with self._lock:
            return self._snooze_until > time.monotonic()

    def snooze_for(self, minutes: int) -> None:
        with self._lock:
            self._manual_paused = False
            self._snooze_until = time.monotonic() + minutes * 60.0
        self._wake_event.set()

    def cancel_snooze(self) -> None:
        with self._lock:
            self._snooze_until = 0.0
            self._manual_paused = False
        self._wake_event.set()

    def set_auto_pause_fullscreen(self, enabled: bool) -> None:
        with self._lock:
            self._auto_pause_fullscreen = enabled
        self._wake_event.set()

    def set_sensitivity(self, level: str) -> None:
        if level in SENSITIVITY_PRESETS:
            with self._lock:
                self._sensitivity = level
            safe_log(f"灵敏度已切换为：{SENSITIVITY_PRESETS[level]['label']}")

    def set_preview_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._preview_enabled = enabled
        self._wake_event.set()

    def stop(self) -> None:
        with self._lock:
            self._running = False
        self._wake_event.set()

    @staticmethod
    def _open_camera(index: int) -> cv2.VideoCapture:
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap = cv2.VideoCapture(index)
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    @staticmethod
    def _release_camera(cap) -> None:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass

    def _read_fresh_frame(self, cap: cv2.VideoCapture, flush: bool):
        if flush:
            cap.grab()
        ret, frame = cap.read()
        if not ret or frame is None:
            return None
        return cv2.flip(frame, 1)

    def _emit_status(self, code: str, text: str, last_emitted: list) -> None:
        if last_emitted[0] != (code, text):
            last_emitted[0] = (code, text)
            self.status_changed.emit(code, text)

    def _emit_pet(
        self, mode: str, bubble_msg: str, dim_stage: int, hide_pet: bool, last_pet: list
    ) -> None:
        payload = (mode, bubble_msg, dim_stage, hide_pet)
        if last_pet[0] != payload:
            last_pet[0] = payload
            self.pet_state_changed.emit(mode, bubble_msg, dim_stage, hide_pet)

    def run(self):
        cap = detector = monitor = cal = None
        last_status, last_pet = [None], [None]
        revision = -1
        options = None
        next_stats = 0

        def status(code, msg):
            self._emit_status(code, msg, last_status)

        def pet(mode="good", msg="", stage=0, hide=False):
            self._emit_pet(mode, msg, stage, hide, last_pet)

        def disconnect(reason, failure=False, hide=False):
            nonlocal cap, monitor, cal
            self._release_camera(cap)
            cap = monitor = cal = None
            pet("sleep", hide=hide)
            status("error" if failure else "paused", reason)
            self._wake_event.wait(1 if failure else 0.6)

        try:
            detector = HybridPostureDetector()
            if not detector.has_pose_engine:
                raise RuntimeError("双肩模型未加载，请检查 pose_landmarker_lite.task")
            while True:
                self._wake_event.clear()
                start = time.monotonic()
                with self._lock:
                    if not self._running:
                        break
                    manual = self._manual_paused
                    left = self._snooze_until - start
                    auto = self._auto_pause_fullscreen
                    preview = self._preview_enabled
                    level = self._sensitivity
                    custom = self._custom.copy()
                    request = self._request
                    calibrating = self._calibrating
                if manual or left > 0:
                    disconnect(
                        "暂停中 · 摄像头关闭"
                        if manual
                        else f"暂休 {math.ceil(left / 60)} 分钟 · 摄像头关闭"
                    )
                    continue
                if auto and is_fullscreen_app_active():
                    disconnect("全屏暂停 · 摄像头关闭", hide=True)
                    continue
                if cap is None:
                    cap = self._open_camera(CAMERA_INDEX)
                    if not cap.isOpened():
                        disconnect("无法打开摄像头，请检查权限和占用，正在重试", True)
                        continue
                frame = self._read_fresh_frame(cap, flush=not preview)
                if frame is None:
                    disconnect("暂时收不到画面，正在重连", True)
                    continue
                data = detector.detect(frame)
                m = core.measure(data)
                now = time.monotonic()
                with self._lock:
                    if (
                        not self._running
                        or self._manual_paused
                        or self._snooze_until > now
                        or self._request != request
                    ):
                        continue
                if revision != request or options != (level, custom):
                    revision = request
                    options = (level, custom)
                    monitor = cal = None
                info = {}
                if calibrating:
                    if cal is None:
                        cal = core.Calibration(now)
                    pet("calibrating")
                    done = False
                    try:
                        profile, msg = cal.feed(m, now)
                        done = profile is not None
                    except ValueError as exc:
                        profile, msg, done = None, str(exc), True
                    if done:
                        with self._lock:
                            if request != self._request:
                                continue
                            self._calibrating = False
                            if profile:
                                self._profile = profile
                        if profile:
                            self.profile_updated.emit(profile)
                        self.calibration_finished.emit(bool(profile), msg)
                        cal = monitor = None
                        pet()
                    info = dict(status=msg)
                    status("warning", msg)
                elif not self._profile:
                    pet()
                    msg = "坐好后，点「记住我的坐姿」" if "gap" in m else "请让面部和双肩同时入镜"
                    info = dict(status=msg)
                    status("warning", msg)
                else:
                    if monitor is None:
                        monitor = core.Monitor(self._profile)
                    info = monitor.step(m, now, level, custom)
                    if info["good"] is not None:
                        self._stats.add_duration(info["good"], info["dt"])
                    if info["chime"]:
                        self.strong_reminder.emit()
                    if info["reminder"]:
                        self._stats.record_reminder()
                    pet(info["mode"], info["message"], info["dim_stage"])
                    status(
                        "alert"
                        if info["stage"] == 2
                        else "warning"
                        if info["active"] or info["quality"]
                        else "normal",
                        info["status"],
                    )
                if now >= next_stats:
                    self.stats_updated.emit(self._stats.summary_text())
                    next_stats = now + 5
                if preview:
                    for key, color in (("face", (75, 212, 255)), ("pose", (130, 235, 84))):
                        if data and data.get(key):
                            a, b = data[key]["line"]
                            cv2.line(frame, a, b, color, 2, cv2.LINE_AA)
                            for xy in (a, b):
                                cv2.circle(frame, xy, 4, color, -1, cv2.LINE_AA)
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    h, w = rgb.shape[:2]
                    q = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888).copy()
                    self.frame_ready.emit(q)
                    self.metrics_ready.emit(
                        dict(
                            info,
                            level=level,
                            reacquired=bool(data and data.get("reacquired")),
                            partial_body=bool(
                                data
                                and data.get("present")
                                and not (data.get("pose") or data.get("face"))
                            ),
                        )
                    )
                self._wake_event.wait(
                    max(
                        0.005,
                        (0.125 if preview or calibrating else 0.2) - (time.monotonic() - start),
                    )
                )
        except Exception as exc:
            self.error_occurred.emit(
                f"检测停止，请检查模型或设备后重启。\n{type(exc).__name__}: {exc}"
            )
        finally:
            self._release_camera(cap)
            if detector is not None:
                detector.close()
            self._stats.flush()
