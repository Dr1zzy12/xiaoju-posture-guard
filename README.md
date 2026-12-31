# 小橘 · 无感体态守护桌宠（XiaoJu PostureGuard）

一只蹲在 Windows 任务栏上的像素小橘猫，内置 **100% 纯本地离线 AI 体态监测引擎**（MediaPipe Face Landmarker + Google Pose Landmarker Lite），画面完全在本机处理、不保存照片或视频、绝不上传联网，用克制而不打断专注力的方式帮你告别凑屏、塌腰、歪坐与乌龟颈。

![小橘视觉预览](docs/preview.png)

## 5.3 版本亮点

- **开箱即用 Windows 安装包（免装 Python）**：[Releases](../../releases) 直接提供 `XiaoJu-5.3-Setup-x64.exe`（内置独立 Python 3.13 运行时与全部依赖），无需自行安装 Python 或联网 `pip`，无需管理员权限，自动创建桌面/开始菜单快捷方式并支持系统「应用和功能」标准卸载。
- **个人数据与程序目录分离**：校准配置（`xiaoju_config.json`）、每日统计（`xiaoju_stats.json`）与测试记录（`测试记录.jsonl`）统一保存在 `%LOCALAPPDATA%\XiaoJu`，后续覆盖升级或重装不会丢失个人数据。
- **重构后的稳健体态核心（`posture_core.py`）**：
  - 双引擎四维监测：综合监测靠近/远离、肩线倾斜、头肩偏移、身体侧移/下沉与头肩间距；全帧人脸丢失时自动按头部位置局部重检，只检测到部分人体时暂停评分，不凭空补造肩部数据。
  - **侧倾即时轻提醒**：肩线倾斜与头肩偏移连续两帧同向超限时，无需等待冷静期即可快速触发小橘感叹号提示（不立刻压暗屏幕）；其他姿势沿用独立计时与冷静期。
  - **分级提醒与声音提示**：支持「严格 / 标准 / 宽松」档位与单项滑杆微调；强提醒支持轻量 Windows 通知音提示（默认 35% 音量，可试听、调音量或关闭）。
- **像素桌宠与防打扰设计**：
  - 支持自由拖拽、大小调节、开关散步与小动作、隐藏后从托盘找回；
  - 支持可选屏幕柔暗提醒、全屏应用/视频时自动暂停并释放摄像头、休息 30 分钟、开机自启与实时摄像头/详情测试面板。

## 快速上手（Windows）

### 方式一：直接安装（推荐，无需 Python）

1. 前往右侧 **[Releases](../../releases)** 下载最新的 **`XiaoJu-5.3-Setup-x64.exe`** 并双击安装。
2. 安装完成后双击桌面图标 **「小橘」** 启动。
3. 首次打开让脸和双肩都进入画面，点击 **「记住我的坐姿」**，自然坐好约 9 秒完成校准。

> **从 5.2 升级提示**：5.2 的个人数据保存在 `程序文件\我的数据\`，5.3 改存到 `%LOCALAPPDATA%\XiaoJu\`。升级后可重新校准，或手动将旧目录下的 `xiaoju_config.json` 和 `xiaoju_stats.json` 复制到新目录。

### 方式二：从源码运行（开发者）

1. 安装 Windows 64 位 **Python 3.10 ~ 3.13**（推荐 3.13）。
2. 创建虚拟环境并安装依赖：
   ```bash
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   .venv\Scripts\pip install --no-deps mediapipe
   ```
3. 启动小橘：
   ```bash
   .venv\Scripts\pythonw.exe launch.py
   ```
4. 运行离线回归测试（不调用真实摄像头）：
   ```bash
   .venv\Scripts\python.exe tests\verify_xiaoju.py
   ```

## 日常使用

- **右键小橘本体** 或 **任务栏托盘小橘图标** 打开设置；**左键拖动** 可调整小橘位置。
- **坐姿**：暂停、休息 30 分钟、看摄像头、重新校准、调整提醒灵敏度与单项滑杆。
- **小橘**：调整大小、开关散步与小动作、隐藏/显示桌宠。
- **偏好**：开关屏幕压暗、全屏时暂停、提示音试听/音量/开关、开机启动。
- **热键**：`Ctrl + Alt + C` 重新校准；`Ctrl + Alt + P`（被占用时回退为 `Ctrl + Alt + Space`）暂停/恢复检测。

## 项目结构

```text
xiaoju-posture-guard/
├── launch.py                      # 窗口化启动入口与异常提示
├── xiaoju_app.py                  # 主控制器、系统托盘与菜单调度
├── xiaoju_pet.py                  # 小橘像素渲染、热区遮罩、特效与散步
├── cat_ui.py                      # 设置面板、开关与单项滑杆 UI 组件
├── posture_core.py                # 稳健体态测量、基准、独立计时与冷静期核心
├── posture_engine.py              # Face + Pose Lite 双引擎检测线程、柔暗遮罩与热键
├── reminder.py                    # 强提醒 Windows 提示音模块
├── review_panel.py                # 摄像头详情面板与误报/漏报测试日志
├── desktop_link.py                # 桌面快捷方式辅助工具
├── ready.py                       # 运行时与模型自检脚本
├── assets/                        # 小橘像素精灵表、动画帧、特效与图标
├── face_landmarker.task           # Google MediaPipe Face Landmarker 离线模型 (Apache-2.0)
├── pose_landmarker_lite.task      # Google MediaPipe Pose Landmarker Lite 离线模型 (Apache-2.0)
├── requirements.txt               # 源码运行最小依赖清单
├── tests/                         # 离线回归测试脚本
└── 开发说明.md                    # 算法演进、判断依据与局限说明
```

## 开源许可与致谢

- 本项目源码与小橘像素素材采用 **MIT License** 开源。
- 内置离线模型 `face_landmarker.task` 与 `pose_landmarker_lite.task` 来自 Google MediaPipe（Apache License 2.0）。
- 算法与交互演进设计参考说明见 [开发说明.md](开发说明.md)。
