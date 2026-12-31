"""Camera-independent geometry, baseline estimation and independent alert timers."""

import math
from statistics import median
from collections import deque

# Deviation units are percentages of baseline size or shoulder span, or degrees.
# key: (display name, unit, default threshold, minimum, maximum)
RULES = {
    "near": ("离得太近", "%", 13, 5, 45),
    "far": ("离得太远", "%", 18, 6, 50),
    "tilt": ("肩膀一高一低", "°", 4, 2, 20),
    "shift": ("身体移到一侧", "%", 18, 5, 55),
    "lean": ("头偏向一边", "%", 8, 4, 40),
    "roll": ("歪头", "°", 12, 4, 40),
    "drop": ("坐得太低", "%", 12, 4, 40),
    "gap": ("头和肩的间隔", "%", 20, 6, 50),
}
SIDE = {"tilt", "lean"}
PRESETS = {
    "low": dict(label="低 · 15 / 30 秒", factor=1.3, first=15, second=30),
    "medium": dict(label="中 · 10 / 20 秒", factor=1.0, first=10, second=20),
    "high": dict(label="高 · 6 / 12 秒", factor=0.77, first=6, second=12),
}
FIELDS = ("size", "roll", "turn", "width", "tilt", "cx", "cy", "offset", "gap")


def valid(p):
    return (
        isinstance(p, dict)
        and p.get("version") == 3
        and all(
            isinstance(p.get(part), dict)
            and all(
                isinstance(p[part].get(k), (float, int)) and math.isfinite(p[part][k]) for k in keys
            )
            for part, keys in [("base", FIELDS), ("noise", RULES)]
        )
        and min(p["base"][k] for k in ("size", "width", "gap")) > 0
    )


def measure(data):
    """Input uses frame width as unit on both axes so aspect ratio does not skew angles."""
    if not data:
        return {}
    m = {"present": 1} if data.get("present") else {}
    if data.get("face"):
        f = data["face"]
        m.update(size=f["size"], roll=f["roll"], turn=f["turn"])
    if data.get("pose"):
        p = data["pose"]
        m.update(width=p["width"], tilt=p["tilt"], cx=p["cx"], cy=p["cy"])
        if "size" in m:
            m["offset"] = (f["x"] - p["cx"]) / p["width"]
            m["gap"] = (p["cy"] - f["y"]) / p["width"]
    return m if all(math.isfinite(v) for v in m.values()) else {}


def deviations(m, b):
    d = {}
    if "size" in m:
        d["roll"] = m["roll"] - b["roll"]
        # Turning suppresses only face-size estimates, never shoulder tests.
        if abs(m["turn"] - b["turn"]) < 0.24:
            ratio = 100 * (m["size"] / b["size"] - 1)
            d.update(near=ratio, far=-ratio)
    if "width" in m:
        d.update(
            tilt=m["tilt"] - b["tilt"],
            shift=100 * (m["cx"] - b["cx"]) / b["width"],
            drop=100 * (m["cy"] - b["cy"]) / b["width"],
        )
    if "gap" in m:
        d["lean"] = 100 * (m["offset"] - b["offset"])
        d["gap"] = 100 * (1 - m["gap"] / b["gap"])
    return d


def baseline(samples):
    b = {k: median(m[k] for m in samples) for k in FIELDS}
    if b["gap"] < 0.12 or b["size"] < 0.045 or b["width"] < 0.18:
        raise ValueError("请让面部和双肩完整入镜，调整镜头高度")
    rows = [deviations(m, b) for m in samples]
    noise = {}
    for k, (_, _, default, *_) in RULES.items():
        # Changing warning sensitivity must not make calibration stricter.
        default = {"tilt": 6, "lean": 12}.get(k, default)
        vals = [r[k] for r in rows if k in r]
        if len(vals) < 0.85 * len(rows):
            raise ValueError("请看向常用屏幕，保持头部朝向稳定")
        mid = median(vals)
        mad = median(abs(x - mid) for x in vals) * 1.4826
        if mad > default * 0.48 or sum(abs(x - mid) > default * 0.8 for x in vals) > 0.18 * len(
            vals
        ):
            raise ValueError("刚才动得有点多，坐稳后再来一次吧～")
        noise[k] = round(mad, 3)
    return dict(version=3, base=b, noise=noise, samples=len(samples))


class Calibration:
    def __init__(self, now):
        self.start = now
        self.rows = []
        self.last = None
        self.duration = 0.0

    def feed(self, m, now):
        if now - self.start > 35:
            raise ValueError("没看清你的坐姿，请检查光线和取景后重试")
        if now - self.start < 3:
            return None, f"自然坐好，看常用屏幕 · {math.ceil(3 - now + self.start)} 秒后开始"
        if "gap" not in m:
            self.last = None
            return None, "请让脸和双肩同时入镜，计时已暂停"
        if self.last is not None and now - self.last <= 1:
            self.duration += min(0.5, now - self.last)
        self.last = now
        self.rows.append(m)
        if self.duration >= 6 and len(self.rows) >= 15:
            return baseline(self.rows), "记住啦，就按这个姿势来～"
        return None, f"保持这个姿势，再等 {max(1, math.ceil(6 - self.duration))} 秒～"


def thresholds(profile, level, custom):
    # Manual overrides are absolute to keep the UI value and the test boundary identical.
    return {
        k: custom.get(k, round(max(v[2] * PRESETS[level]["factor"], 3 * profile["noise"][k]), 1))
        for k, v in RULES.items()
    }


# The detailed measurements stay in the log. Pick one action for the person.
def friendly_tip(active):
    flags = set(active)
    if "tilt" in flags and "lean" in flags:
        return "身子有点歪，慢慢坐回正中间～"
    if "roll" in flags and "tilt" in flags:
        return "头和肩都歪啦，慢慢坐正～"
    if "roll" in flags:
        return "头有点歪，轻轻摆正一下～"
    if "tilt" in flags:
        return "一边肩膀抬高啦，放松双肩试试～"
    if "lean" in flags:
        return "头偏到一边啦，往两肩中间挪一挪～"
    if "shift" in flags:
        return "身子偏到一边啦，往中间挪一挪～"
    if "near" in flags:
        return "离屏幕有点近，往后坐一点吧～"
    if "far" in flags:
        return "离屏幕有点远，往前坐一点吧～"
    if "drop" in flags:
        return "身子往下滑啦，往椅子里坐稳些～"
    if "gap" in flags:
        return "放松双肩，轻轻抬起头试试～"
    return ""


class Monitor:
    def __init__(self, profile):
        self.p = profile
        self.last = None
        self.hist = {k: deque(maxlen=3) for k in RULES}
        self.times = {}
        self.stage = 0
        self.cool = 0
        self.recovered = 0
        self.away = 0
        self.side_on = False
        self.partial_since = None
        self.last_side = {}
        self.last_visible_stage = 0
        self.chimed = False

    def step(self, m, now, level, custom):
        dt = 0 if self.last is None else now - self.last
        if dt > 1.2 or dt < 0:
            self.__init__(self.p)
            dt = 0
        self.last = now
        limits = thresholds(self.p, level, custom)
        raw = deviations(m, self.p["base"])
        values = {}
        rules = PRESETS[level]
        complete = "gap" in m and "near" in raw
        for k, h in self.hist.items():
            if k not in raw:
                h.clear()
                self.times.pop(k, None)
                continue
            h.append(raw[k])
            v = median(h)
            values[k] = round(v, 2)
            score = abs(v) if k in ("tilt", "roll", "shift", "lean") else v
            if score >= limits[k] * (0.87 if k in self.times else 1):
                # Median and instantaneous direction must agree on the first crossed sample.
                if k in SIDE and k not in self.times and v * raw[k] <= 0:
                    continue
                self.times[k] = self.times[k] + dt if k in self.times else 0.0
            else:
                self.times.pop(k, None)
        active = sorted(self.times, key=self.times.get, reverse=True)
        duration = max(self.times.values(), default=0)
        # Two consecutive raw samples, same direction. Never warn on one outlier.
        sides = {k: raw[k] for k in SIDE if k in raw and abs(raw[k]) >= limits[k]}
        confirmed = any(k in active and v * self.last_side.get(k, 0) > 0 for k, v in sides.items())
        self.last_side = sides
        self.side_on = confirmed or (self.side_on and bool(SIDE.intersection(active)))
        before = self.last_visible_stage
        praise = False
        # A brief fragment of a shoulder should not restart the 15 s away timer.
        if m.get("present") and not raw:
            self.away = 0
            self.partial_since = None
        elif not raw:
            self.away += dt
            self.partial_since = None
        elif "size" in m:
            self.away = 0
            self.partial_since = None
        elif self.away > 0:
            if self.partial_since is None:
                self.partial_since = now
            if now - self.partial_since >= 1.0:
                self.away = 0
            else:
                self.times.clear()
                self.last_side.clear()
                self.side_on = False
                active = []
                duration = 0
        if now < self.cool:
            self.times.clear()
            duration = 0
            self.stage = 0
        elif active:
            self.recovered = 0
            self.stage = 2 if duration >= rules["second"] else int(duration >= rules["first"])
        elif not complete:
            self.stage = 0
            self.recovered = 0
        else:
            self.recovered += dt
            if self.stage and self.recovered >= 0.5:
                self.stage = 0
                praise = True
                self.cool = now + 15
        quality = (
            "只看到一部分，先不判断坐姿"
            if m.get("present") and not raw
            else (
                "看不清啦，让脸和双肩回到画面里" if self.away < 15 else "暂时没看到你，小橘先歇会儿"
            )
            if not raw
            else "看不清脸，先帮你看着肩膀～"
            if "size" not in m
            else "肩膀没拍全，让我看看两边肩膀吧～"
            if "width" not in m
            else "转头中，先不看远近"
            if "near" not in raw
            else ""
        )
        # Early side alerts do not start a cooldown, dim the screen or advance other timers.
        visible_stage = max(self.stage, int(self.side_on))
        self.last_visible_stage = visible_stage
        tip = friendly_tip(active)
        if praise:
            status = "这样就好啦，继续保持～"
        elif not raw:
            status = quality
        elif tip:
            status = tip
        elif self.stage:
            status = "对啦，稳住一下～"
        elif quality:
            status = quality
        elif now < self.cool:
            status = "坐好啦，小橘陪你歇一会儿～"
        else:
            status = "坐得不错，继续保持"
        mode = (
            "sleep"
            if self.away >= 15
            else "praise"
            if praise
            else "warn"
            if self.stage == 2
            else "alert"
            if visible_stage
            else "good"
        )
        # Only a sustained recovery starts a new episode. A changed tip is not a new alarm.
        if praise or self.recovered >= 1.0 or self.away >= 15:
            self.chimed = False
        chime = self.stage == 2 and not self.chimed
        if chime:
            self.chimed = True
        return dict(
            chime=chime,
            values=values,
            limits=limits,
            active=active,
            stage=visible_stage,
            dim_stage=self.stage,
            side_alert=self.side_on,
            seconds=round(duration, 2),
            status=status,
            quality=quality,
            mode=mode,
            message=status if praise or visible_stage else "",
            tip=tip,
            good=False if active else True if complete else None,
            dt=dt,
            reminder=bool(visible_stage and not before),
        )
