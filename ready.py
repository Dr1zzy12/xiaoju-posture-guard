"""Check the runtime before showing a success message. Does not use the camera."""

import sys
from pathlib import Path

base = Path(__file__).resolve().parent
for path in ("face_landmarker.task", "pose_landmarker_lite.task", "assets/atlas.json"):
    if not (base / path).is_file():
        sys.exit("小橘的程序文件不完整，请重新解压整个压缩包。")

import posture_engine
import xiaoju_app
assert callable(xiaoju_app.main)

if __name__ == "__main__":
    if "--verify" in sys.argv:
        d = posture_engine.HybridPostureDetector()
        try:
            if not d.has_pose_engine:
                sys.exit("肩膀识别没有准备好，请再运行一次安装。")
        finally:
            d.close()
    (base / "我的数据").mkdir(exist_ok=True)
    print("小橘已准备好。")

