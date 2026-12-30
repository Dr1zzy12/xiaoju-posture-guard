"""
XiaoJu v2 自动化功能与视觉质检脚本（不打开摄像头，安全离线验证）。
"""

from pathlib import Path
import sys
import tempfile

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import posture_engine as pe  # noqa: E402
import xiaoju_app as xa  # noqa: E402
import xiaoju_pet as xp  # noqa: E402


def run_logic_tests() -> None:
    print("[1/4] 检查素材图集与全部 66 帧...")
    atlas = xp.XiaoJuAtlas(PROJECT_DIR / "assets")
    assert len(atlas.animations) == 10, f"期望 10 套动作，实际 {len(atlas.animations)}"
    total_frames = sum(len(v) for v in atlas.frames.values())
    assert total_frames == 66, f"期望 66 帧，实际 {total_frames}"
    for anim_name, frames in atlas.frames.items():
        for pm in frames:
            assert pm.width() == 32 and pm.height() == 32, f"{anim_name} 帧尺寸非 32x32"
    for fx_name in ("exclaim", "heart", "zzz", "bubble"):
        assert fx_name in atlas.fx_pixmaps and len(atlas.fx_pixmaps[fx_name]) >= 1
    print(f"  OK: 10 套动画 / {total_frames} 帧 + 4 组像素特效完整加载。")

    print("[2/4] 检查双离线 AI 模型（Face + Google Pose Lite）加载与推理...")
    det = pe.HybridPostureDetector()
    assert det.has_pose_engine, "Pose Lite 引擎未成功加载"
    blank = np.zeros((480, 640, 3), dtype=np.uint8)
    assert det.detect(blank) is None
    det.close()
    print("  OK: Face Landmarker + Pose Lite 离线加载、推理与释放零报错。")

    print("[3/4] 检查配置继承、默认 2x 紧凑尺寸与个人阈值算法...")
    cfg = pe.load_config()
    assert cfg["pet_scale"] == 2, f"默认尺寸应为 2x (64px)，实际 {cfg['pet_scale']}"
    assert cfg["enable_screen_dim"] is True
    profile_for_test = profile_for_test or {
        "safe_nose_y_max": 0.56, "safe_nose_y_min": 0.50,
        "safe_eye_dist_max": 90.0, "safe_eye_dist_min": 82.0,
        "safe_pitch_min": -8.0, "safe_pitch_max": 6.0,
        "safe_yaw_min": -14.0, "safe_yaw_max": 14.0,
        "safe_shoulder_min": -3.0, "safe_shoulder_max": 3.0,
        "safe_neck_ratio_min": 0.50, "bad_nose_y": 0.68, "bad_eye_dist": 112.0, "bad_neck_ratio": 0.36,
    }

    for level in ("low", "medium", "high"):
        th = pe.compute_personal_thresholds(profile_for_test, pe.SENSITIVITY_PRESETS[level])
        assert th["nose_y_limit"] > profile_for_test["safe_nose_y_max"]
        assert th["eye_dist_limit"] > profile_for_test["safe_eye_dist_max"]
        assert th["lean_back_eye_limit"] < profile_for_test["safe_eye_dist_max"]

    for reason, keyword in (
        ("凑太近/探颈", "太近"),
        ("塌腰/下沉", "腰塌"),
        ("高低肩/歪坐", "肩膀"),
        ("缩脖/乌龟颈", "缩脖子"),
    ):
        msg = pe.format_xiaoju_bubble_reason([reason])
        assert keyword in msg, f"气泡台词不匹配: {msg}"

    with tempfile.TemporaryDirectory() as tmp:
        stats = pe.DailyStatsStore(Path(tmp) / "stats.json")
        for _ in range(9):
            stats.add_duration(True, 5.0)
        stats.add_duration(False, 5.0)
        # 超过 5s 的休眠尖峰应被安全忽略
        stats.add_duration(False, 120.0)
        stats.record_reminder()
        stats.flush()
        summary = stats.summary_text()
        assert "90%" in summary and "提醒 1 次" in summary, f"统计汇总异常: {summary}"

    # P0-1 测试：校准合理性校验（反向/幅度过小坏示范应自动清洗并报警；正常坏示范应保留）
    safe_demo = [
        {"nose_y": 0.50, "eye_dist": 85.0, "pitch": -2.0, "yaw": -8.0, "pose": {"shoulder_angle": -1.0, "neck_ratio": 0.52}},
        {"nose_y": 0.53, "eye_dist": 88.0, "pitch": -5.0, "yaw": 8.0, "pose": {"shoulder_angle": 1.0, "neck_ratio": 0.50}},
        {"nose_y": 0.52, "eye_dist": 86.0, "pitch": 1.0, "yaw": 0.0, "pose": {"shoulder_angle": 0.0, "neck_ratio": 0.51}},
    ]
    bad_inverted = [
        {"nose_y": 0.45, "eye_dist": 76.0, "pitch": 2.0, "yaw": 0.0, "pose": {"shoulder_angle": 0.0, "neck_ratio": 0.56}},
    ]
    prof_bad, valid_bad, note_bad = pe.build_calibrated_profile(safe_demo, bad_inverted)
    assert valid_bad is False and prof_bad["bad_nose_y"] is None and prof_bad["bad_eye_dist"] is None and prof_bad["bad_neck_ratio"] is None
    assert "四角安全区" in note_bad

    bad_real = [
        {"nose_y": 0.65, "eye_dist": 108.0, "pitch": -4.0, "yaw": 0.0, "pose": {"shoulder_angle": -2.0, "neck_ratio": 0.36}},
    ]
    prof_good, valid_good, note_good = pe.build_calibrated_profile(safe_demo, bad_real)
    assert valid_good is True and prof_good["bad_nose_y"] == 0.65 and prof_good["bad_eye_dist"] == 108.0
    assert "塌腰" in note_good and "凑近" in note_good and "缩脖" in note_good

    # P0-2 测试：Windows 单实例互斥锁
    g1 = pe.SingleInstanceGuard("Local\\XiaoJu_P0_UnitTest_Mutex")
    g2 = pe.SingleInstanceGuard("Local\\XiaoJu_P0_UnitTest_Mutex")
    assert g1.acquire() is True, "首次获取互斥锁应成功"
    assert g2.acquire() is False, "重复获取同一互斥锁应被拦截"
    g1.release()
    assert g2.acquire() is True, "释放后再次获取应成功"
    g2.release()
    print("  OK: 配置清洗、P0-1 校准校验、P0-2 单实例锁、三档阈值与本地统计全部通过。")


def run_ui_and_visual_qa(app: QApplication, out_png: Path) -> None:
    print("[4/4] 测试 PyQt6 主控制器状态机并渲染视觉质检图...")
    ctrl = xa.XiaoJuAppController(app, no_camera=True)
    app.processEvents()

    try:
        assert ctrl.pet.current_scale == 2
        assert ctrl.pet.width() == xp.SPRITE_SIZE * 2 and ctrl.pet.height() == xp.SPRITE_SIZE * 2

        # P0-3 测试：像素级精准热区（窗口紧贴 32x32 本体，左上角透明空白穿透，小橘肚子中心可点击）
        ctrl.pet._set_anim("idle", reset=True)
        assert ctrl.pet.is_point_on_cat_body(0, 0) is False, "左上角透明像素应穿透"
        assert ctrl.pet.is_point_on_cat_body(ctrl.pet.width() - 1, 0) is False, "右上角透明像素应穿透"
        assert ctrl.pet.is_point_on_cat_body(ctrl.pet.width() // 2, 22 * 2) is True, "小橘肚子中心应可点击"
        # 头顶特效在独立 100% 穿透浮层中，alert 时自动显示，idle 时自动隐藏
        ctrl.pet._set_anim("alert", reset=True)
        assert ctrl.pet._fx_overlay.isVisible() is True, "alert 时头顶感叹号穿透浮层应显示"
        ctrl.pet._set_anim("idle", reset=True)
        assert ctrl.pet._fx_overlay.isVisible() is False, "idle 时头顶特效浮层应自动隐藏"

        # 测试状态切换（不开启摄像头）
        ctrl._on_pet_state_changed("good", "", 0, False)
        assert ctrl.pet.current_anim == "idle"

        ctrl._on_pet_state_changed("alert", "凑太近/探颈", 1, False)
        assert ctrl.pet.current_anim == "alert"

        ctrl._on_pet_state_changed("warn", "小橘提醒你：离屏幕太近啦！", 2, False)
        assert ctrl.pet.current_anim == "warn"
        assert ctrl.pet.speech_bubble.isVisible()

        ctrl._on_pet_state_changed("praise", "坐直啦，好棒～", 0, False)
        assert ctrl.pet.current_anim == "happy"

        ctrl._on_pet_state_changed("sleep", "", 0, False)
        assert ctrl.pet.current_anim == "sleep"

        # 测试全屏自动隐藏小橘与恢复
        ctrl._on_pet_state_changed("sleep", "", 0, True)
        assert not ctrl.pet.isVisible()
        ctrl._on_pet_state_changed("good", "", 0, False)
        assert ctrl.pet.isVisible()

        # 测试纯小橘模式（关闭全屏柔暗）
        ctrl.set_screen_dim_enabled(False)
        ctrl._on_pet_state_changed("warn", "小橘提醒你：腰塌下去咯，挺起来～", 2, False)
        assert ctrl.overlay._target_stage == 0
        ctrl.set_screen_dim_enabled(True)

        # 测试尺寸切换并恢复 2x
        ctrl.change_pet_scale(3)
        assert ctrl.pet.width() == xp.SPRITE_SIZE * 3
        ctrl.change_pet_scale(4)
        assert ctrl.pet.width() == xp.SPRITE_SIZE * 4
        ctrl.change_pet_scale(2)
        assert ctrl.pet.width() == xp.SPRITE_SIZE * 2

        # 渲染视觉质检拼图（1100x660）：上排尺寸对比（带 44px 模拟任务栏），下排核心状态 + 气泡 + 托盘图标
        sheet = QPixmap(1100, 660)
        sheet.fill(QColor("#181C28"))
        p = QPainter(sheet)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 标题
        p.setPen(QColor("#EEF2FF"))
        p.setFont(QFont("Microsoft YaHei UI", 14, QFont.Weight.Bold))
        p.drawText(24, 34, "XiaoJu v2 视觉质检：左=2×(64px 默认) / 中=3×(96px) / 右=4×(128px) 在 44px 任务栏上的实机比例")

        # 上排：模拟 44px 任务栏底条
        taskbar_y = 264
        p.fillRect(24, taskbar_y, 1052, 44, QColor("#11141E"))
        p.setPen(QPen(QColor("#334155"), 1))
        p.drawLine(24, taskbar_y, 1076, taskbar_y)
        p.setPen(QColor("#94A3B8"))
        p.setFont(QFont("Microsoft YaHei UI", 10))
        p.drawText(40, taskbar_y + 27, "Windows 任务栏模拟区（高 44px）")

        scale_slots = [(2, 160, "2× 小巧 (64px · 默认)"), (3, 470, "3× 适中 (96px)"), (4, 810, "4× 偏大 (128px)")]
        for sc, cx, label in scale_slots:
            ctrl.pet.set_scale(sc)
            ctrl.pet.set_facing(-1)
            ctrl.pet._set_anim("idle", reset=True)
            pm = ctrl.pet.render_frame_to_pixmap()
            draw_x = cx - pm.width() // 2
            draw_y = taskbar_y - pm.height() + sc
            p.drawPixmap(draw_x, draw_y, pm)
            p.setPen(QColor("#7FD8BE") if sc == 2 else QColor("#CBD5E1"))
            p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold if sc == 2 else QFont.Weight.Normal))
            p.drawText(cx - 80, taskbar_y + 27, label)

        # 下排：3× 清晰展示全部联动状态 + 像素气泡 + 托盘图标
        p.setPen(QColor("#EEF2FF"))
        p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Weight.Bold))
        p.drawText(24, 348, "核心体态联动状态（均以最近邻无模糊渲染 + 像素 FX + 中文像素气泡）")

        ctrl.pet.set_scale(3)
        states = [
            ("idle", 0, -1, None, "正常待机 (idle)"),
            ("alert", 0, -1, None, "一阶警觉 (alert + !)"),
            ("warn", 1, -1, "小橘提醒你：离屏幕太近啦！", "二阶提醒 (warn + 气泡)"),
            ("happy", 4, 1, "坐直啦，好棒～", "坐直表扬 (happy + ❤)"),
            ("sleep", 1, -1, None, "暂停/休眠 (sleep + Zzz)"),
            ("drag", 1, 1, None, "拎起蹬腿 (drag)"),
        ]

        bubble = xp.PetSpeechBubble()
        start_x = 34
        slot_w = 174
        base_y = 560

        for i, (anim, fidx, face, btext, caption) in enumerate(states):
            cx = start_x + i * slot_w + slot_w // 2
            ctrl.pet.set_facing(face)
            ctrl.pet._set_anim(anim, reset=True)
            ctrl.pet._frame_idx = fidx
            pm = ctrl.pet.render_frame_to_pixmap()
            p.drawPixmap(cx - pm.width() // 2, base_y - pm.height(), pm)

            if btext:
                bubble.show_bubble(btext, cx, base_y - pm.height() + xp.PAD_TOP * 3)
                app.processEvents()
                bpm = bubble.grab()
                p.drawPixmap(cx - bpm.width() // 2, base_y - pm.height() - bpm.height() + 36, bpm)
                bubble.hide_bubble()

            p.setPen(QColor("#CBD5E1"))
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.drawText(cx - 78, base_y + 22, 156, 22, Qt.AlignmentFlag.AlignCenter, caption)

        bubble.close()

        # 底部右侧绘制 4 种状态托盘图标
        p.setPen(QColor("#94A3B8"))
        p.setFont(QFont("Microsoft YaHei UI", 10))
        p.drawText(24, 628, "系统托盘动态小橘图标（绿=守护中 / 黄=注意 / 红=提醒 / 灰=休眠暂停）：")
        for idx, code in enumerate(("normal", "warning", "alert", "paused")):
            ic_pm = ctrl._icons[code].pixmap(36, 36)
            p.drawPixmap(480 + idx * 54, 604, ic_pm)

        p.end()
        out_png.parent.mkdir(parents=True, exist_ok=True)
        assert sheet.save(str(out_png), "PNG"), "保存视觉质检图失败"

        # 恢复配置里的默认 2x
        ctrl.change_pet_scale(2)
        print(f"  OK: 状态机全流程通过，视觉质检图已输出到 {out_png}")
    finally:
        ctrl.cleanup()
        app.processEvents()


def main() -> None:
    app = QApplication(sys.argv)
    run_logic_tests()
    qa_out = PROJECT_DIR / "tests" / "xiaoju_v2_qa.png"
    run_ui_and_visual_qa(app, qa_out)
    print("\nALL CHECKS PASSED!")


if __name__ == "__main__":
    main()
