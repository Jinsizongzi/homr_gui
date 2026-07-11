# HOMR GUI · 截图 → MusicXML → 直接 Ctrl+V 进 MuseScore

把钢琴谱**截图**丢给它，几秒后直接去 MuseScore 3 里**按 Ctrl+V**，音符就粘进谱面了。

本项目 fork 自 [Quackone/homr_gui](https://github.com/Quackone/homr_gui)（作者尤里uri，基于
[liebharc/homr](https://github.com/liebharc/homr) 光学乐谱识别引擎的 PyQt6 封装），在其基础上做了两阶段改造：

## 本 fork 的改动

**阶段1 — 输出 MusicXML**
- 识别产物由 MIDI 改为 **MusicXML**（去掉 music21 转换步骤，启动更快），可直接拖入 MuseScore 打开
- 工作文件统一收进 `work/` 子目录；仓库瘦身，移除训练/文档/Docker 等运行时不需要的内容

**阶段2 — 真·Ctrl+V 粘贴（核心功能）**
- 识别成功后自动把结果转成 MuseScore 3.6.2 的内部剪贴板格式
  `application/musescore/stafflist`，在 MuseScore 里选中任意小节按 **Ctrl+V** 即可粘贴——
  自动加小节、跨小节音符自动拆分打延音线，tie / slur / 多声部 / 多谱表 / 连音符均支持
- 格式合成器见 [`stafflist.py`](stafflist.py)：解析 MuseScore CLI 转出的 `.mscx`，复用其音符 XML，
  重组为剪贴板容器（tick 光标 + `<location>` 相对定位 + `voiceOffset`），规格逆向自
  MuseScore 3.6.2 源码（`libmscore/paste.cpp` 等）并经真实字节对拍验证

## 工作流程

```
Win+Shift+S 截图
   → homr OCR（onnxruntime，纯 CPU 可用）
   → MusicXML                        ← 拖拽版到此为止，拖入 MuseScore 即可
   → MuseScore3.exe CLI 转 .mscx
   → stafflist.py 合成剪贴板格式
   → 系统剪贴板                      ← 去 MuseScore 选中小节 Ctrl+V
```

## 环境与使用

1. Python 3.11+ 建 venv 并安装依赖：
   ```
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
2. 安装 [MuseScore 3.6.2](https://musescore.org/)（**必须 3.x**，4.x 剪贴板格式不同），
   并按实际安装路径修改 `homr_gui_cpu.py` / `homr_gui.py` 顶部的 `MUSESCORE_EXE` 常量
   （找不到该路径时 Ctrl+V 功能自动禁用，退化为拖拽模式）
3. 双击启动器：
   - **`启动-CtrlV粘贴版.bat`** —— 识别后剪贴板自动变为 MuseScore 粘贴格式（推荐）
   - **`启动-MusicXML拖拽版.bat`** —— 只产出 MusicXML 供拖拽，不覆盖你的剪贴板
4. `Win+Shift+S` 框选屏幕上的乐谱 → 等按钮变绿 → 去 MuseScore 点选目标小节 → `Ctrl+V`

首次运行会自动下载 onnx 模型（约 150MB）。识别为 CPU 推理，一整页约 25 秒，单行几秒。

## 已知限制

- 目标必须是 **MuseScore 3.x**（粘贴格式 `version="3.02"` 与 4.x 不兼容）
- tie / slur 能否粘出取决于 homr 是否识别出它们（粘贴链路本身完整支持）
- 粘贴目标需先选中一个音符/休止符或范围选区（MuseScore 粘贴的通用前提）

## 开源协议

**GNU AGPLv3**（沿承 homr）。感谢 [liebharc/homr](https://github.com/liebharc/homr)
与 [Quackone/homr_gui](https://github.com/Quackone/homr_gui)。
