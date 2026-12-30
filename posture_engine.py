"""
PostureGuard v3 深度专注检测引擎（供桌宠小橘 XiaoJu v2 集成调用）
包含：
  - MediaPipe Face Landmarker + Google Pose Landmarker Lite 混合离线检测器
  - 「四角安全区 + 坏坐姿亲身示范」个性化阈值解算
  - 运动门控、往椅背后靠豁免、蓄水池计时、冷静期、全屏应用自动暂停
  - Dorso 式极简渐进柔暗全屏遮罩 & 四角引导校准浮层 & Win32 全局热键
"""

import ctypes
from ctypes import wintypes
from datetime import date
import gc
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
import numpy as np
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
DETECT_FPS = 3.0                 # 后台 3Hz 低功耗检测
PREVIEW_WIDTH = 420

PITCH_DOWN_EXTRA_DEG = 12.0
PITCH_UP_EXTRA_DEG = 18.0
YAW_TURN_EXTRA_DEG = 18.0

SENSITIVITY_PRESETS = {
    "low": {
        "label": "低（极简防打扰）",
        "bad_blend": 0.80,
        "min_nose_margin": 0.055,
        "min_eye_ratio": 1.22,
        "min_neck_drop": 0.22,
        "shoulder_extra_deg": 12.5,
        "stage1_seconds": 15.0,
        "stage2_seconds": 30.0,
        "cooldown_seconds": 25.0,
    },
    "medium": {
        "label": "中（深度专注推荐）",
        "bad_blend": 0.65,
        "min_nose_margin": 0.040,
        "min_eye_ratio": 1.16,
        "min_neck_drop": 0.16,
        "shoulder_extra_deg": 9.5,
        "stage1_seconds": 10.0,
        "stage2_seconds": 20.0,
        "cooldown_seconds": 15.0,
    },
    "high": {
        "label": "高（积极纠姿）",
        "bad_blend": 0.48,
        "min_nose_margin": 0.030,
        "min_eye_ratio": 1.12,
        "min_neck_drop": 0.12,
        "shoulder_extra_deg": 7.5,
        "stage1_seconds": 6.0,
        "stage2_seconds": 12.0,
        "cooldown_seconds": 10.0,
    },
}

EMA_ALPHA = 0.42
MOTION_GATE_THRESHOLD = 0.024
LEAN_BACK_EYE_FACTOR = 0.93

MAX_FULL_DIM_ALPHA = 0.60
STAGE1_FADE_MS = 1800
STAGE2_FADE_MS = 4000
RECOVERY_FADE_MS = 480

POSE_VISIBILITY_THRESHOLD = 0.55

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "xiaoju_config.json"
STATS_PATH = BASE_DIR / "xiaoju_stats.json"
FACE_MODEL_PATH = BASE_DIR / "face_landmarker.task"
POSE_MODEL_PATH = BASE_DIR / "pose_landmarker_lite.task"
LEGACY_V3_CONFIG_PATH = BASE_DIR / "posture_config_v3.json"

IDX_NOSE_TIP = 1
IDX_CHIN = 152
IDX_RIGHT_EYE_OUTER = 33
IDX_LEFT_EYE_OUTER = 263
IDX_RIGHT_MOUTH = 61
IDX_LEFT_MOUTH = 291

POSE_LEFT_EAR = 7
POSE_RIGHT_EAR = 8
POSE_LEFT_SHOULDER = 11
POSE_RIGHT_SHOULDER = 12

MODEL_POINTS_3D = np.array(
    [
        (0.0, 0.0, 0.0),
        (0.0, 63.6, 12.5),
        (-43.3, -32.7, 26.0),
        (43.3, -32.7, 26.0),
        (-28.9, 28.9, 24.1),
        (28.9, 28.9, 24.1),
    ],
    dtype=np.float64,
)

POSE_PNP_IDS = (
    IDX_NOSE_TIP,
    IDX_CHIN,
    IDX_RIGHT_EYE_OUTER,
    IDX_LEFT_EYE_OUTER,
    IDX_RIGHT_MOUTH,
    IDX_LEFT_MOUTH,
)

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
            user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_uint]
            user32.MessageBoxW.restype = ctypes.c_int
            MB_OK = 0x00000000
            MB_ICONINFORMATION = 0x00000040
            MB_TOPMOST = 0x00040000
            user32.MessageBoxW(
                None,
                "小橘已经在后台运行啦！\n请查看任务栏右下角的托盘图标或屏幕上的小橘。",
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
        new_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    else:
        new_style = (ex_style | WS_EX_LAYERED | WS_EX_TOOLWINDOW) & ~WS_EX_TRANSPARENT & ~WS_EX_NOACTIVATE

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
    """加载小橘配置；首次启动时若存在 PostureGuard_v3 校准记录，自动继承。"""
    default_cfg = {
        "sensitivity": "medium",
        "auto_pause_fullscreen": True,
        "enable_screen_dim": True,      # True=小橘+柔暗遮罩联动；False=纯小橘提醒不压暗屏幕
        "pet_scale": 2,                 # 默认 2× (64px)，小巧不挡工作区；可选 2 / 3 / 4
        "pet_walk_enabled": True,       # 待机时允许在任务栏上慢悠悠散步
        "pet_auto_life": True,          # 待机时偶尔舔爪/打哈欠/伸懒腰
        "pet_click_through": False,     # 鼠标穿透小橘（默认可点击撸猫和拖动）
        "pet_x_ratio": 0.86,            # 默认停靠在屏幕右下角偏左（任务栏上方）
        "profile": None,
    }

    source_path = CONFIG_PATH if CONFIG_PATH.exists() else None
    imported_legacy = False
    if source_path is None and LEGACY_V3_CONFIG_PATH.exists():
        source_path = LEGACY_V3_CONFIG_PATH
        imported_legacy = True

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

        profile = data.get("profile")
        if isinstance(profile, dict) and "safe_nose_y_max" in profile and "safe_eye_dist_max" in profile:
            cleaned, fixed = sanitize_profile(profile)
            cfg["profile"] = cleaned
            if imported_legacy or fixed:
                if imported_legacy:
                    safe_log("已自动继承 PostureGuard v3 的四角双态校准数据。")
                if fixed:
                    safe_log("检测到历史校准数据中的异常坏坐姿项，已自动清洗并回退默认安全余量。")
                save_config(cfg)
        return cfg
    except Exception:
        return default_cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        safe_log(f"保存配置失败：{exc}")


def sanitize_profile(profile: dict) -> tuple[dict, bool]:
    """
    校验并清洗校准档案里的坏坐姿样本：
    若某项坏坐姿样本反而比安全区更好（如示范时坐太直或来不及弯腰），清空该项使其回退默认安全余量。
    返回 (清洗后的 profile, 是否有异常被清洗)。
    """
    cleaned = dict(profile)
    changed = False

    safe_nose_max = float(cleaned["safe_nose_y_max"])
    safe_eye_max = float(cleaned["safe_eye_dist_max"])
    safe_neck_min = cleaned.get("safe_neck_ratio_min")

    bad_nose = cleaned.get("bad_nose_y")
    if bad_nose is not None and float(bad_nose) < safe_nose_max + 0.015:
        cleaned["bad_nose_y"] = None
        changed = True

    bad_eye = cleaned.get("bad_eye_dist")
    if bad_eye is not None and float(bad_eye) < safe_eye_max * 1.05:
        cleaned["bad_eye_dist"] = None
        changed = True

    bad_neck = cleaned.get("bad_neck_ratio")
    if bad_neck is not None:
        if safe_neck_min is None or float(safe_neck_min) <= 0.05 or float(bad_neck) > float(safe_neck_min) * 0.94:
            cleaned["bad_neck_ratio"] = None
            changed = True

    return cleaned, changed


def build_calibrated_profile(safe_samples: list[dict], bad_samples: list[dict]) -> tuple[dict, bool, str]:
    """
    从四角安全采样 + 坏坐姿亲身示范构建个人校准档案，并严格校验坏示范合理性。
    返回: (profile, bad_demo_valid, warning_note)
    """
    safe_pose = [s["pose"] for s in safe_samples if s.get("pose") is not None]
    safe_necks = [p["neck_ratio"] for p in safe_pose if p.get("neck_ratio") is not None]
    bad_pose = [s["pose"] for s in bad_samples if s.get("pose") is not None]
    bad_necks = [p["neck_ratio"] for p in bad_pose if p.get("neck_ratio") is not None]

    raw_profile = {
        "safe_nose_y_max": float(np.percentile([s["nose_y"] for s in safe_samples], 95)),
        "safe_nose_y_min": float(np.percentile([s["nose_y"] for s in safe_samples], 10)),
        "safe_eye_dist_max": float(np.percentile([s["eye_dist"] for s in safe_samples], 95)),
        "safe_eye_dist_min": float(np.percentile([s["eye_dist"] for s in safe_samples], 10)),
        "safe_pitch_min": float(np.percentile([s["pitch"] for s in safe_samples], 5)),
        "safe_pitch_max": float(np.percentile([s["pitch"] for s in safe_samples], 95)),
        "safe_yaw_min": float(np.percentile([s["yaw"] for s in safe_samples], 5)),
        "safe_yaw_max": float(np.percentile([s["yaw"] for s in safe_samples], 95)),
        "safe_shoulder_min": (
            float(np.percentile([p["shoulder_angle"] for p in safe_pose], 5))
            if len(safe_pose) >= 2
            else None
        ),
        "safe_shoulder_max": (
            float(np.percentile([p["shoulder_angle"] for p in safe_pose], 95))
            if len(safe_pose) >= 2
            else None
        ),
        "safe_neck_ratio_min": (
            float(np.percentile(safe_necks, 10)) if len(safe_necks) >= 2 else None
        ),
        "bad_nose_y": float(np.median([s["nose_y"] for s in bad_samples])) if bad_samples else None,
        "bad_eye_dist": float(np.median([s["eye_dist"] for s in bad_samples])) if bad_samples else None,
        "bad_neck_ratio": float(np.median(bad_necks)) if bad_necks else None,
    }

    profile, _ = sanitize_profile(raw_profile)
    valid_axes = []
    if profile["bad_nose_y"] is not None:
        valid_axes.append("塌腰")
    if profile["bad_eye_dist"] is not None:
        valid_axes.append("凑近")
    if profile["bad_neck_ratio"] is not None:
        valid_axes.append("缩脖")

    if valid_axes:
        return profile, True, f"已学习你的专属坏坐姿底线（{'/'.join(valid_axes)}）"
    return (
        profile,
        False,
        "第 2 步未检测到明显瘫坐/凑近，已保留四角安全区并暂用默认安全余量",
    )


def compute_personal_thresholds(profile: dict, preset: dict) -> dict:
    k = preset["bad_blend"]

    safe_nose_max = float(profile["safe_nose_y_max"])
    raw_bad_nose = profile.get("bad_nose_y")
    bad_nose = float(raw_bad_nose) if raw_bad_nose is not None else (safe_nose_max + preset["min_nose_margin"])
    nose_span = max(0.0, bad_nose - safe_nose_max)
    nose_margin = max(preset["min_nose_margin"], nose_span * k)
    nose_y_limit = safe_nose_max + nose_margin

    safe_eye_max = float(profile["safe_eye_dist_max"])
    safe_eye_min = float(profile.get("safe_eye_dist_min", safe_eye_max * 0.85))
    raw_bad_eye = profile.get("bad_eye_dist")
    bad_eye = float(raw_bad_eye) if raw_bad_eye is not None else (safe_eye_max * preset["min_eye_ratio"])
    eye_span = max(0.0, bad_eye - safe_eye_max)
    eye_margin = max(safe_eye_max * (preset["min_eye_ratio"] - 1.0), eye_span * k)
    eye_dist_limit = safe_eye_max + eye_margin

    sh_min = profile.get("safe_shoulder_min")
    sh_max = profile.get("safe_shoulder_max")
    sh_extra = preset["shoulder_extra_deg"]

    neck_min = profile.get("safe_neck_ratio_min")
    bad_neck = profile.get("bad_neck_ratio")
    neck_limit = None
    if neck_min is not None and neck_min > 0.05:
        neck_span = max(0.0, (neck_min - float(bad_neck))) if bad_neck is not None else 0.0
        neck_margin = max(neck_min * preset["min_neck_drop"], neck_span * k)
        neck_limit = max(0.05, neck_min - neck_margin)

    return {
        "nose_y_limit": nose_y_limit,
        "eye_dist_limit": eye_dist_limit,
        "lean_back_eye_limit": safe_eye_min * LEAN_BACK_EYE_FACTOR,
        "pitch_min": float(profile["safe_pitch_min"]) - PITCH_DOWN_EXTRA_DEG,
        "pitch_max": float(profile["safe_pitch_max"]) + PITCH_UP_EXTRA_DEG,
        "yaw_min": float(profile["safe_yaw_min"]) - YAW_TURN_EXTRA_DEG,
        "yaw_max": float(profile["safe_yaw_max"]) + YAW_TURN_EXTRA_DEG,
        "shoulder_min": (float(sh_min) - sh_extra) if sh_min is not None else None,
        "shoulder_max": (float(sh_max) + sh_extra) if sh_max is not None else None,
        "neck_ratio_limit": neck_limit,
    }


def format_xiaoju_bubble_reason(reasons: list[str]) -> str:
    """将检测原因映射为小橘风格的拟人化提醒台词（与 preview.html 一致）。"""
    if not reasons:
        return "小橘提醒你：注意坐姿呀～"
    first = reasons[0]
    mapping = {
        "凑太近/探颈": "小橘提醒你：离屏幕太近啦！",
        "塌腰/下沉": "小橘提醒你：腰塌下去咯，挺起来～",
        "高低肩/歪坐": "小橘提醒你：肩膀歪啦，摆正一下！",
        "缩脖/乌龟颈": "小橘提醒你：别缩脖子呀，抬头！",
    }
    return mapping.get(first, f"小橘提醒你：{first}")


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
                return f"今日良好坐姿：统计中（提醒 {self._reminders} 次）"
            ratio = int(round((self._good_sec / total) * 100))
            return f"今日良好坐姿：{ratio}%（提醒 {self._reminders} 次）"

    def _save_unlocked(self) -> None:
        try:
            payload = {
                "date": self._day,
                "good_seconds": round(self._good_sec, 1),
                "bad_seconds": round(self._bad_sec, 1),
                "reminders": self._reminders,
            }
            self._path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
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
                base_options=mp_python.BaseOptions(model_asset_path=str(FACE_MODEL_PATH)),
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
                    base_options=mp_python.BaseOptions(model_asset_path=str(POSE_MODEL_PATH)),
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
    def _estimate_head_pose(landmarks, width: int, height: int):
        image_points = np.array(
            [(landmarks[idx].x * width, landmarks[idx].y * height) for idx in POSE_PNP_IDS],
            dtype=np.float64,
        )
        focal_length = float(width)
        camera_matrix = np.array(
            [
                [focal_length, 0.0, width / 2.0],
                [0.0, focal_length, height / 2.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        dist_coeffs = np.zeros((4, 1), dtype=np.float64)
        rvec_init = np.zeros((3, 1), dtype=np.float64)
        tvec_init = np.array([[0.0], [0.0], [500.0]], dtype=np.float64)

        success, rvec, tvec = cv2.solvePnP(
            MODEL_POINTS_3D,
            image_points,
            camera_matrix,
            dist_coeffs,
            rvec_init,
            tvec_init,
            useExtrinsicGuess=True,
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        if not success or tvec[2, 0] <= 0:
            return None, None

        rot_mat, _ = cv2.Rodrigues(rvec)
        fx = float(-rot_mat[0, 2])
        fy = float(-rot_mat[1, 2])
        fz = float(-rot_mat[2, 2])

        pitch_deg = math.degrees(math.atan2(-fy, math.hypot(fx, fz)))
        yaw_deg = math.degrees(math.atan2(fx, -fz))
        return pitch_deg, yaw_deg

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
        if self._pose is None:
            return None
        res = self._pose.detect(mp_image)
        if not res.pose_landmarks:
            return None
        pose_lms = res.pose_landmarks[0]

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

        ear_l = pose_lms[POSE_LEFT_EAR]
        ear_r = pose_lms[POSE_RIGHT_EAR]
        ear_ys = []
        if self._lm_visible(ear_l):
            ear_ys.append(ear_l.y * height)
        if self._lm_visible(ear_r):
            ear_ys.append(ear_r.y * height)

        neck_ratio = None
        if ear_ys:
            ear_mid_y = sum(ear_ys) / len(ear_ys)
            neck_height = shoulder_mid_y - ear_mid_y
            if neck_height > 5.0:
                neck_ratio = float(neck_height / shoulder_width)

        return {
            "shoulder_angle": float(shoulder_angle_deg),
            "neck_ratio": neck_ratio,
            "sh_left_px": (int(left_pt[0]), int(left_pt[1])),
            "sh_right_px": (int(right_pt[0]), int(right_pt[1])),
        }

    def detect(self, bgr_frame):
        h, w = bgr_frame.shape[:2]
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        mp_image = None
        face_lms = None

        if self._face_mode == "face_mesh":
            rgb.flags.writeable = False
            res = self._face.process(rgb)
            if res.multi_face_landmarks:
                face_lms = res.multi_face_landmarks[0].landmark
        else:
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = self._face.detect(mp_image)
            if res.face_landmarks:
                face_lms = res.face_landmarks[0]

        if not face_lms:
            return None

        pitch_deg, yaw_deg = self._estimate_head_pose(face_lms, w, h)
        if pitch_deg is None:
            return None

        nose = face_lms[IDX_NOSE_TIP]
        eye_r = face_lms[IDX_RIGHT_EYE_OUTER]
        eye_l = face_lms[IDX_LEFT_EYE_OUTER]

        if mp_image is None and self._pose is not None:
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        pose_data = self._detect_pose_metrics(mp_image, w, h) if mp_image is not None else None

        return {
            "nose_x": float(nose.x),
            "nose_y": float(nose.y),
            "eye_dist": float(math.hypot((eye_l.x - eye_r.x) * w, (eye_l.y - eye_r.y) * h)),
            "pitch": float(pitch_deg),
            "yaw": float(yaw_deg),
            "nose_px": (int(nose.x * w), int(nose.y * h)),
            "eye_r_px": (int(eye_r.x * w), int(eye_r.y * h)),
            "eye_l_px": (int(eye_l.x * w), int(eye_l.y * h)),
            "pose": pose_data,
        }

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
            duration = max(120, min(RECOVERY_FADE_MS, int(RECOVERY_FADE_MS * (current_val / 2.0) + 120)))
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
                ((p_rect.left(), p_rect.top(), p_rect.width(), band), (0, p_rect.top()), (0, p_rect.top() + band)),
                ((p_rect.left(), p_rect.bottom() - band, p_rect.width(), band), (0, p_rect.bottom()), (0, p_rect.bottom() - band)),
                ((p_rect.left(), p_rect.top(), band, p_rect.height()), (p_rect.left(), 0), (p_rect.left() + band, 0)),
                ((p_rect.right() - band, p_rect.top(), band, p_rect.height()), (p_rect.right(), 0), (p_rect.right() - band, 0)),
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
                hint = f"轻轻坐直即可恢复 · {self._reason_text}" if self._reason_text else "轻轻坐直即可恢复"
                bottom_box = QRectF(p_rect.left(), p_rect.bottom() - 68, p_rect.width(), 36)
                painter.drawText(bottom_box, Qt.AlignmentFlag.AlignCenter, hint)


class CalibrationGuideOverlay(QWidget):
    """「四角安全区 + 坏坐姿亲身示范」全屏引导浮层（鼠标穿透，不抢焦点）。"""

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
        if sys.platform == "win32" and event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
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

        self._cal_phase = "idle"
        self._safe_samples = []
        self._bad_samples = []
        self._finalize_cal = False

    def set_manual_paused(self, paused: bool) -> None:
        with self._lock:
            self._manual_paused = paused
            if not paused:
                self._snooze_until = 0.0
        self._wake_event.set()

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

    def set_calibration_phase(self, phase: str) -> None:
        with self._lock:
            if phase == "safe":
                self._manual_paused = False
                self._snooze_until = 0.0
                self._safe_samples = []
                self._bad_samples = []
                self._finalize_cal = False
            self._cal_phase = phase
        self._wake_event.set()

    def finalize_calibration(self) -> None:
        with self._lock:
            self._cal_phase = "idle"
            self._finalize_cal = True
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

    def _emit_pet(self, mode: str, bubble_msg: str, dim_stage: int, hide_pet: bool, last_pet: list) -> None:
        payload = (mode, bubble_msg, dim_stage, hide_pet)
        if last_pet[0] != payload:
            last_pet[0] = payload
            self.pet_state_changed.emit(mode, bubble_msg, dim_stage, hide_pet)

    def run(self) -> None:
        detector = None
        cap = None

        try:
            detector = HybridPostureDetector()
        except Exception as exc:
            self.error_occurred.emit(str(exc))
            return

        detect_interval = 1.0 / DETECT_FPS
        last_detect_time = 0.0
        last_stats_emit = 0.0
        latest_data = None
        prev_raw_pos = None

        smoothed = {}
        bad_dwell_sec = 0.0
        away_sec = 0.0
        good_streak = 0
        cooldown_until = 0.0
        current_dim_stage = 0
        ui_state = "NORMAL"
        ui_detail = ""
        last_emitted_status = [None]
        last_pet_state = [None]

        safe_log("小橘 · 深度专注体态守护线程已启动。")

        try:
            while True:
                now = time.monotonic()
                with self._lock:
                    running = self._running
                    manual_paused = self._manual_paused
                    snooze_until = self._snooze_until
                    auto_fs = self._auto_pause_fullscreen
                    cal_phase = self._cal_phase
                    finalize_cal = self._finalize_cal
                    preview_enabled = self._preview_enabled
                    sensitivity_key = self._sensitivity
                    profile = dict(self._profile) if self._profile else None

                if not running:
                    break

                if finalize_cal:
                    with self._lock:
                        self._finalize_cal = False
                        safe_s = list(self._safe_samples)
                        bad_s = list(self._bad_samples)

                    if len(safe_s) >= 3:
                        new_profile, bad_valid, note = build_calibrated_profile(safe_s, bad_s)

                        with self._lock:
                            self._profile = new_profile
                        profile = new_profile
                        smoothed.clear()
                        bad_dwell_sec = 0.0
                        good_streak = 0
                        cooldown_until = 0.0
                        current_dim_stage = 0
                        self.profile_updated.emit(new_profile)
                        self._emit_pet(
                            "praise",
                            "校准好啦，小橘开始守护你～" if bad_valid else "安全区记好啦，小橘先按默认余量守护～",
                            0,
                            False,
                            last_pet_state,
                        )

                        mode_tip = "Face+Pose 双引擎" if new_profile["safe_shoulder_min"] is not None else "纯 Face 模式"
                        safe_log(f"校准完成（{mode_tip}，bad_valid={bad_valid}）：{note}")
                        self.calibration_finished.emit(bad_valid, f"{note}（{mode_tip}）")
                        self._emit_status("normal", f"小橘守护中（{mode_tip}）", last_emitted_status)
                    else:
                        self._emit_pet("good", "", 0, False, last_pet_state)
                        self.calibration_finished.emit(False, "校准失败：未采集到足够正脸画面，请调整光线后重试")
                    continue

                pause_reason = ""
                hide_pet_now = False
                if cal_phase == "idle":
                    if manual_paused:
                        pause_reason = "已暂停（小橘睡觉中，摄像头已关闭）"
                    elif snooze_until > now:
                        mins_left = max(1, math.ceil((snooze_until - now) / 60.0))
                        pause_reason = f"暂休中（剩 {mins_left} 分钟，摄像头已关闭）"
                    elif snooze_until > 0.0:
                        with self._lock:
                            self._snooze_until = 0.0
                        safe_log("暂休结束，小橘醒来继续守护。")
                    elif auto_fs and is_fullscreen_app_active():
                        pause_reason = "全屏应用自动休眠（摄像头已关闭）"
                        hide_pet_now = True

                if pause_reason:
                    if cap is not None:
                        self._release_camera(cap)
                        cap = None
                        gc.collect()
                        safe_log(pause_reason)
                    current_dim_stage = 0
                    bad_dwell_sec = 0.0
                    smoothed.clear()
                    self._emit_pet("sleep", "", 0, hide_pet_now, last_pet_state)
                    self._emit_status("paused", pause_reason, last_emitted_status)
                    self._wake_event.clear()
                    self._wake_event.wait(timeout=1.0)
                    continue

                if cap is None:
                    cap = self._open_camera(CAMERA_INDEX)
                    if not cap.isOpened():
                        self._release_camera(cap)
                        cap = None
                        self._emit_pet("sleep", "", 0, False, last_pet_state)
                        self._emit_status("error", "摄像头被占用或打开失败，小橘先打个盹...", last_emitted_status)
                        self._wake_event.clear()
                        self._wake_event.wait(timeout=2.0)
                        continue
                    safe_log("摄像头已连接。")
                    for _ in range(2):
                        cap.grab()

                frame = self._read_fresh_frame(cap, flush=(not preview_enabled and cal_phase == "idle"))
                if frame is None:
                    self._release_camera(cap)
                    cap = None
                    self._wake_event.clear()
                    self._wake_event.wait(timeout=0.5)
                    continue

                now = time.monotonic()
                active_interval = 0.20 if cal_phase in ("safe", "bad") else detect_interval

                if now - last_detect_time >= active_interval:
                    dt = now - last_detect_time if last_detect_time > 0 else active_interval
                    last_detect_time = now

                    if cal_phase != "idle":
                        current_dim_stage = 0
                        bad_dwell_sec = 0.0
                        ui_state = "CALIBRATING"
                        self._emit_pet("calibrating", "", 0, False, last_pet_state)
                        if cal_phase in ("safe", "bad"):
                            sample = detector.detect(frame)
                            if sample is not None and sample["eye_dist"] > 1.0:
                                latest_data = sample
                                with self._lock:
                                    if cal_phase == "safe":
                                        self._safe_samples.append(sample)
                                    else:
                                        self._bad_samples.append(sample)
                        self._emit_status("warning", "正在进行四角+双态校准...", last_emitted_status)
                    else:
                        latest_data = detector.detect(frame)
                        preset = SENSITIVITY_PRESETS[sensitivity_key]

                        if profile is None:
                            ui_state = "UNCALIBRATED"
                            self._emit_pet("good", "", 0, False, last_pet_state)
                            self._emit_status("warning", "等待首次校准（Ctrl+Alt+C）", last_emitted_status)
                        elif latest_data is None:
                            ui_state = "NO_FACE"
                            away_sec += dt
                            bad_dwell_sec = max(0.0, bad_dwell_sec - 3.0 * dt)
                            prev_raw_pos = None
                            smoothed.clear()
                            current_dim_stage = 0
                            # 离开座位超过 15 秒，小橘自动打盹（sleep + Zzz）
                            pet_away_mode = "sleep" if away_sec >= 15.0 else "good"
                            self._emit_pet(pet_away_mode, "", 0, False, last_pet_state)
                            self._emit_status("normal", "主人暂离，小橘休息中", last_emitted_status)
                        else:
                            away_sec = 0.0
                            cur_pos = (latest_data["nose_x"], latest_data["nose_y"], latest_data["eye_dist"])
                            is_moving = False
                            if prev_raw_pos is not None:
                                move_xy = math.hypot(cur_pos[0] - prev_raw_pos[0], cur_pos[1] - prev_raw_pos[1])
                                move_z = abs(cur_pos[2] - prev_raw_pos[2]) / max(20.0, profile["safe_eye_dist_max"])
                                is_moving = (move_xy + move_z * 0.6) > MOTION_GATE_THRESHOLD
                            prev_raw_pos = cur_pos

                            def _ema(key: str, raw_val: float) -> float:
                                prev = smoothed.get(key)
                                val = raw_val if prev is None else (EMA_ALPHA * raw_val + (1.0 - EMA_ALPHA) * prev)
                                smoothed[key] = val
                                return val

                            s_nose_y = _ema("nose_y", latest_data["nose_y"])
                            s_eye_dist = _ema("eye_dist", latest_data["eye_dist"])
                            s_pitch = _ema("pitch", latest_data["pitch"])
                            s_yaw = _ema("yaw", latest_data["yaw"])

                            th = compute_personal_thresholds(profile, preset)
                            not_looking = (
                                s_pitch < th["pitch_min"]
                                or s_pitch > th["pitch_max"]
                                or s_yaw < th["yaw_min"]
                                or s_yaw > th["yaw_max"]
                            )

                            if not_looking:
                                ui_state = "NOT_LOOKING"
                                bad_dwell_sec = max(0.0, bad_dwell_sec - 4.0 * dt)
                                current_dim_stage = 0
                                self._emit_pet("good", "", 0, False, last_pet_state)
                                self._emit_status("normal", "非看屏状态（暂停预警）", last_emitted_status)
                            elif now < cooldown_until:
                                ui_state = "COOLDOWN"
                                bad_dwell_sec = 0.0
                                self._stats.add_duration(True, dt)
                                mode_tag = "Face+Pose" if latest_data["pose"] is not None else "纯Face"
                                self._emit_status("normal", f"小橘守护中（{mode_tag}）", last_emitted_status)
                            else:
                                leaning_back = s_eye_dist < th["lean_back_eye_limit"]

                                reasons = []
                                if s_eye_dist > th["eye_dist_limit"]:
                                    reasons.append("凑太近/探颈")
                                if (not leaning_back) and (s_nose_y > th["nose_y_limit"]):
                                    reasons.append("塌腰/下沉")

                                pose_info = latest_data["pose"]
                                if pose_info is not None:
                                    s_sh = _ema("shoulder_angle", pose_info["shoulder_angle"])
                                    if th["shoulder_min"] is not None and th["shoulder_max"] is not None:
                                        if s_sh < th["shoulder_min"] or s_sh > th["shoulder_max"]:
                                            reasons.append("高低肩/歪坐")

                                    raw_neck = pose_info.get("neck_ratio")
                                    if raw_neck is not None and th["neck_ratio_limit"] is not None:
                                        s_neck = _ema("neck_ratio", raw_neck)
                                        if (not leaning_back) and (s_neck < th["neck_ratio_limit"]):
                                            reasons.append("缩脖/乌龟颈")

                                if reasons:
                                    good_streak = 0
                                    reason_summary = " / ".join(reasons)
                                    bubble_text = format_xiaoju_bubble_reason(reasons)

                                    if is_moving:
                                        ui_state = "MOVING"
                                        ui_detail = "换姿势中"
                                        bad_dwell_sec = max(0.0, bad_dwell_sec - 0.5 * dt)
                                    else:
                                        self._stats.add_duration(False, dt)
                                        bad_dwell_sec += dt
                                        s1 = preset["stage1_seconds"]
                                        s2 = preset["stage2_seconds"]

                                        if bad_dwell_sec >= s2:
                                            ui_state = "STAGE2"
                                            ui_detail = reason_summary
                                            if current_dim_stage != 2:
                                                if current_dim_stage == 0:
                                                    self._stats.record_reminder()
                                                current_dim_stage = 2
                                                safe_log(f"【小橘二阶提醒】{reason_summary}（静止 {bad_dwell_sec:.1f}s）")
                                            self._emit_pet("warn", bubble_text, 2, False, last_pet_state)
                                            self._emit_status("alert", f"小橘提醒：{reason_summary}", last_emitted_status)
                                        elif bad_dwell_sec >= s1:
                                            ui_state = "STAGE1"
                                            ui_detail = reason_summary
                                            if current_dim_stage != 1:
                                                if current_dim_stage == 0:
                                                    self._stats.record_reminder()
                                                current_dim_stage = 1
                                                safe_log(f"【小橘一阶警觉】{reason_summary}（静止 {bad_dwell_sec:.1f}s）")
                                            self._emit_pet("alert", reason_summary, 1, False, last_pet_state)
                                            self._emit_status("warning", f"小橘注意：{reason_summary}", last_emitted_status)
                                        else:
                                            ui_state = "BUFFERING"
                                            ui_detail = f"{bad_dwell_sec:.1f}s / {s1:.0f}s"
                                            self._emit_status("normal", "小橘守护中", last_emitted_status)
                                else:
                                    self._stats.add_duration(True, dt)
                                    good_streak += 1
                                    bad_dwell_sec = max(0.0, bad_dwell_sec - 4.0 * dt)
                                    if current_dim_stage > 0 and good_streak >= 2:
                                        current_dim_stage = 0
                                        bad_dwell_sec = 0.0
                                        cooldown_until = now + preset["cooldown_seconds"]
                                        self._emit_pet("praise", "坐直啦，好棒～", 0, False, last_pet_state)
                                        safe_log(f"坐姿恢复，小橘表扬（进入 {preset['cooldown_seconds']:.0f}s 冷静期）。")
                                    elif current_dim_stage == 0:
                                        self._emit_pet("good", "", 0, False, last_pet_state)
                                    ui_state = "LEAN_BACK" if leaning_back else "NORMAL"
                                    ui_detail = ""
                                    mode_tag = "Face+Pose" if latest_data["pose"] is not None else "纯Face"
                                    self._emit_status("normal", f"小橘守护中（{mode_tag}）", last_emitted_status)

                    if now - last_stats_emit >= 5.0:
                        last_stats_emit = now
                        self.stats_updated.emit(self._stats.summary_text())

                if preview_enabled:
                    if latest_data is not None:
                        cv2.circle(frame, latest_data["nose_px"], 5, (0, 255, 255), -1)
                        cv2.line(frame, latest_data["eye_r_px"], latest_data["eye_l_px"], (255, 200, 0), 2)
                        if latest_data["pose"] is not None:
                            sh_l = latest_data["pose"]["sh_left_px"]
                            sh_r = latest_data["pose"]["sh_right_px"]
                            cv2.line(frame, sh_l, sh_r, (0, 255, 128), 3)
                            cv2.circle(frame, sh_l, 5, (0, 255, 128), -1)
                            cv2.circle(frame, sh_r, 5, (0, 255, 128), -1)

                    status_map = {
                        "UNCALIBRATED": ("Press Ctrl+Alt+C to Calibrate", (0, 220, 255)),
                        "CALIBRATING": ("Calibrating...", (0, 220, 255)),
                        "NO_FACE": ("Away (XiaoJu Resting)", (180, 180, 180)),
                        "NOT_LOOKING": ("Not Looking (Paused)", (255, 200, 0)),
                        "COOLDOWN": ("Cooldown (Protected)", (120, 230, 180)),
                        "MOVING": ("Moving (Timer Paused)", (255, 200, 120)),
                        "LEAN_BACK": ("Leaning Back (Exempt)", (120, 240, 180)),
                        "BUFFERING": (f"Stillness: {ui_detail}", (0, 180, 255)),
                        "STAGE1": ("STAGE 1: XiaoJu Alert (!)", (0, 165, 255)),
                        "STAGE2": ("STAGE 2: XiaoJu Warn + Dim", (0, 80, 255)),
                        "NORMAL": ("Posture: Comfortable OK", (0, 220, 0)),
                    }
                    text, color = status_map.get(ui_state, ("Running", (0, 220, 0)))
                    cv2.putText(frame, text, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.70, color, 2, cv2.LINE_AA)

                    if latest_data is not None and profile is not None:
                        th = compute_personal_thresholds(profile, SENSITIVITY_PRESETS[sensitivity_key])
                        l1 = (
                            f"NoseY:{latest_data['nose_y']:.3f}/{th['nose_y_limit']:.3f}  "
                            f"Eye:{latest_data['eye_dist']:.0f}/{th['eye_dist_limit']:.0f}"
                        )
                        cv2.putText(frame, l1, (12, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (235, 235, 235), 1, cv2.LINE_AA)
                        p = latest_data["pose"]
                        if p is not None and th["shoulder_min"] is not None:
                            nk_str = f"{p['neck_ratio']:.2f}/{th['neck_ratio_limit']:.2f}" if (p["neck_ratio"] and th["neck_ratio_limit"]) else "N/A"
                            l2 = f"Sh:{p['shoulder_angle']:+.1f} [{th['shoulder_min']:+.0f},{th['shoulder_max']:+.0f}] Neck:{nk_str}"
                            cv2.putText(frame, l2, (12, 82), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (120, 255, 180), 1, cv2.LINE_AA)

                    h, w = frame.shape[:2]
                    preview_h = int(h * (PREVIEW_WIDTH / w))
                    preview_bgr = cv2.resize(frame, (PREVIEW_WIDTH, preview_h))
                    preview_rgb = cv2.cvtColor(preview_bgr, cv2.COLOR_BGR2RGB)
                    qimg = QImage(
                        preview_rgb.data,
                        PREVIEW_WIDTH,
                        preview_h,
                        PREVIEW_WIDTH * 3,
                        QImage.Format.Format_RGB888,
                    ).copy()
                    self.frame_ready.emit(qimg)
                    sleep_sec = 0.05
                else:
                    remaining = active_interval - (time.monotonic() - last_detect_time)
                    sleep_sec = max(0.05, remaining)

                self._wake_event.clear()
                self._wake_event.wait(timeout=sleep_sec)
        finally:
            self._stats.flush()
            self._release_camera(cap)
            cap = None
            if detector is not None:
                detector.close()
            gc.collect()
            safe_log("摄像头与检测引擎已彻底释放。")
