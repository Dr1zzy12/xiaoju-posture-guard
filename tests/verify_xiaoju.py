"""Run from the app directory with .venv/Scripts/python.exe tests/verify_xiaoju.py."""

import sys, os, unittest, json
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import numpy as np
import posture_core as c
import posture_engine as p
import xiaoju_app as a
import review_panel as ui
from PyQt6.QtGui import QFontDatabase

app = a.QApplication([])
QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")


def m(**kwargs):
    return dict(
        dict(size=0.2, roll=0, turn=0, width=0.5, tilt=0, cx=0.5, cy=0.6, offset=0, gap=0.42),
        **kwargs,
    )


profile = c.baseline([m()] * 30)
face = dict(size=0.2, x=0.5, y=0.39, roll=0, turn=0, line=((120, 90), (220, 90)))
pose = dict(cx=0.5, cy=0.6, width=0.5, tilt=0, line=((50, 180), (270, 180)))


class Regression(unittest.TestCase):
    def check(self, key, **kw):
        r = c.Monitor(profile)
        results = [r.step(m(**kw), i / 5, "medium", {}) for i in range(106)]
        self.assertEqual(results[-1]["active"], [key])
        self.assertEqual([results[i]["dim_stage"] for i in (49, 50, 99, 100)], [0, 1, 1, 2])
        self.assertEqual(sum(x["reminder"] for x in results), 1)

    def test_near(self):
        self.check("near", size=0.24)

    def test_far(self):
        self.check("far", size=0.15)

    def test_tilt(self):
        self.check("tilt", tilt=-8)

    def test_shift(self):
        self.check("shift", cx=0.62)

    def test_lean(self):
        self.check("lean", offset=-0.2)

    def test_gap(self):
        self.check("gap", gap=0.25)

    def test_drop(self):
        self.check("drop", cy=0.68)

    def test_roll(self):
        self.check("roll", roll=18)

    def test_turn_preserves_shoulder(self):
        self.check("tilt", tilt=10, turn=0.35, size=0.12)

    def test_noise(self):
        r = c.Monitor(profile)
        for i in range(200):
            self.assertTrue(
                r.step(m(tilt=(-1) ** i, size=0.2 + (i % 3) * 0.002), i / 5, "medium", {})["good"]
            )

    def test_independent(self):
        r = c.Monitor(profile)
        for i in range(90):
            self.assertEqual(
                r.step(m(size=0.25) if i < 45 else m(tilt=10), i / 5, "medium", {})["dim_stage"], 0
            )

    def test_missing(self):
        r = c.Monitor(profile)
        self.assertIsNone(r.step({}, 0, "medium", {})["good"])
        self.assertIsNone(r.step(c.measure(dict(face=face)), 1, "medium", {})["good"])
        self.assertIn(
            "tilt", r.step(c.measure(dict(pose=dict(pose, tilt=-15))), 2, "medium", {})["active"]
        )

    def test_cal(self):
        cal = c.Calibration(0)
        for i in range(60):
            b, msg = cal.feed({} if 21 <= i < 26 else m(), i / 5)
            if b:
                break
        self.assertTrue(c.valid(b))
        self.assertGreaterEqual(i, 50)
        self.assertEqual(b["samples"], len(cal.rows))
        self.assertRaises(ValueError, c.baseline, [m(tilt=10 * (-1) ** j) for j in range(30)])
        self.assertRaises(ValueError, c.Calibration(0).feed, {}, 36)

    def test_cooldown(self):
        r = c.Monitor(profile)
        a1 = [r.step(m() if 110 <= j < 120 else m(tilt=9), j / 5, "medium", {}) for j in range(260)]
        self.assertEqual(a1[104]["dim_stage"], 2)
        self.assertFalse(a1[130]["good"])
        self.assertFalse(any(x["dim_stage"] for x in a1[115:230]))
        self.assertEqual(a1[-1]["dim_stage"], 1)

    def test_sensitivity(self):
        for lvl, on in [("low", False), ("medium", False), ("high", True)]:
            self.assertEqual(bool(c.Monitor(profile).step(m(tilt=3.5), 0, lvl, {})["active"]), on)
        self.assertTrue(c.Monitor(profile).step(m(tilt=5), 0, "low", {"tilt": 4})["active"])

    def test_both_sides(self):
        for sign in (-1, 1):
            for kw in (dict(tilt=sign * 4.2), dict(offset=sign * 0.09)):
                for hz in (5, 8):
                    r = c.Monitor(profile)
                    seq = [
                        r.step(x, i / hz, "medium", {})
                        for i, x in enumerate([m()] * 4 + [m(**kw)] * 4 + [m()] * 3)
                    ]
                    self.assertFalse(seq[4]["stage"])
                    self.assertEqual(seq[5]["mode"], "alert")
                    self.assertTrue(seq[5]["side_alert"])
                    self.assertFalse(any(x["dim_stage"] for x in seq))
                    self.assertFalse(seq[-1]["stage"])
                    self.assertEqual(sum(x["reminder"] for x in seq), 1)

    def test_spike_and_translation(self):
        for action in (m(tilt=16), m(offset=0.3), m(cx=0.7), m(roll=20)):
            r = c.Monitor(profile)
            seq = [
                r.step(x, i / 5, "medium", {})
                for i, x in enumerate([m()] * 3 + [action] + [m()] * 3)
            ]
            self.assertFalse(any(x["stage"] for x in seq))
        r = c.Monitor(profile)
        for i in range(45):
            self.assertFalse(r.step(m(cx=0.65), i / 5, "medium", {})["stage"])

    def test_quick_return(self):
        r = c.Monitor(profile)
        for i in range(20):
            a1 = r.step(m(tilt=5 if i < 5 else -6 if i > 12 else 0), i / 5, "medium", {})
            if i in (2, 14):
                self.assertTrue(a1["side_alert"])
            if i == 10:
                self.assertFalse(a1["stage"])
        self.assertEqual(r.cool, 0)

    def test_cooldown_side_only(self):
        r = c.Monitor(profile)
        r.cool = 15
        for i in range(45):
            a1 = r.step(m(tilt=-6, size=0.24), i / 5, "medium", {})
        self.assertEqual(a1["mode"], "alert")
        self.assertEqual(a1["dim_stage"], 0)
        self.assertFalse(a1["good"])
        self.assertFalse(r.step({}, 9, "medium", {})["stage"])

    def test_manual_side_threshold(self):
        r = c.Monitor(profile)
        for i in range(10):
            self.assertFalse(r.step(m(tilt=6), i / 5, "high", {"tilt": 9})["stage"])

    def test_ui_controls(self):
        ctrl = Mock()
        ctrl._worker = p.PostureWorker(
            dict(profile=profile, sensitivity="medium", auto_pause_fullscreen=True), Mock()
        )
        ctrl._paused = False
        ctrl._no_camera = False
        ctrl._cfg = {}
        cls = a.XiaoJuAppController
        cls.snooze_30_min(ctrl)
        self.assertTrue(ctrl._worker.is_snoozing())
        cls.toggle_pause(ctrl)
        self.assertFalse(ctrl._worker.is_snoozing() or ctrl._worker._manual_paused)
        ctrl._last_state = ("warn", "靠近", 2, False)
        ctrl._last_hide_for_fullscreen = False
        with patch.object(a, "save_config"):
            cls.set_screen_dim_enabled(ctrl, False)
            cls.set_screen_dim_enabled(ctrl, True)
        ctrl._overlay.set_stage.assert_called_with(2, "靠近")
        cls.toggle_pet_visible(ctrl, True)
        ctrl._pet.apply_posture_state.assert_called_with("warn", "靠近", hide_for_fullscreen=False)

    def test_away_with_flicker(self):
        r = c.Monitor(profile)
        partial = c.measure(dict(pose=dict(pose, tilt=18)))
        for j in range(90):
            x = r.step(partial if j % 20 in (6, 7, 8) else {}, j / 5, "medium", {})
            self.assertFalse(x["stage"])
            self.assertIsNone(x["good"])
        self.assertAlmostEqual(r.away, 14.8)
        self.assertNotEqual(x["mode"], "sleep")
        x = r.step({}, 18.2, "medium", {})
        self.assertEqual(x["mode"], "sleep")
        for j in range(92, 101):
            x = r.step(partial, j / 5, "medium", {})
        self.assertEqual(x["mode"], "alert")
        self.assertEqual(r.away, 0)

    def test_reacquire_coordinates(self):
        from types import SimpleNamespace as P

        d = p.HybridPostureDetector.__new__(p.HybridPostureDetector)
        d._last_center = (0.5, 0.5, p.time.monotonic())
        d._retry_at = 0
        d._pose = None

        def face_in(image, mp_image=None):
            h, w = image.shape[:2]
            lm = [P(x=0.5, y=0.5) for _ in range(468)]
            lm[33].x -= 30 / w
            lm[263].x += 30 / w
            lm[10].y -= 50 / h
            lm[152].y += 50 / h
            return lm

        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        d._find_face = face_in
        full = d.detect(frame)
        d._find_face = lambda crop, image=None: None if image is not None else face_in(crop)
        second = d.detect(frame)
        self.assertTrue(second["reacquired"])
        self.assertAlmostEqual(full["face"]["size"], second["face"]["size"])
        self.assertLess(abs(full["face"]["y"] - second["face"]["y"]), 0.002)
        self.assertTrue(d.detect(frame)["reacquired"])
        d._find_face = lambda *args: None
        self.assertIsNone(d.detect(frame))

    def test_partial_presence(self):
        from types import SimpleNamespace as P

        d = p.HybridPostureDetector.__new__(p.HybridPostureDetector)
        d._last_center = None
        d._retry_at = 0
        d._find_face = lambda *args: None
        d._pose = Mock()
        lm = [
            P(x=0.5, y=0.6, presence=1.0, visibility=float(i in (0, 2, 5, 11))) for i in range(33)
        ]
        d._pose.detect.return_value.pose_landmarks = [lm]
        data = d.detect(np.zeros((480, 640, 3), dtype=np.uint8))
        self.assertTrue(data["present"])
        self.assertIsNone(data["pose"])
        r = c.Monitor(profile)
        for j in range(100):
            info = r.step(c.measure(data), j / 5, "medium", {})
            self.assertIsNone(info["good"])
            self.assertFalse(info["stage"])
        self.assertIn("只看到一部分", info["status"])
        self.assertEqual(r.away, 0)
        for item in lm:
            item.visibility = 0
        self.assertIsNone(d.detect(np.zeros((480, 640, 3), dtype=np.uint8)))
        self.assertIn("看不清", r.step({}, 20, "medium", {})["status"])

    def test_friendly_tips(self):
        for flags, expected in [
            (["gap", "roll"], "头有点歪"),
            (["gap", "tilt", "lean"], "身子有点歪"),
            (["tilt", "gap"], "抬高"),
            (["gap", "near"], "往后坐"),
            (["gap"], "放松双肩"),
        ]:
            self.assertIn(expected, c.friendly_tip(flags))
            self.assertEqual(c.friendly_tip(flags), c.friendly_tip(reversed(flags)))
        for key in c.RULES:
            self.assertTrue(c.friendly_tip([key]))
        self.assertEqual(c.friendly_tip([]), "")

    def test_user_text_matches(self):
        r = c.Monitor(profile)
        for i in range(108):
            info = r.step(m(gap=0.22, roll=19), i / 5, "medium", {})
            self.assertEqual(set(info["active"]), {"gap", "roll"})
            self.assertIn("头有点歪", info["status"])
            if info["stage"]:
                self.assertEqual(info["message"], info["status"])
        self.assertEqual(info["stage"], 2)

    def test_chime_once_per_episode(self):
        r = c.Monitor(profile)
        flags = []
        for j in range(340):
            row = m(size=0.24, roll=18 if 107 <= j <= 115 else 0) if j < 130 or j >= 150 else m()
            result = r.step(row, j / 5, "medium", {})
            if result["chime"]:
                flags.append(j)
        self.assertEqual(len(flags), 2)
        self.assertEqual(flags[0], 100)
        self.assertGreater(flags[1], 250)

    def test_sound_level_and_mute(self):
        from reminder import Reminder

        sound = Reminder.__new__(Reminder)
        sound.config = {"volume": 35, "chime": False}

        class Fake(Mock):
            class Status:
                Error = "error"

        sound.effect = Fake()
        sound.effect.isPlaying.return_value = False
        self.assertFalse(sound.play())
        sound.effect.play.assert_not_called()
        self.assertTrue(sound.play(preview=True))
        sound.effect.setVolume.assert_called_with(0.35)
        sound.effect.play.assert_called_once()

    def test_models(self):
        detector = p.HybridPostureDetector()
        try:
            self.assertTrue(detector.has_pose_engine)
            self.assertIsNone(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)))
        finally:
            detector.close()

    def test_pipeline(self):
        w = p.PostureWorker(
            dict(profile=None, sensitivity="medium", auto_pause_fullscreen=True), Mock()
        )
        w._stats.summary_text.return_value = "ok"
        failures = []
        profiles = []
        frames = []
        opens = []
        rows = []
        w.error_occurred.connect(failures.append)
        w.profile_updated.connect(profiles.append)
        w.frame_ready.connect(lambda q: frames.append(q.width()))
        w.metrics_ready.connect(rows.append)
        w._open_camera = lambda _: opens.append(t) or Mock()
        w._read_fresh_frame = lambda *a, **k: np.zeros((240, 320, 3), dtype=np.uint8)
        w.set_preview_enabled(True)
        t = 100.0
        w._snooze_until = 101

        def advance(timeout):
            nonlocal t
            t += 0.2
            if t > 103 and not w._calibrating and not profiles:
                w.calibrate()
            if t > 115:
                w.stop()

        w._wake_event.wait = advance
        with (
            patch.object(p, "HybridPostureDetector") as model,
            patch.object(p, "time") as clock,
            patch.object(p, "is_fullscreen_app_active", side_effect=lambda: t < 102),
        ):
            model.return_value.detect.return_value = dict(face=face, pose=pose)
            clock.monotonic.side_effect = lambda: t
            w.run()
        self.assertFalse(failures, failures)
        self.assertEqual(len(opens), 1)
        self.assertGreaterEqual(opens[0], 102)
        self.assertTrue(c.valid(profiles[0]))
        self.assertEqual(frames[-1], 320)
        self.assertTrue(rows[-1]["good"])

    def test_panel(self):
        v = ui.DebugPreviewWindow()
        v.record.setChecked(False)
        v.show()
        app.processEvents()
        r = c.Monitor(profile)
        info = r.step(m(tilt=9, size=0.24), 0, "medium", {})
        v.display(info)
        self.assertTrue(v.rows["tilt"][3].property("over"))
        self.assertEqual(v.rows["near"][1].text(), "20.0%")
        if os.environ.get("XIAOJU_TEST_SCREEN"):
            v.grab().save(os.environ["XIAOJU_TEST_SCREEN"])
        with patch.object(ui, "LOG") as path:
            path.exists.return_value = False
            v.record.setChecked(True)
            v.mark("漏报")
            entry = json.loads(
                path.open.return_value.__enter__.return_value.write.call_args.args[0]
            )
            self.assertEqual(entry["tag"], "漏报")
            self.assertNotIn("frame", entry)
        v.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
