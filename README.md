# PDF页面编辑器 / PDF Page Editor

[![License](https://img.shields.io/badge/License-AGPL%20v3.0-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows-blue)](https://github.com/wze1537/PDFPageEditor)

**中文** | [English](#english)

一个可携带的 Windows PDF 拆分与合并工具。无需安装 Python、PDF 软件或任何运行库，打包为单个 exe，复制即用。
![中文界面](screenshots/light-选中页面.png)
![深色模式](screenshots/dark-选中页面.png)

## 功能

- **跨文件选页**：多个 PDF 同时打开，点选任意页面（支持 Shift 连选），角标显示导出顺序
- **三种导出**：
  - 导出为一个 PDF —— 按点选顺序合成单文件
  - 每页单独导出 —— 批量生成单页 PDF
  - 合并全部文件 —— 按列表顺序合并（按钮在文件列表下方）
- **拖拽即用**：拖入 PDF 添加文件，拖动列表调整合并顺序，拖动滑块/Ctrl+滚轮缩放缩略图
- **真实缩略图**：后台线程渲染 PDF 页件缩略图 + LRU 缓存，加载/缩放/导出期间界面全程可用
- **现代界面**：跟随 Windows 深浅色自动切换（含标题栏），也可手动切换；支持中文 / English 自动识别系统语言
- **安全导出**：原子写入，中断不会损坏已有文件；自动避免覆盖正在使用的源文件

## 使用

### 直接运行（推荐）

从 [Releases](https://github.com/wze1537/PDFPageEditor/releases) 下载 `PDFEditor.exe`，双击即可。无需任何依赖。

### 快捷键

| 快捷键 | 功能 |
|---|---|
| Ctrl+O | 打开文件 |
| Ctrl+A | 全选当前文件页面 |
| Esc | 清除全部选择 |
| Ctrl+S | 导出为一个 PDF |
| Delete | 移除当前文件 |

### 界面语言

自动按系统语言选择：**中文系统默认中文，其他系统默认 English**。左下角语言按钮（中文界面显示「English」、英文界面显示「中文」）点击即切换，即时生效。

## 从源码构建

在安装了 Python 3.10+ 的 Windows 电脑上：

```bat
build_windows.cmd
```

脚本会自动创建虚拟环境、安装依赖并生成 `dist\PDFEditor.exe`（约 80–100MB，PyInstaller 已配置瘦身）。

直接运行源码：

```bat
python -m pip install -r requirements.txt
python app_qt.py
```

Linux/macOS 亦可运行（深色标题栏仅限 Windows 生效）。

## 许可证

本项目以 **AGPL-3.0** 开源（因渲染引擎 PyMuPDF 采用 AGPL 双授权，本项目随之采用同一许可证）。任何人可自由使用、修改、再分发，但再分发（含修改版 exe）必须同样以 AGPL 开源。第三方组件见 [THIRD_PARTY.md](THIRD_PARTY.md)。闭源商用需另购 [PyMuPDF 商业授权](https://pymupdf.io/licensing/)。

---

<a name="english"></a>

# PDF Page Editor

**[中文](#中文)** | English

A portable Windows tool for splitting and merging PDF files. No Python, PDF reader, or runtime libraries required — ships as a single executable.

![English UI](screenshots/en-light-selected.png)
![Dark mode](screenshots/en-dark-selected.png)

## Features

- **Cross-file page picking**: open multiple PDFs at once, click any page to select (Shift+click for ranges); badges show export order
- **Three export modes**:
  - Export as one PDF — combine picks in click order
  - Export per page — batch single-page PDFs
  - Merge all files — in list order (button under the file list)
- **Drag & drop**: drop PDFs to add, drag list items to reorder, drag slider / Ctrl+wheel to zoom thumbnails
- **Real thumbnails**: rendered in a background thread with LRU caching — UI stays responsive during load, zoom, and export
- **Modern UI**: follows Windows light/dark theme (title bar included) with manual override; UI language auto-detects between 中文 / English
- **Safe export**: atomic writes never corrupt existing files on interruption; source files never overwritten
## Usage

### Run directly (recommended)

Download `PDFEditor.exe` from [Releases](https://github.com/wze1537/PDFPageEditor/releases) and double-click. No dependencies.

### Shortcuts

| Shortcut | Action |
|---|---|
| Ctrl+O | Open files |
| Ctrl+A | Select all pages of current file |
| Esc | Clear selection |
| Ctrl+S | Export as one PDF |
| Delete | Remove current file |

### UI Language

The interface follows your system language: **Chinese systems default to 中文, everything else to English**. The language button (bottom-left) shows the other language's name — click it to switch instantly.

## Build from source

On a Windows machine with Python 3.10+:

```bat
build_windows.cmd
```

The script creates a venv, installs dependencies and produces `dist\PDFEditor.exe` (~80–100MB after slimming).

Run from source:

```bat
python -m pip install -r requirements.txt
python app_qt.py
```

Linux/macOS also work (title-bar darkening is Windows-only).

## License

This project is open-sourced under **AGPL-3.0** (the rendering engine PyMuPDF is dual-licensed under AGPL, so this project follows suit). You are free to use, modify, and redistribute — but redistributions (including modified exe) must also be AGPL open-source. Third-party components: [THIRD_PARTY.md](THIRD_PARTY.md). Commercial closed-source use requires a [PyMuPDF commercial license](https://pymupdf.io/licensing/).
