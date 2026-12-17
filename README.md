<p align="center">
  <img src="web/assets/logo.png" width="112" alt="星布谷地 · 乐坊 Logo" />
</p>

<h1 align="center">星布谷地 · 乐坊 (StarValley Music Studio)</h1>

<p align="center">
  面向《星布谷地》游戏内 7 键乐器（笛子 / 尤克里里）的桌面编排与自动演奏工具，集成 <b>MIDI 智能编排、可视化时间轴微调、Web Audio 实时试听、零落地自动演奏</b> 与 <b>双人局域网 / ZeroTier 同步合奏</b>。
</p>

## 界面预览

**编排工坊**：MIDI 智能编排、小节裁剪条、双声部 Piano-Roll 逐音微调与 7 键仿真圆盘

![编排工坊界面](src/workbench.png)

| 双人合奏（局域网 / ZeroTier 同步推谱与起拍） | 本地曲库（MIDI / 纯音频 / 演奏脚本管理） |
| :---: | :---: |
| ![双人合奏界面](src/duet.png) | ![本地曲库界面](src/library.png) |

## 核心功能

- **MIDI 智能编排**：自动识别原调与主旋律轨，支持自动借调降低单八度折返，同时生成笛子旋律（单音 / 复调）与尤克里里顺阶和弦扫弦（`pop` / `change` / `half` / `beat`）。
- **可视化时间轴与逐音微调**：小节条快速裁剪片段，Piano-Roll 支持缩放、拖拽平移与播放跟随；`Ctrl+点击` 或右键音符可直达逐音编辑器，单独调整音高、按住时长与空闲时长。
- **实时试听与纯按键简谱**：内置 Web Audio 仿真发声与底部 7 键圆盘互动试弹，支持一键生成并复制多种排版格式的纯按键简谱。
- **本机自动演奏与脚本导出**：支持免导出直接向游戏窗口发送按键（随时按 `F8` 急停），也可导出独立的 `.ps1` / `.bat` 脚本方便离线使用或分享。
- **双人远程合奏同步**：通过局域网或 ZeroTier 互联，自动测量 RTT 做单程延迟补偿，支持一键向好友推谱、实时聊天与双向同步起拍 / 急停。
- **纯音频主旋律提取（实验性）**：支持从 `.mp3` / `.wav` / `.flac` 等音频提取主旋律（提供 AI 轻量 ONNX 模型与 DSP 两种方案，需本机已安装 `ffmpeg`）。
- **界面自定义**：支持工坊与合奏台卡片拖拽排序、栏宽与卡片高度调节，配置与缓存统一保存在项目 `data/` 目录内。

## 乐器键位对照

两种乐器共用 `A S D F J K L` 七个按键：

| 按键 | A | S | D | F | J | K | L |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **笛子（首调唱名）** | `1 do` | `2 re` | `3 mi` | `4 fa` | `5 so` | `6 la` | `7 ti` |
| **尤克里里（C 大调和弦）** | `C` | `Dm` | `Em` | `F` | `G` | `Am` | `G7` |

更多乐理映射说明详见 [docs/乐器按键说明.md](docs/乐器按键说明.md)。

## 快速开始

**运行环境**：Windows 10 / 11（内置 Edge WebView2 Runtime）、Python 3.10+。

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. 启动桌面界面（或直接双击根目录 .bat）
.\.venv\Scripts\python.exe app.py
```

- 双击 **`启动星布谷地乐坊.bat`**：以管理员权限启动（**推荐**，游戏以管理员身份运行时必须提权才能稳定发送按键）。
- 双击 **`启动星布谷地乐坊_普通权限.bat`**：以普通权限启动（适合日常编排、试听与写谱）。
- 将自己的 `.mid` 文件放入 `Music-Mid/` 目录，或直接拖入主界面即可开始编排。

### 命令行工具（可选，仅依赖 Python 标准库）

```powershell
# 分析 MIDI 结构与最佳借调指法
python midi2game.py "曲名.mid" --info

# 导出双人合奏同步脚本（.ps1 + .bat）
python midi2game.py "曲名.mid" 曲名 --duet --uke-style change
```

## 打包为独立 EXE

安装 PyInstaller 后，直接双击 `build_exe.bat` 即可构建到 `dist/星布谷地乐坊/`：

```powershell
.\.venv\Scripts\pip.exe install pyinstaller
.\build_exe.bat
```

## 目录结构

```text
├── app.py                        # pywebview 桌面主入口
├── midi2game.py                  # MIDI 解析、编排与脚本生成引擎
├── backend/                      # 后端 API、编排服务、演奏引擎、合奏同步、音频提取与日志
├── web/                          # 前端页面、样式与 web/js/ 模块脚本
├── docs/                         # 乐器按键与乐理参考说明
├── models/                       # 实验性纯音频扒谱所用轻量 ONNX 模型
├── src/                          # README 界面预览截图
├── 启动星布谷地乐坊.bat           # 管理员权限启动入口
├── 启动星布谷地乐坊_普通权限.bat   # 普通权限启动入口
└── build_exe.bat / *.spec        # PyInstaller 打包脚本
```

## 注意事项

- **权限与急停**：自动演奏期间随时按 **`F8`** 可立即停止并自动释放所有按键；若游戏内无按键响应，请改用管理员权限启动。
- **双人联机防火墙**：若测速连不上好友，双方在管理员 PowerShell 中放行 TCP `18765` 端口即可：
  ```powershell
  New-NetFirewallRule -DisplayName "DuetSync-18765" -Direction Inbound -Protocol TCP -LocalPort 18765 -Action Allow
  ```
- **音频与本地数据**：仓库默认排除个人曲库与游戏原声采样文件（无本地采样时自动使用内置 Web Audio 合成音色）；运行配置、缓存与日志分别保存在本地 `data/` 与 `logs/` 目录，不纳入 Git 追踪。

## 免责声明

- 本项目仅供个人学习交流、音乐编排与休闲娱乐使用，**与《星布谷地》游戏官方无任何关联**。
- 本工具仅通过 Windows 标准键盘输入接口实现乐谱辅助演奏，不修改、不注入、不读取任何游戏内存或程序文件。
- 请遵守相关游戏的用户协议与社区规范；因使用、修改或传播本工具所产生的任何账号风险、封禁或其他损失，均由使用者自行承担，作者不承担任何责任。
- 请尊重原创音乐版权，勿将受版权保护的音频或乐谱用于商业用途。

## 开源协议

- 本项目源代码基于 **MIT License** 开源，可自由使用、修改与分发，需保留原作者版权及许可声明。
- 第三方组件与模型归属：
  - `models/nmp.onnx` 源自 Spotify [Basic Pitch](https://github.com/spotify/basic-pitch)，遵循 **Apache-2.0 License**。
  - 运行依赖 `pywebview`（BSD-3-Clause）、`numpy`（BSD-3-Clause）、`onnxruntime`（MIT）及其传递依赖均采用宽松开源协议；纯音频提取所调用的外部 `ffmpeg` 由用户本机自行安装，不随本仓库分发。

