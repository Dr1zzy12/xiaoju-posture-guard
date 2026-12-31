"""Windowed launcher with readable errors for an incomplete setup."""

from pathlib import Path
import ctypes
import traceback

if __name__ == "__main__":
    try:
        import sys
        if "--desktop-shortcut" in sys.argv:
            sys.argv.remove("--desktop-shortcut")
            from desktop_link import ensure_shortcut
            if not ensure_shortcut():
                ctypes.windll.user32.MessageBoxW(
                    None, "小橘仍能正常使用。桌面快捷方式创建失败，请检查桌面权限和同名文件。",
                    "小橘", 0x40,
                )
        import xiaoju_app

        xiaoju_app.main()
    except Exception:
        try:
            Path(__file__).with_name("启动记录.txt").write_text(
                traceback.format_exc(), encoding="utf8"
            )
        except OSError:
            pass
        ctypes.windll.user32.MessageBoxW(
            None,
            "请完整解压后重新运行第 1 步。若仍无法启动，请查看程序文件里的启动记录。",
            "小橘暂时没能启动",
            0x30,
        )
