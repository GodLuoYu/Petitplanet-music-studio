# AGENTS.md — 星布谷地 · 乐坊 (StarValley Music Studio)

面向《星布谷地》7 键乐器（笛子 / 尤克里里）的 Windows 桌面编排与自动演奏工具（Python 3.10+ / `pywebview` EdgeChromium WebView2 / 零构建 Vanilla JS）。

## 1. 目录结构

```text
├── app.py                        # 桌面主入口：日志/MIME/no-cache 补丁、CLR 兼容、WebView2 启动
├── midi2game.py                  # 核心乐理引擎（纯标准库）：MIDI 解析、借调、笛子/尤克里里编排、.ps1/.bat 生成
├── backend/                      # Python 后端服务层
│   ├── api.py                    # pywebview JS<->Python 桥接 (AppAPI)、配置读写与 data/ 目录探测迁移
│   ├── midi_service.py           # MIDI 缓存分析、裁剪编排、双乐器逐音覆盖/新增音符排布、脚本导出
│   ├── player_engine.py          # Windows SendInput 零落地演奏引擎、F8 急停钩子、管理员提权重启
│   ├── sync_service.py           # 双人合奏 HTTP 同步服务（端口 18765）、RTT 测速补偿、推谱与聊天
│   ├── audio_to_midi.py          # 实验性纯音频扒谱（ONNX Basic Pitch + DSP 双方案，调用外部 ffmpeg）
│   ├── win_clr_fix.py            # 中文路径下 pythonnet/CLR 零写入复用纯英文镜像补丁
│   └── logger.py                 # 前后端统一诊断日志（落盘 logs/app.log）
├── web/                          # 前端静态资源（pywebview 内置 HTTP 服务直出，零构建步骤）
│   ├── index.html                # 单页三标签布局（编排工坊 / 双人合奏 / 本地曲库）与弹窗
│   ├── styles.css                # 全部界面样式、主题变量与自定义布局拖拽样式
│   ├── assets/                   # 应用图标（logo.png、7 尺寸兼容 .NET 的 logo.ico）
│   ├── samples/                  # [Git 忽略] 本地录制的 14 个游戏原声 .ogg 采样，缺失时自动回退合成音
│   └── js/                       # 前端脚本与功能模块（含 logger.js、audio.js、app.js 与 SV 业务模块，按序 defer 加载）
├── docs/                         # 项目文档
│   └── 乐器按键说明.md            # 7 键映射与乐理参考说明
├── models/nmp.onnx               # Spotify Basic Pitch 轻量 ONNX 模型（Apache-2.0）
├── build_exe.bat / *.spec        # PyInstaller 单目录打包脚本（自动递归打包 web/ 与 models/）
├── 启动星布谷地乐坊.bat           # 管理员权限启动入口（游戏提权时必需）
├── 启动星布谷地乐坊_普通权限.bat   # 普通权限启动入口
└── data/ / logs/ / Music-Mid/    # [Git 忽略] 运行期配置与 WebView2 缓存 / 日志 / 个人曲库
```

## 2. 前端 `web/js/` 模块职责

按 `web/index.html` 底部 `<script defer>` 加载顺序排列（`logger.js` / `audio.js` 分别暴露 `window.StarValleyLog` / `window.StarValleyAudio`，其余模块挂载在 `window.SV`）：

| 模块 | 职责 |
| :--- | :--- |
| `logger.js` | 前端日志采集与批量上报 (`window.StarValleyLog`) |
| `audio.js` | Web Audio 试听引擎 (`window.StarValleyAudio`)：原声采样预加载 + 合成音兜底 |
| `core.js` | `window.SV` 命名空间、全局 `state`、通用工具（`$`/`toast`/`copyText`）及顶部导航/置顶/提权 |
| `dock.js` | 底部 7 键仿真圆盘键盘（支持键盘 `A S D F J K L` 与鼠标按住持续吹奏）、音量与传输状态栏 |
| `preview.js` | Web Audio 试听调度、来源隔离（`workbench`/`duet`/`library`）、时间轴暂停/继续与空格快捷键 |
| `roll.js` | Piano-Roll 画布渲染、缩放/拖拽平移/跟随、双声部色块命中、悬停提示与时间轴 `Shift` 连选 |
| `inspector.js` | 笛子/尤克里里逐音编辑、内联添加音符（填隙/顺延）、`Ctrl/Shift/Ctrl+A/Esc` 多选批量编辑、小节简谱 |
| `text-score.js` | 纯按键/音调简谱多格式生成与剪贴板复制弹窗 |
| `audio-extract.js` | 实验性纯音频扒谱配置弹窗与重新提取联动 |
| `workbench.js` | 编排工坊主控：文件加载/拖放、小节裁剪条、参数联动、`arrange_midi` 调度、本机演奏与导出弹窗 |
| `duet.js` | 双人合奏台：IP 脱敏切换、测速连接、状态轮询、一键推谱、双向起拍/急停与快捷聊天日志 |
| `library.js` | 本地曲库（MIDI / 纯音频 / `.ps1` 脚本）扫描、搜索、自定义扫描目录管理 |
| `logs.js` | 运行诊断日志查看弹窗、筛选、打开日志目录与一键复制诊断报告 |
| `layout.js` | 工坊与合奏台卡片拖拽排序、跨栏、栏宽分隔条与卡片高度调节（持久化到 `data/config.json`） |
| `app.js` | 前端启动入口：按序初始化各模块与 `get_boot_info()` |

## 3. 关键技术约定

### 前端与桥接
- **零构建与经典脚本**：前端坚持原生 HTML/CSS/JS + `<script defer>` 共享 `window.SV`，**不要**擅自改用 ES Modules（`type="module"` 易受 Windows 注册表 MIME 异常阻塞）或引入 Node 构建工具链。
- **`pywebview` 桥接规范**：`backend/api.py` 中 `AppAPI` 的所有非公开成员必须使用下划线前缀（如 `_window`、`_midi`、`_sync`、`_config`），否则 `pywebview` 会递归反射序列化导致启动失败。
- **静态资源防缓存**：`app.py` 已对 `bottle.static_file` 打 `no-cache` 补丁并显式注册 `.js`/`.css`/`.ogg`/`.png`/`.ico` MIME 类型，避免 WebView2 缓存旧资源。

### 乐理、编排与时间轴编辑
- **7 键统一映射**：`KEYS = ['A', 'S', 'D', 'F', 'J', 'K', 'L']`；笛子对应首调 `1 do ~ 7 ti`，尤克里里对应 C 大调顺阶和弦 `C Dm Em F G Am G7`；笛子超八度仅保留原样折返（`range_mode='wrap'`）。
- **全曲绝对坐标绑定**：原始 MIDI 音符（笛子与尤克里里）一律使用全曲绝对毫秒稳定 ID `m_<abs_ms>_<slot>` 作为覆盖键，新增音符同时保存全曲 `abs_ms` 与锚点偏移 `anchor_id / anchor_offset_ms`——切换裁剪起止时间或小节段时修改严格跟随原音符，绝不串位。
- **统一单遍时间轴排布**：`backend/midi_service.py` 中 `_apply_track_edits` 先合并原始音符、填隙新增音符（默认 `shift_after=False`，不推后后续原始音符）与顺延新增音符（`shift_after=True`），再执行统一单遍顺序计算；**任意前驱音符显式修改的「空闲时长」优先级最高**，紧随其后的新增音符自动顺延，不被起始时间锁死。
- **试听来源严格隔离与暂停**：`state.previewSource` 严格区分 `'workbench'` / `'duet'` / `'library'`，非工坊试听绝不驱动工坊时间轴播放头；暂停态（`state.previewPaused`）在重算编排时保持原位并停止自动翻页抢视野。

### Windows 运行时与打包
- **数据本地化与权限回退**：运行配置、WebView2 缓存与临时文件默认全部留在项目 `data/`，日志留在 `logs/`；普通权限下可能被禁止写 C 盘，写入探测须实测建目录与写文件（`_is_dir_writable`），不可依赖 `exist_ok=True`。
- **中文路径 CLR 兼容**：`backend/win_clr_fix.py` 必须在 `import webview` / `import clr` 前调用；普通权限写 C 盘受限时优先零写入只读复用 `%TEMP%\StarValleyMusicStudio_clr` 中已有镜像，镜像范围严格限定在 `pythonnet/runtime` 与 `webview/lib`。
- **批处理与图标规范**：所有 `.bat`/`.cmd` 文件必须使用 Windows `CRLF (\r\n)` 与纯 ASCII（严禁 `chcp 65001` + UTF-8 中文 + `LF` 混用），入口先 `cd /d "%~dp0"`；`web/assets/logo.ico` 中 `< 256px` 尺寸必须为未压缩 32-bit BGRA DIB，确保 `.NET Framework` 的 `System.Drawing.Icon` 正常加载。

### Git 与仓库边界
- `Music-Mid/`、游戏原声采样（`web/samples/*.ogg`）、`data/`、`logs/`、`.venv/`、`.agents/`、`build/`、`dist/` 均由 `.gitignore` 排除，不入库。
- 提交遵循项目规则 `.agents/rules/git-commit.md`：按改动性质原子拆分（`feat`/`fix`/`refactor`/`docs`/`chore`），显式 `git add <file>`（禁止 `git add -A` / `git add .`），使用中文 Conventional Commits，未经用户明确指示不执行 `git push`。
