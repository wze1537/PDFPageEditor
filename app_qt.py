"""PDF 快速编辑器 — PySide6 版本

功能：打开/拖入 PDF、文件排序、跨文件选页、导出为一个 PDF、按页分别导出、按顺序合并全部文件。
缩略图在单独线程中按需渲染（仅渲染可见页面）并做 LRU 缓存，界面不会因渲染卡顿。
界面跟随 Windows 深浅色，也可手动切换；Windows 上标题栏同步为深色/浅色。

响应性设计（加载/缩放/导出期间界面保持可用）：
- 所有 PyMuPDF 操作（打开、渲染）都在单个低优先级后台线程执行，PyMuPDF 在 C 层释放 GIL，
  渲染再忙也不阻塞 UI 线程；
- 缩略图渲染任务带节流：每张之间小睡片刻，避免占满一个核；
- 加载文件时列表立即显示「读取中…」占位行，网格顶部显示渲染进度胶囊；
- 缩放拖动时防抖：只做快速重排与已缓存图的即时缩放显示，停手后才按新尺寸渲染；
- 导出优先用 PyMuPDF 的 insert_pdf（C 层实现），大文件导出不冻结界面。
"""
import os
import sys
import ctypes
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import (Qt, QObject, QRunnable, QThreadPool, QThread, Signal, QSize, QRect, QRectF,
                            QAbstractListModel, QModelIndex, QByteArray, QUrl, QTimer, QPoint, QLocale)
from PySide6.QtGui import (QColor, QPainter, QPixmap, QImage, QIcon, QFont, QPalette, QPen,
                           QFontMetrics, QGuiApplication, QDesktopServices, QKeySequence, QShortcut,
                           QPainterPath)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QLabel,
                               QPushButton, QToolButton, QListWidget, QListWidgetItem, QListView,
                               QStyledItemDelegate, QStyle, QAbstractItemView, QSlider, QFileDialog,
                               QMessageBox, QStackedWidget, QFrame, QSizePolicy, QMenu, QDialog,
                               QGraphicsDropShadowEffect)

try:
    from PySide6.QtSvg import QSvgRenderer
except Exception:  # pragma: no cover
    QSvgRenderer = None

try:
    import pymupdf as fitz
except Exception:
    try:
        import fitz
    except Exception:
        fitz = None

try:
    from pypdf import PdfReader, PdfWriter
except Exception:
    PdfReader = PdfWriter = None


APP_NAME = {"zh": "PDF页面编辑器", "en": "PDF Page Editor"}
APP_VERSION = {"zh": "版本:v1.0_20261126", "en": "Version: v1.0_20261126"}
APP_CREDIT = "power by glm-5.3/wze1537"
APP_LICENSE = {"zh": "开源许可：AGPL-3.0（含 PyMuPDF / Qt / pypdf）",
               "en": "License: AGPL-3.0 (PyMuPDF / Qt / pypdf)"}
APP_SOURCE = {"zh": "源码：github.com/wze1537/PDFPageEditor",
              "en": "Source: github.com/wze1537/PDFPageEditor"}

# ---------------------------------------------------------------------------
# 界面语言（中文 / English）
# ---------------------------------------------------------------------------

LANG = "zh"          # 全局当前语言：zh / en


def tr(key: str) -> str:
    """按 key 取当前语言文本。未命中的 key 原样返回（便于发现遗漏）。"""
    table = TR.get(key)
    if table is None:
        return key
    return table.get(LANG, table.get("zh", key))


def tr_n(key: str, n: int, **kw) -> str:
    """带数量与格式化参数的翻译。"""
    text = tr(key)
    try:
        return text.format(n=n, **kw)
    except Exception:
        return text


def system_lang() -> str:
    """中文系统 → zh，其他 → en。"""
    try:
        loc = QLocale.system().name()           # 如 "zh_CN" / "en_US"
    except Exception:
        loc = ""
    lang = str(loc).replace("_", "-").split("-")[0].lower()
    return "zh" if lang in ("zh", "cmn", "hak", "nan", "wuu", "yue", "hsn", "gan") else "en"


TR = {
    # ---- 通用 ----
    "app_title": {"zh": "PDF页面编辑器", "en": "PDF Page Editor"},
    # ---- 侧栏 ----
    "open_pdf": {"zh": "打开 PDF", "en": "Open PDF"},
    "files": {"zh": "文件", "en": "Files"},
    "files_n": {"zh": "文件  {n}", "en": "Files  {n}"},
    "move_up": {"zh": "上移", "en": "Move up"},
    "move_down": {"zh": "下移", "en": "Move down"},
    "remove_file": {"zh": "移除此文件", "en": "Remove this file"},
    "side_hint": {"zh": "拖动文件可调整合并顺序", "en": "Drag files to reorder for merging"},
    "merge_all": {"zh": "合并全部文件", "en": "Merge all files"},
    "merge_all_tip": {"zh": "按左侧文件顺序，把所有文件的全部页面合并为一个 PDF",
                      "en": "Merge every page of all files (in list order) into one PDF"},
    "clear_list": {"zh": "清空列表", "en": "Clear list"},
    "theme": {"zh": "主题", "en": "Theme"},
    "theme_auto": {"zh": "跟随系统", "en": "Auto (system)"},
    "theme_light": {"zh": "浅色", "en": "Light"},
    "theme_dark": {"zh": "深色", "en": "Dark"},
    "lang_toggle_tip": {"zh": "切换到 English", "en": "切换到中文"},
    # ---- 页面区 ----
    "pages": {"zh": "页面", "en": "Pages"},
    "select_all": {"zh": "全选本文件", "en": "Select all pages"},
    "select_all_tip": {"zh": "选中当前文件的全部页面（Ctrl+A）",
                       "en": "Select all pages of the current file (Ctrl+A)"},
    "clear_sel": {"zh": "清除选择", "en": "Clear selection"},
    "clear_sel_tip": {"zh": "清除所有文件里已选的页面（Esc）",
                      "en": "Clear selected pages in all files (Esc)"},
    "zoom_in": {"zh": "放大 (Ctrl+滚轮)", "en": "Zoom in (Ctrl+wheel)"},
    "zoom_out": {"zh": "缩小 (Ctrl+滚轮)", "en": "Zoom out (Ctrl+wheel)"},
    "page_preview": {"zh": "页面预览", "en": "Page preview"},
    "no_files_yet": {"zh": "尚未添加文件", "en": "No files yet"},
    "reading": {"zh": "正在读取…", "en": "Reading…"},
    "pages_total_sel": {"zh": "共 {n} 页 · 已选 {m} 页", "en": "{n} page(s) · {m} selected"},
    "pages_total_tip": {"zh": "共 {n} 页 · 点击页面选择，Shift+点击连选",
                        "en": "{n} pages · Click to select, Shift+click for range"},
    # ---- 空状态 ----
    "empty_title": {"zh": "把 PDF 文件拖到这里", "en": "Drop PDF files here"},
    "empty_sub": {"zh": "或点击下方按钮选择文件，可一次添加多个", "en": "Or click the button below to pick files (multiple allowed)"},
    "choose_pdf": {"zh": "选择 PDF 文件", "en": "Choose PDF files"},
    "empty_tips": {"zh": "点选页面 → 导出为一个 PDF 或每页单独导出　·　不选页面 = 使用全部页面",
                   "en": "Click pages → export as one PDF or per-page PDFs  ·  no selection = all pages"},
    # ---- 拖放覆盖层 ----
    "drop_title": {"zh": "松开鼠标即可添加 PDF", "en": "Release to add PDF files"},
    "drop_sub": {"zh": "支持一次拖入多个文件", "en": "Multiple files supported"},
    # ---- 文件列表（委托绘制）----
    "loading_dots": {"zh": "读取中", "en": "Reading"},
    "n_pages": {"zh": "{n} 页", "en": "{n} pages"},
    "selected_n": {"zh": "已选 {n}", "en": "{n} selected"},
    "menu_select_all": {"zh": "全选此文件页面", "en": "Select all pages of this file"},
    "menu_clear_file": {"zh": "取消此文件选择", "en": "Clear selection in this file"},
    "menu_open_folder": {"zh": "打开所在文件夹", "en": "Open containing folder"},
    "menu_remove": {"zh": "从列表移除", "en": "Remove from list"},
    "order_updated": {"zh": "文件顺序已更新", "en": "File order updated"},
    # ---- 页面委托 / 模型 ----
    "page_label": {"zh": "第 {n} 页", "en": "Page {n}"},
    "page_tip_selected": {"zh": "第 {n} 页 · 导出顺序 {m}（再点一次取消）",
                          "en": "Page {n} · export order {m} (click again to deselect)"},
    "page_tip_plain": {"zh": "第 {n} 页 · 点击加入导出，Shift+点击连选",
                       "en": "Page {n} · click to select, Shift+click for range"},
    # ---- 状态 / 进度 ----
    "summary_start": {"zh": "添加 PDF 后即可开始", "en": "Add PDF files to get started"},
    "reading_n": {"zh": "正在读取 {n} 个文件…", "en": "Reading {n} file(s)…"},
    "reading_n_more": {"zh": "正在读取 {n} 个文件…（其余文件已可用）",
                       "en": "Reading {n} file(s)… (other files ready)"},
    "selected_summary": {"zh": "已选 {n} 页（来自 {m} 个文件），将按点选顺序导出",
                         "en": "{n} page(s) selected (from {m} file(s)), exported in click order"},
    "all_pages_summary": {"zh": "未选择页面 · 将使用全部 {m} 个文件共 {n} 页",
                          "en": "No selection · all {n} page(s) from {m} file(s) will be used"},
    "busy_reading": {"zh": "正在读取文件", "en": "Reading file"},
    "busy_rendering": {"zh": "正在渲染缩略图", "en": "Rendering thumbnails"},
    "exporting_dots": {"zh": "正在导出…", "en": "Exporting…"},
    # ---- Toast 按钮 ----
    "open_folder": {"zh": "打开文件夹", "en": "Open folder"},
    "toast_each": {"zh": "✓  已生成 {n} 个单页 PDF", "en": "✓  {n} single-page PDF(s) created"},
    "toast_merge": {"zh": "✓  已合并 {n} 页 → {name}", "en": "✓  Merged {n} page(s) → {name}"},
    "toast_export": {"zh": "✓  已导出 {n} 页 → {name}", "en": "✓  Exported {n} page(s) → {name}"},
    # ---- 导出对话框 ----
    "export_one": {"zh": "导出为一个 PDF", "en": "Export as one PDF"},
    "export_one_tip": {"zh": "按点选顺序把选中页面（未选择时为全部页面）导出为一个 PDF",
                       "en": "Export selected pages in click order (all pages if none selected) as one PDF"},
    "export_each": {"zh": "每页单独导出", "en": "Export per page"},
    "export_each_tip": {"zh": "把选中页面（未选择时为全部页面）各自保存为单页 PDF",
                        "en": "Save each selected page (all pages if none selected) as a single-page PDF"},
    "export_one_title": {"zh": "导出为一个 PDF", "en": "Export as one PDF"},
    "export_each_title": {"zh": "选择保存位置与文件名前缀（将生成 名称_1.pdf、名称_2.pdf…）",
                          "en": "Choose folder and name prefix (creates name_1.pdf, name_2.pdf…)"},
    "export_merge_title": {"zh": "按文件顺序合并全部", "en": "Merge all files in order"},
    "default_export_name": {"zh": "导出结果.pdf", "en": "exported.pdf"},
    "default_merge_name": {"zh": "合并结果.pdf", "en": "merged.pdf"},
    "pdf_filter": {"zh": "PDF 文件 (*.pdf)", "en": "PDF files (*.pdf)"},
    "all_filter": {"zh": "所有文件 (*.*)", "en": "All files (*.*)"},
    "open_dlg_title": {"zh": "选择 PDF 文件", "en": "Select PDF files"},
    "no_overwrite": {"zh": "无法导出：输出文件不能覆盖正在使用的源 PDF，请换一个文件名。",
                     "en": "Cannot export: the output would overwrite a source PDF in use. Choose another name."},
    "no_overwrite_title": {"zh": "无法导出", "en": "Cannot export"},
    # ---- 消息框 ----
    "need_files": {"zh": "请先打开或拖入 PDF 文件。", "en": "Please open or drop PDF files first."},
    "tip": {"zh": "提示", "en": "Notice"},
    "cannot_read": {"zh": "无法读取 PDF", "en": "Cannot read PDF"},
    "export_failed": {"zh": "导出失败", "en": "Export failed"},
    "missing_pypdf": {"zh": "缺少组件：未找到 pypdf，无法导出。", "en": "Missing component: pypdf not found, cannot export."},
    "missing_pypdf_boot": {"zh": "未找到 pypdf，请使用构建脚本安装并打包。",
                           "en": "pypdf not found. Use the build script to install and package."},
    # ---- 后台进度/错误 ----
    "prog_pages": {"zh": "正在整理页面 {n}/{m}…", "en": "Processing pages {n}/{m}…"},
    "prog_writing": {"zh": "正在写入文件…", "en": "Writing file…"},
    "err_encrypted": {"zh": "该 PDF 已加密，需要密码才能打开", "en": "This PDF is encrypted and requires a password"},
    "err_no_pages": {"zh": "文件中没有页面", "en": "The file contains no pages"},
    "err_no_pypdf": {"zh": "未找到 pypdf，无法导出", "en": "pypdf not found, cannot export"},
    # ---- 关于 ----
    "about": {"zh": "关于", "en": "About"},
    "ok": {"zh": "确定", "en": "OK"},
    "version": {"zh": "版本", "en": "Version"},
    "license_line": {"zh": "开源许可：AGPL-3.0（含 PyMuPDF / Qt / pypdf）",
                     "en": "License: AGPL-3.0 (PyMuPDF / Qt / pypdf)"},
}


def app_title() -> str:
    return APP_NAME[LANG]

# ---------------------------------------------------------------------------
# 主题
# ---------------------------------------------------------------------------

THEMES = {
    "dark": {
        "window": "#111318", "sidebar": "#16191f", "surface": "#1d2028", "surface2": "#262a34",
        "hover": "#2b303b", "border": "#2e333e", "canvas": "#111318", "card": "#1d2028",
        "text": "#eceef3", "muted": "#8d94a5", "faint": "#5d6474",
        "accent": "#5b8cff", "accent_hover": "#7aa2ff", "accent_press": "#4775e6", "accent_text": "#ffffff",
        "accent_soft": "#2a3a63", "danger": "#ff7b7b", "danger_soft": "#3a2226",
        "page": "#f4f5f7", "skeleton": "#d9dce3", "scroll": "#3a404c", "scroll_hover": "#4b5262",
        "scrollbar": "#5d6472", "scrollbar_hover": "#6f7787",
        "pdf_tile": "#3a2329", "pdf_text": "#ff8a8a", "overlay": "#cc0b0d12",
    },
    "light": {
        "window": "#f3f4f7", "sidebar": "#ffffff", "surface": "#ffffff", "surface2": "#f0f2f6",
        "hover": "#eef1f6", "border": "#e2e5eb", "canvas": "#f3f4f7", "card": "#ffffff",
        "text": "#1c2030", "muted": "#6b7285", "faint": "#a3a9b7",
        "accent": "#3d6ef5", "accent_hover": "#5583ff", "accent_press": "#2f5cd8", "accent_text": "#ffffff",
        "accent_soft": "#d5e3fc", "danger": "#e5484d", "danger_soft": "#fdecec",
        "page": "#ffffff", "skeleton": "#e6e8ee", "scroll": "#cdd1da", "scroll_hover": "#b3b9c5",
        "scrollbar": "#868d9a", "scrollbar_hover": "#6d7584",
        "pdf_tile": "#fde8e8", "pdf_text": "#e5484d", "overlay": "#ccf3f4f7",
    },
}

ICONS = {
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "file": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
    "up": '<path d="M12 19V5M5 12l7-7 7 7"/>',
    "down": '<path d="M12 5v14M19 12l-7 7-7-7"/>',
    "trash": '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/>',
    "merge": '<path d="M8 3v5a4 4 0 0 0 4 4 4 4 0 0 1 4 4v5M16 3v5a4 4 0 0 1-4 4"/><path d="M13 18l3 3 3-3"/>',
    "split": '<rect x="3" y="4" width="7" height="16" rx="1.5"/><rect x="14" y="4" width="7" height="16" rx="1.5"/>',
    "export": '<path d="M12 3v12M7 8l5-5 5 5"/><path d="M5 15v4a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4"/>',
    "check_all": '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M8 12l3 3 5-6"/>',
    "clear": '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "moon": '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
    "auto": '<circle cx="12" cy="12" r="9"/><path d="M12 3v18" /><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>',
    "zoom_in": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3M11 8v6M8 11h6"/>',
    "zoom_out": '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3M8 11h6"/>',
    "upload": '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
}


def svg_pixmap(name: str, color: str, size: int = 18, dpr: float = 2.0, stroke: float = 2.0) -> QPixmap:
    body = ICONS[name].replace("currentColor", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
           f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.transparent)
    if QSvgRenderer is not None:
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        p = QPainter(pm)
        renderer.render(p)
        p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def svg_icon(name: str, color: str, size: int = 18) -> QIcon:
    return QIcon(svg_pixmap(name, color, size))


def app_icon_pixmap(size: int = 256) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64.0
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#3d6ef5"))
    p.drawRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 14 * s, 14 * s)
    # 两张叠放的纸
    p.setBrush(QColor("#a9c0ff"))
    p.drawRoundedRect(QRectF(20 * s, 12 * s, 28 * s, 36 * s), 4 * s, 4 * s)
    p.setBrush(QColor("#ffffff"))
    p.drawRoundedRect(QRectF(14 * s, 17 * s, 28 * s, 36 * s), 4 * s, 4 * s)
    p.setBrush(QColor("#3d6ef5"))
    for i, w in enumerate((18, 14, 18, 10)):
        p.drawRoundedRect(QRectF(19 * s, (25 + i * 6) * s, w * s, 2.6 * s), 1.3 * s, 1.3 * s)
    p.end()
    return pm


def build_qss(c: Dict[str, str]) -> str:
    return f"""
    QWidget {{ color: {c['text']}; font-size: 10pt; }}
    QMainWindow, #Central {{ background: {c['window']}; }}
    #Sidebar {{ background: {c['sidebar']}; border-right: 1px solid {c['border']}; }}
    #Workspace {{ background: {c['window']}; }}
    #ActionBar {{ background: {c['sidebar']}; border-top: 1px solid {c['border']}; }}
    #Header {{ background: transparent; }}
    #AppTitle {{ font-size: 13pt; font-weight: 600; }}
    #AppSub, #Muted {{ color: {c['muted']}; }}
    #SectionLabel {{ color: {c['muted']}; font-size: 9pt; font-weight: 600; letter-spacing: 1px; }}
    #PageTitle {{ font-size: 14pt; font-weight: 600; }}
    #Summary {{ color: {c['muted']}; }}
    #EmptyTitle {{ font-size: 16pt; font-weight: 600; }}
    #EmptySub {{ color: {c['muted']}; }}
    #DropZone {{ border: 2px dashed {c['border']}; border-radius: 18px; background: {c['surface']}; }}

    QPushButton {{
        background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border']};
        border-radius: 8px; padding: 7px 14px; font-weight: 500;
    }}
    QPushButton:hover {{ background: {c['hover']}; border-color: {c['scroll']}; }}
    QPushButton:pressed {{ background: {c['border']}; }}
    QPushButton:disabled {{ color: {c['faint']}; background: {c['surface2']}; border-color: {c['border']}; }}
    QPushButton[kind="primary"] {{
        background: {c['accent']}; color: {c['accent_text']}; border: 1px solid {c['accent']}; font-weight: 600;
    }}
    QPushButton[kind="primary"]:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
    QPushButton[kind="primary"]:pressed {{ background: {c['accent_press']}; }}
    QPushButton[kind="primary"]:disabled {{ background: {c['surface2']}; border-color: {c['border']}; color: {c['faint']}; }}
    QPushButton[kind="ghost"] {{ background: transparent; border: 1px solid transparent; color: {c['muted']}; padding: 6px 10px; }}
    QPushButton[kind="ghost"]:hover {{ background: {c['hover']}; color: {c['text']}; }}

    QToolButton {{ background: transparent; border: none; border-radius: 7px; padding: 5px; }}
    QToolButton:hover {{ background: {c['hover']}; }}
    QToolButton:pressed {{ background: {c['border']}; }}
    QToolButton:disabled {{ background: transparent; }}

    QListWidget#FileList {{ background: transparent; border: none; outline: none; }}
    QListView#PageGrid {{ background: {c['canvas']}; border: none; outline: none; }}

    QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {c['scrollbar']}; border-radius: 4px; min-height: 36px; margin: 0 2px; }}
    QScrollBar::handle:vertical:hover {{ background: {c['scrollbar_hover']}; }}
    QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: {c['scrollbar']}; border-radius: 4px; min-width: 36px; margin: 2px 0; }}
    QScrollBar::handle:horizontal:hover {{ background: {c['scrollbar_hover']}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

    QSlider::groove:horizontal {{ height: 4px; background: {c['border']}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {c['accent']}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ background: {c['accent']}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
    QSlider::handle:horizontal:hover {{ background: {c['accent_hover']}; }}

    QMenu {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 4px; }}
    QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {c['hover']}; }}
    QMenu::item:checked {{ color: {c['accent']}; font-weight: 600; }}
    QMenu::indicator {{ width: 0; }}

    QMessageBox {{ background: {c['surface']}; }}
    QMessageBox QLabel {{ color: {c['text']}; }}
    QToolTip {{ background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px 8px; border-radius: 6px; }}

    #Toast {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 10px; }}
    #Toast QLabel {{ background: transparent; }}
    #BusyChip {{ background: {c['surface2']}; color: {c['muted']}; border: 1px solid {c['border']}; border-radius: 13px; padding: 6px 10px; font-size: 9pt; }}
    #DropOverlay {{ background: {c['overlay']}; }}
    #DropCard {{ background: {c['surface']}; border: 2px dashed {c['accent']}; border-radius: 18px; }}
    """


def make_palette(c: Dict[str, str]) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(c["window"]))
    pal.setColor(QPalette.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.Base, QColor(c["surface"]))
    pal.setColor(QPalette.AlternateBase, QColor(c["surface2"]))
    pal.setColor(QPalette.Text, QColor(c["text"]))
    pal.setColor(QPalette.Button, QColor(c["surface2"]))
    pal.setColor(QPalette.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.Highlight, QColor(c["accent"]))
    pal.setColor(QPalette.HighlightedText, QColor(c["accent_text"]))
    pal.setColor(QPalette.ToolTipBase, QColor(c["surface2"]))
    pal.setColor(QPalette.ToolTipText, QColor(c["text"]))
    pal.setColor(QPalette.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.Link, QColor(c["accent"]))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(c["faint"]))
    return pal


def system_is_dark() -> bool:
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except Exception:
        pass
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            pass
    return False


def apply_native_titlebar(widget: QWidget, dark: bool, colors: Dict[str, str]):
    """Windows 10 1809+/11：设置深色标题栏；Windows 11 额外设置标题栏颜色。其他平台忽略。"""
    if not sys.platform.startswith("win"):
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1 if dark else 0)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+/Win11)，19 = 旧版 Win10
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))

        def colorref(hex_color):
            q = QColor(hex_color)
            return ctypes.c_int(q.red() | (q.green() << 8) | (q.blue() << 16))

        # 35 = DWMWA_CAPTION_COLOR, 36 = DWMWA_TEXT_COLOR（仅 Win11 生效，Win10 返回错误即忽略）
        cap = colorref(colors["sidebar"])
        txt = colorref(colors["text"])
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(txt), ctypes.sizeof(txt))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 数据
# ---------------------------------------------------------------------------

@dataclass
class PdfItem:
    path: str
    pages: int = 0
    page_ratio: float = 0.707
    selected: set = field(default_factory=set)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


# ---------------------------------------------------------------------------
# 后台任务（所有 PyMuPDF 操作都在同一个单线程池里执行，保证线程安全）
# ---------------------------------------------------------------------------

class WorkerBus(QObject):
    loaded = Signal(str, int, float, str)        # path, pages, ratio, error
    load_started = Signal(str)                   # path（排队开始读取）
    rendered = Signal(object, QImage)            # key, image
    render_active = Signal(bool)                 # 渲染任务开始/全部结束
    export_done = Signal(str, object)            # message / error, payload
    export_progress = Signal(str)


_doc_cache: "OrderedDict[str, object]" = OrderedDict()   # 只在渲染线程访问


def _get_doc(path):
    doc = _doc_cache.get(path)
    if doc is None:
        doc = fitz.open(path)
        _doc_cache[path] = doc
        while len(_doc_cache) > 4:
            _, old = _doc_cache.popitem(last=False)
            try:
                old.close()
            except Exception:
                pass
    else:
        _doc_cache.move_to_end(path)
    return doc


class LoadTask(QRunnable):
    def __init__(self, bus: WorkerBus, path: str):
        super().__init__()
        self.bus, self.path = bus, path

    def run(self):
        self.bus.load_started.emit(self.path)
        try:
            if fitz is not None:
                doc = fitz.open(self.path)
                try:
                    if doc.needs_pass:
                        raise RuntimeError(tr("err_encrypted"))
                    pages = doc.page_count
                    ratio = 0.707
                    if pages:
                        r = doc.load_page(0).rect
                        ratio = r.width / r.height if r.height else 0.707
                finally:
                    doc.close()
            else:
                reader = PdfReader(self.path)
                pages = len(reader.pages)
                box = reader.pages[0].mediabox if pages else None
                ratio = float(box.width) / float(box.height) if box and float(box.height) else 0.707
            if pages == 0:
                raise RuntimeError(tr("err_no_pages"))
            self.bus.loaded.emit(self.path, pages, ratio, "")
        except Exception as exc:
            self.bus.loaded.emit(self.path, 0, 0.707, str(exc) or exc.__class__.__name__)


class RenderTask(QRunnable):
    """渲染一页缩略图。每张之间小睡，避免占满 CPU 核；间隙里 UI/鼠标事件得以处理。"""

    def __init__(self, bus: WorkerBus, key, still_wanted, throttle_ms=12):
        super().__init__()
        self.bus, self.key, self.still_wanted = bus, key, still_wanted
        self.throttle_ms = throttle_ms

    def run(self):
        if self.still_wanted(self.key):
            path, page_no, width = self.key
            image = QImage()
            try:
                if fitz is not None:
                    page = _get_doc(path).load_page(page_no - 1)
                    zoom = width / max(1.0, page.rect.width)
                    zoom = min(zoom, 4.0)
                    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                    image = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
            except Exception:
                image = QImage()
            self.bus.rendered.emit(self.key, image)
        if self.throttle_ms:
            time.sleep(self.throttle_ms / 1000.0)   # 节流：让出 CPU，UI 永远有机会运行


class CloseDocsTask(QRunnable):
    def run(self):
        while _doc_cache:
            _, doc = _doc_cache.popitem()
            try:
                doc.close()
            except Exception:
                pass


class ExportTask(QRunnable):
    """mode: 'one' 导出为一个文件；'each' 按页分别导出；'merge' 合并全部。

    优先用 PyMuPDF 的 insert_pdf（C 层实现，导出期间释放 GIL，界面保持响应）；
    PyMuPDF 不可用时退回 pypdf（纯 Python，导出大文件会占住界面）。
    """

    def __init__(self, bus: WorkerBus, mode: str, jobs, target: str):
        super().__init__()
        self.bus, self.mode, self.jobs, self.target = bus, mode, jobs, target

    @staticmethod
    def _write_atomically(path, writer):
        """pypdf 路径：写 file 对象。pymupdf 路径另用 _save_atomically。"""
        temp = path + ".part"
        try:
            with open(temp, "wb") as f:
                writer.write(f)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass

    @staticmethod
    def _save_atomically(path, doc):
        """pymupdf 路径：save 到临时文件再替换（2.x 的 write(fileobj) 有参数绑定 bug，不走）。"""
        temp = path + ".part"
        try:
            doc.save(temp, garbage=3, deflate=True)
            doc.close()
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass
            try:
                doc.close()
            except Exception:
                pass

    def _emit_progress(self, done, total):
        if done % 5 == 0 or done == total:
            self.bus.export_progress.emit(tr("prog_pages").format(n=done, m=total))

    def _export_mupdf(self) -> bool:
        if fitz is None:
            return False
        if self.mode in ("one", "merge"):
            out = fitz.open()
            total = len(self.jobs)
            srcs = {}
            for i, (path, page) in enumerate(self.jobs, 1):
                src = srcs.get(path)
                if src is None:
                    src = srcs[path] = fitz.open(path)
                out.insert_pdf(src, from_page=page - 1, to_page=page - 1)
                self._emit_progress(i, total)
            self.bus.export_progress.emit(tr("prog_writing"))
            self._save_atomically(self.target, out)
            for src in srcs.values():
                src.close()
            self.bus.export_done.emit("", {"count": total, "path": self.target, "mode": self.mode})
            return True
        # each：逐页导出
        folder = os.path.dirname(self.target)
        base = os.path.splitext(os.path.basename(self.target))[0]
        sources = {os.path.normcase(os.path.abspath(p)) for p, _ in self.jobs}
        written = []
        total = len(self.jobs)
        srcs = {}
        for i, (path, page) in enumerate(self.jobs, 1):
            out_path = os.path.join(folder, f"{base}_{i}.pdf")
            suffix = 2
            while os.path.exists(out_path) or os.path.normcase(os.path.abspath(out_path)) in sources:
                out_path = os.path.join(folder, f"{base}_{i}_{suffix}.pdf")
                suffix += 1
            one = fitz.open()
            src = srcs.get(path)
            if src is None:
                src = srcs[path] = fitz.open(path)
            one.insert_pdf(src, from_page=page - 1, to_page=page - 1)
            self._save_atomically(out_path, one)
            written.append(out_path)
            self._emit_progress(i, total)
        for src in srcs.values():
            src.close()
        self.bus.export_done.emit("", {"count": len(written), "path": folder, "mode": "each"})
        return True

    def _export_pypdf(self):
        if PdfWriter is None:
            raise RuntimeError(tr("err_no_pypdf"))
        readers = {}

        def reader_for(path):
            if path not in readers:
                readers[path] = PdfReader(path)
            return readers[path]

        if self.mode in ("one", "merge"):
            writer = PdfWriter()
            total = len(self.jobs)
            for i, (path, page) in enumerate(self.jobs, 1):
                writer.add_page(reader_for(path).pages[page - 1])
                if i % 20 == 0:
                    self.bus.export_progress.emit(tr("prog_pages").format(n=i, m=total))
            self.bus.export_progress.emit(tr("prog_writing"))
            self._write_atomically(self.target, writer)
            self.bus.export_done.emit("", {"count": total, "path": self.target, "mode": self.mode})
        else:
            folder = os.path.dirname(self.target)
            base = os.path.splitext(os.path.basename(self.target))[0]
            sources = {os.path.normcase(os.path.abspath(p)) for p, _ in self.jobs}
            written = []
            total = len(self.jobs)
            for i, (path, page) in enumerate(self.jobs, 1):
                out = os.path.join(folder, f"{base}_{i}.pdf")
                suffix = 2
                while os.path.exists(out) or os.path.normcase(os.path.abspath(out)) in sources:
                    out = os.path.join(folder, f"{base}_{i}_{suffix}.pdf")
                    suffix += 1
                writer = PdfWriter()
                writer.add_page(reader_for(path).pages[page - 1])
                self._write_atomically(out, writer)
                written.append(out)
                self.bus.export_progress.emit(tr("prog_pages").format(n=i, m=total))
            self.bus.export_done.emit("", {"count": len(written), "path": folder, "mode": "each"})

    def run(self):
        try:
            if not self._export_mupdf():
                self._export_pypdf()
        except Exception as exc:
            self.bus.export_done.emit(str(exc) or exc.__class__.__name__, None)


# ---------------------------------------------------------------------------
# 缩略图缓存
# ---------------------------------------------------------------------------

class ThumbnailCache(QObject):
    ready = Signal(str, int)  # path, page

    def __init__(self, bus: WorkerBus, pool: QThreadPool, budget_mb: int = 320):
        super().__init__()
        self.bus, self.pool = bus, pool
        self.images: "OrderedDict[tuple, QImage]" = OrderedDict()
        self.bytes = 0
        self.budget = budget_mb * 1024 * 1024
        self.pending: set = set()
        self.failed: set = set()
        self.hold = False                       # 缩放/切文件期间暂停接收新渲染请求
        self._busy = False                      # 是否有渲染任务在跑（驱动进度胶囊）
        bus.rendered.connect(self._on_rendered)

    def get(self, path: str, page: int, width: int) -> Optional[QImage]:
        key = (path, page, width)
        img = self.images.get(key)
        if img is not None:
            self.images.move_to_end(key)
            return img
        if self.hold:
            # 缩放/切换过程中：直接用旧尺寸缓存即时缩放显示，不排新任务
            for (p, n, _w), other in reversed(self.images.items()):
                if p == path and n == page:
                    return other
            return None
        if key not in self.pending and key not in self.failed:
            self.pending.add(key)
            self._set_busy(True)
            self.pool.start(RenderTask(self.bus, key, self._wanted), 0)
        # 退而求其次：返回其他尺寸的已缓存图（缩放过程中避免闪白）
        for (p, n, _w), other in reversed(self.images.items()):
            if p == path and n == page:
                return other
        return None

    def _wanted(self, key) -> bool:
        return key in self.pending

    def drop_pending(self):
        """视口变化后放弃尚未开始的旧请求，可见页面会在重绘时重新请求。"""
        self.pending.clear()
        if not self._busy:
            return
        # 队列已空：本轮渲染结束（还有正在渲染中的任务时由 _on_rendered 收尾）
        # 无法区分「已排队的」和「正在跑的」，保守做法：短暂延迟后关闭指示
        if getattr(self, "_busy_timer", None) is None:
            t = QTimer(self, singleShot=True, interval=150)
            t.timeout.connect(lambda: (not self.pending and not self.hold) and self._set_busy(False))
            self._busy_timer = t
        self._busy_timer.start()

    def hold_requests(self, on: bool):
        """缩放拖动开始/结束调用：拖动中暂停接收渲染请求。"""
        self.hold = on
        if on:
            self.pending.clear()
        self.drop_pending()

    def _set_busy(self, busy: bool):
        if busy != self._busy:
            self._busy = busy
            self.bus.render_active.emit(busy)

    def _on_rendered(self, key, image: QImage):
        self.pending.discard(key)
        if image.isNull():
            self.failed.add(key)
        else:
            self.images[key] = image
            self.bytes += image.sizeInBytes()
            while self.bytes > self.budget and len(self.images) > 1:
                _, old = self.images.popitem(last=False)
                self.bytes -= old.sizeInBytes()
        if not self.pending and not self.hold:
            self._set_busy(False)
        self.ready.emit(key[0], key[1])

    def forget(self, path: Optional[str] = None):
        if path is None:
            self.images.clear()
            self.bytes = 0
            self.failed.clear()
            self.pending.clear()
            return
        for key in [k for k in self.images if k[0] == path]:
            self.bytes -= self.images.pop(key).sizeInBytes()
        self.failed = {k for k in self.failed if k[0] != path}
        self.pending = {k for k in self.pending if k[0] != path}


# ---------------------------------------------------------------------------
# 页面网格
# ---------------------------------------------------------------------------

class PageModel(QAbstractListModel):
    def __init__(self, win: "MainWindow" = None):
        super().__init__()
        self.win = win
        self.item: Optional[PdfItem] = None

    def set_item(self, item: Optional[PdfItem]):
        self.beginResetModel()
        self.item = item
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self.item is None else self.item.pages

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or self.item is None:
            return None
        if role == Qt.DisplayRole:
            return index.row() + 1
        if role == Qt.ToolTipRole:
            page = index.row() + 1
            order = self.win.selection_number(self.item.path, page)
            if order is not None:
                return tr("page_tip_selected").format(n=page, m=order)
            return tr("page_tip_plain").format(n=page)
        return None

    def refresh_rows(self, rows=None):
        if self.item is None or self.item.pages == 0:
            return
        if rows is None:
            self.dataChanged.emit(self.index(0), self.index(self.item.pages - 1))
        else:
            for r in rows:
                if 0 <= r < self.item.pages:
                    self.dataChanged.emit(self.index(r), self.index(r))


class PageDelegate(QStyledItemDelegate):
    LABEL_H = 30
    PAD = 10

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win

    def card_size(self) -> QSize:
        item = self.win.page_model.item
        ratio = max(0.4, min(2.0, item.page_ratio if item else 0.707))
        w = self.win.thumb_width
        img_h = int(w / ratio)
        return QSize(w + self.PAD * 2, img_h + self.PAD + self.LABEL_H)

    def sizeHint(self, option, index):
        return self.card_size()

    def paint(self, p: QPainter, option, index):
        c = self.win.colors
        item = self.win.page_model.item
        if item is None:
            return
        page_no = index.row() + 1
        order = self.win.selection_number(item.path, page_no)
        selected = order is not None
        hover = bool(option.state & QStyle.State_MouseOver)
        fast = self.win.zoom_live          # 缩放拖动中：省阴影、关平滑采样，保证跟手

        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        if not fast:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
        size = self.card_size()
        rect = QRect(option.rect.topLeft(), size)
        rect.moveCenter(option.rect.center())
        card = QRectF(rect).adjusted(1, 1, -1, -1)

        # 卡片
        if selected:
            p.setBrush(QColor(c["accent_soft"]))
            p.setPen(QPen(QColor(c["accent"]), 2))
        elif hover:
            p.setBrush(QColor(c["hover"]))
            p.setPen(QPen(QColor(c["border"]), 1))
        else:
            p.setBrush(Qt.NoBrush)
            p.setPen(Qt.NoPen)
        p.drawRoundedRect(card, 12, 12)

        # 页面图
        area = QRectF(rect.left() + self.PAD, rect.top() + self.PAD,
                      rect.width() - self.PAD * 2, rect.height() - self.PAD - self.LABEL_H)
        dpr = self.win.devicePixelRatioF()
        bucket = self.win.render_width(dpr)
        image = self.win.thumbs.get(item.path, page_no, bucket)
        if image is not None and not image.isNull():
            iw, ih = image.width(), image.height()
            scale = min(area.width() / iw, area.height() / ih)
            target = QRectF(0, 0, iw * scale, ih * scale)
        else:
            target = QRectF(0, 0, area.width(), area.height())
        target.moveCenter(area.center())

        # 阴影
        p.setPen(Qt.NoPen)
        if fast:
            p.setBrush(QColor(0, 0, 0, 20))
            p.drawRoundedRect(target.adjusted(-2, -1, 2, 3), 5, 5)
        else:
            for i, alpha in ((3, 18), (2, 26), (1, 36)):
                p.setBrush(QColor(0, 0, 0, alpha))
                p.drawRoundedRect(target.adjusted(-i, -i + 1, i, i + 1), 3 + i, 3 + i)
        path = QPainterPath()
        path.addRoundedRect(target, 3, 3)
        p.fillPath(path, QColor(c["page"]))
        if image is not None and not image.isNull():
            p.setClipPath(path)
            p.drawImage(target, image)
            p.setClipping(False)
        else:
            # 骨架屏
            p.setBrush(QColor(c["skeleton"]))
            x0, w0 = target.left() + target.width() * 0.12, target.width() * 0.76
            y = target.top() + target.height() * 0.12
            lh = max(3.0, target.height() * 0.025)
            p.drawRoundedRect(QRectF(x0, y, w0 * 0.55, lh * 1.6), 2, 2)
            y += lh * 4
            for frac in (1, 0.92, 0.97, 0.7, 0, 1, 0.85, 0.95, 0.6):
                if frac:
                    p.drawRoundedRect(QRectF(x0, y, w0 * frac, lh), 2, 2)
                y += lh * 2.4
                if y > target.bottom() - lh * 3:
                    break

        if selected:
            # 选中页整体罩一层淡蓝，让「这张纸已被选中」一眼可辨（边框+角标之外的第四重信号）
            p.fillPath(path, QColor(61, 110, 245, 42))

        # 页码
        label_rect = QRectF(rect.left(), area.bottom() + 2, rect.width(), self.LABEL_H - 2)
        f = QFont(option.font)
        f.setPointSizeF(9)
        f.setWeight(QFont.DemiBold if selected else QFont.Normal)
        p.setFont(f)
        p.setPen(QColor(c["accent"] if selected else c["muted"]))
        p.drawText(label_rect, Qt.AlignCenter, tr("page_label").format(n=page_no))

        # 选择序号
        if selected:
            text = str(order)
            fb = QFont(option.font)
            fb.setPointSizeF(9)
            fb.setBold(True)
            fm = QFontMetrics(fb)
            d = max(24, fm.horizontalAdvance(text) + 12)
            badge = QRectF(target.right() - d + 6, target.top() - 6, d, 24)
            p.setPen(QPen(QColor(c["card"]), 2))
            p.setBrush(QColor(c["accent"]))
            p.drawRoundedRect(badge, 12, 12)
            p.setFont(fb)
            p.setPen(QColor(c["accent_text"]))
            p.drawText(badge, Qt.AlignCenter, text)
        p.restore()


class PageGrid(QListView):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("PageGrid")
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(40)
        self.setSpacing(6)
        self.setAcceptDrops(False)
        self.setContentsMargins(0, 0, 0, 0)
        self.setViewportMargins(14, 10, 6, 10)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.win.zoom_slider.setValue(self.win.zoom_slider.value() + (20 if e.angleDelta().y() > 0 else -20))
            e.accept()
            return
        super().wheelEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        chip = getattr(self.win, "busy_chip", None)
        if chip is not None:
            chip.adjustSize()
            chip.move(self.width() - chip.width() - 22, 14)
            chip.raise_()


# ---------------------------------------------------------------------------
# 文件列表
# ---------------------------------------------------------------------------

class FileDelegate(QStyledItemDelegate):
    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win

    def sizeHint(self, option, index):
        return QSize(200, 58)

    def paint(self, p: QPainter, option, index):
        c = self.win.colors
        path = index.data(Qt.UserRole)
        loading = index.data(Qt.UserRole + 1) == "loading"
        item = None if loading else self.win.items.get(path)
        if item is None and not loading:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(8, 2, -8, -2)
        current = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        if current:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["accent_soft"]))
            p.drawRoundedRect(r, 10, 10)
        elif hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["hover"]))
            p.drawRoundedRect(r, 10, 10)

        tile = QRectF(r.left() + 10, r.center().y() - 17, 30, 34)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c["pdf_tile"]))
        p.drawRoundedRect(tile, 7, 7)
        f = QFont(option.font)
        f.setPointSizeF(7)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(c["pdf_text"]))
        p.drawText(tile, Qt.AlignCenter, "PDF")

        tx = tile.right() + 12
        tw = r.right() - tx - 10
        fn = QFont(option.font)
        fn.setWeight(QFont.DemiBold if current else QFont.Medium)
        p.setFont(fn)
        p.setPen(QColor(c["accent"] if current else c["text"]))
        name = QFontMetrics(fn).elidedText(os.path.basename(path) if loading else item.name,
                                           Qt.ElideMiddle, int(tw))
        p.drawText(QRectF(tx, r.top() + 8, tw, 22), Qt.AlignLeft | Qt.AlignVCenter, name)

        fs = QFont(option.font)
        fs.setPointSizeF(8.5)
        p.setFont(fs)
        p.setPen(QColor(c["muted"]))
        if loading:
            # 读取中：显示动态点
            dots = "." * (1 + (int(time.time() * 3) % 3))
            p.drawText(QRectF(tx, r.top() + 29, tw, 20), Qt.AlignLeft | Qt.AlignVCenter, tr("loading_dots") + dots)
        else:
            sub = tr("n_pages").format(n=item.pages)
            p.drawText(QRectF(tx, r.top() + 29, tw, 20), Qt.AlignLeft | Qt.AlignVCenter, sub)
            if item.selected:
                sx = tx + QFontMetrics(fs).horizontalAdvance(sub) + 8
                badge_text = tr("selected_n").format(n=len(item.selected))
                bw = QFontMetrics(fs).horizontalAdvance(badge_text) + 12
                br = QRectF(sx, r.top() + 31, bw, 17)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(c["accent"]))
                p.drawRoundedRect(br, 8.5, 8.5)
                p.setPen(QColor(c["accent_text"]))
                p.drawText(br, Qt.AlignCenter, badge_text)
        p.restore()


class FileList(QListWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("FileList")
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setDropIndicatorShown(True)

    # 外部文件拖入交给主窗口处理
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.ignore()
            return
        super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.ignore()
            return
        super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            e.ignore()
            return
        super().dropEvent(e)
        QTimer.singleShot(0, self.win.sync_order_from_list)


# ---------------------------------------------------------------------------
# 小组件
# ---------------------------------------------------------------------------

class LogoLabel(QLabel):
    """侧栏品牌图标：右键弹出「关于」小窗（无其他 UI 变化）。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)

    def contextMenuEvent(self, e):
        e.accept()
        win = self.window()
        if isinstance(win, MainWindow):
            win._show_about()


class Toast(QFrame):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("Toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 10, 10)
        lay.setSpacing(10)
        self.label = QLabel()
        self.button = QPushButton(tr("open_folder"))
        self.button.setProperty("kind", "ghost")
        self.button.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.label)
        lay.addWidget(self.button)
        self.timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.folder = None
        self.button.clicked.connect(self._open)
        shadow = QGraphicsDropShadowEffect(self, blurRadius=24, offset=QPoint(0, 4))
        shadow.setColor(QColor(0, 0, 0, 70))
        self.setGraphicsEffect(shadow)
        self.hide()

    def _open(self):
        if self.folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder))
        self.hide()

    def show_message(self, text: str, folder: Optional[str] = None, ms: int = 5000):
        self.label.setText(text)
        self.button.setText(tr("open_folder"))
        self.folder = folder
        self.button.setVisible(bool(folder))
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self.timer.start(ms)

    def reposition(self):
        par = self.parentWidget()
        self.move((par.width() - self.width()) // 2, par.height() - self.height() - 84)


class DropOverlay(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("DropOverlay")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 40, 40, 40)
        self.card = QFrame()
        self.card.setObjectName("DropCard")
        lay = QVBoxLayout(self.card)
        lay.setAlignment(Qt.AlignCenter)
        self.icon = QLabel(alignment=Qt.AlignCenter)
        self.title = QLabel(tr("drop_title"), alignment=Qt.AlignCenter)
        self.title.setObjectName("EmptyTitle")
        self.sub = QLabel(tr("drop_sub"), alignment=Qt.AlignCenter)
        self.sub.setObjectName("EmptySub")
        lay.addWidget(self.icon)
        lay.addSpacing(8)
        lay.addWidget(self.title)
        lay.addWidget(self.sub)
        outer.addWidget(self.card)
        self.hide()

    def retranslate(self):
        self.title.setText(tr("drop_title"))
        self.sub.setText(tr("drop_sub"))


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(app_title())
        self.setWindowIcon(QIcon(app_icon_pixmap()))
        self.resize(1240, 800)
        self.setMinimumSize(900, 580)
        self.setAcceptDrops(True)

        self.items: Dict[str, PdfItem] = {}
        self.order: List[str] = []
        self.current: Optional[str] = None
        self.history: List[Tuple[str, int]] = []  # 选择顺序
        self.history_index: Dict[Tuple[str, int], int] = {}
        self.loading: set = set()
        self.last_clicked: Optional[int] = None
        self.exporting = False
        self.thumb_width = 168
        self.zoom_live = False   # 缩放拖动中为 True：delegate 省略阴影/平滑采样
        self.busy_chip_key: Optional[str] = None
        self.theme_mode = "auto"  # auto / light / dark
        self.colors = THEMES["light"]
        self.themed_icons: List[Tuple[object, str, str, int]] = []

        self.bus = WorkerBus()
        self.render_pool = QThreadPool(self)
        self.render_pool.setMaxThreadCount(1)     # PyMuPDF 非线程安全：串行
        self.render_pool.setThreadPriority(QThread.LowPriority)  # 渲染再忙也让 UI 先吃 CPU
        self.export_pool = QThreadPool(self)
        self.export_pool.setMaxThreadCount(1)
        self.export_pool.setThreadPriority(QThread.LowPriority)
        self.thumbs = ThumbnailCache(self.bus, self.render_pool)
        self.thumbs.ready.connect(self._on_thumb_ready)
        self.bus.loaded.connect(self._on_loaded)
        self.bus.load_started.connect(self._on_load_started)
        self.bus.render_active.connect(self._on_render_active)
        self.bus.export_done.connect(self._on_export_done)
        self.bus.export_progress.connect(lambda t: self.summary.setText(t))
        self._zoom_settle = QTimer(self, singleShot=True, interval=180, timeout=self._on_zoom_settled)

        self._build_ui()
        self._build_shortcuts()
        self.apply_theme()
        self.apply_lang()   # 初始化语言：auto = 跟随系统（中文系统 zh，否则 en）
        try:
            QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _s: self.theme_mode == "auto" and self.apply_theme())
        except Exception:
            pass
        self.refresh_all()

    # ---------------- UI 构建 ----------------
    def _icon_button(self, name: str, tip: str, slot, color_key="muted", size=18) -> QToolButton:
        b = QToolButton()
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.setIconSize(QSize(size, size))
        b.clicked.connect(slot)
        self.themed_icons.append((b, name, color_key, size))
        return b

    def _button(self, text: str, icon: Optional[str], slot, kind: str = "", color_key="text") -> QPushButton:
        b = QPushButton(text)
        if kind:
            b.setProperty("kind", kind)
        b.setCursor(Qt.PointingHandCursor)
        b.setIconSize(QSize(17, 17))
        b.clicked.connect(slot)
        if icon:
            self.themed_icons.append((b, icon, "accent_text" if kind == "primary" else color_key, 17))
        return b

    def _build_ui(self):
        central = QWidget(objectName="Central")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 侧栏 ----
        side = QFrame(objectName="Sidebar")
        side.setFixedWidth(292)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(16, 18, 16, 14)
        sl.setSpacing(12)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = LogoLabel()
        pm = app_icon_pixmap(72)
        pm.setDevicePixelRatio(2)
        logo.setPixmap(pm)
        brand.addWidget(logo)
        tbox = QVBoxLayout()
        tbox.setSpacing(0)
        self.app_title_label = QLabel(app_title(), objectName="AppTitle")
        tbox.addWidget(self.app_title_label)
        brand.addLayout(tbox)
        brand.addStretch()
        sl.addLayout(brand)
        sl.addSpacing(4)

        self.open_btn = self._button(tr("open_pdf"), "plus", self.open_files, "primary")
        self.open_btn.setMinimumHeight(40)
        sl.addWidget(self.open_btn)

        head = QHBoxLayout()
        head.setContentsMargins(4, 6, 0, 0)
        self.files_label = QLabel(tr("files"), objectName="SectionLabel")
        head.addWidget(self.files_label)
        head.addStretch()
        self.up_btn = self._icon_button("up", tr("move_up"), lambda: self.move_current(-1))
        self.down_btn = self._icon_button("down", tr("move_down"), lambda: self.move_current(1))
        self.remove_btn = self._icon_button("trash", tr("remove_file"), self.remove_current)
        for b in (self.up_btn, self.down_btn, self.remove_btn):
            head.addWidget(b)
        sl.addLayout(head)

        self.file_list = FileList(self)
        self.file_list.setItemDelegate(FileDelegate(self))
        self.file_list.currentRowChanged.connect(self._on_file_row)
        self.file_list.customContextMenuRequested.connect(self._file_menu)
        sl.addWidget(self.file_list, 1)

        self.side_hint = QLabel(tr("side_hint"), objectName="Muted")
        self.side_hint.setWordWrap(True)
        sl.addWidget(self.side_hint)

        # 合并全部文件：放在文件列表正下方（按列表顺序合并所有已加载文件）
        self.merge_btn = self._button(tr("merge_all"), "merge", self.merge_all)
        self.merge_btn.setToolTip(tr("merge_all_tip"))
        self.merge_btn.setMinimumHeight(38)
        sl.addWidget(self.merge_btn)

        foot = QHBoxLayout()
        self.clear_btn = self._button(tr("clear_list"), "trash", self.clear_all, "ghost", "muted")
        foot.addWidget(self.clear_btn)
        foot.addStretch()
        # 语言切换按钮：中文界面显示「English」，英文界面显示「中文」，点击直接切换
        self.lang_mode = "auto"  # auto / zh / en（auto = 跟随系统；点击后锁定）
        self.lang_btn = QToolButton()
        self.lang_btn.setCursor(Qt.PointingHandCursor)
        self.lang_btn.setToolTip(tr("lang_toggle_tip"))
        self.lang_btn.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }"
                                    "QToolButton {{ padding: 5px 9px; font-weight: 600; color: {muted}; }}")
        self.lang_btn.clicked.connect(self.toggle_lang)
        foot.addWidget(self.lang_btn)
        self.theme_btn = QToolButton()
        self.theme_btn.setCursor(Qt.PointingHandCursor)
        self.theme_btn.setIconSize(QSize(18, 18))
        self.theme_btn.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.theme_btn)
        self.theme_actions = {}
        for mode, key in (("auto", "theme_auto"), ("light", "theme_light"), ("dark", "theme_dark")):
            act = menu.addAction(tr(key))
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, m=mode: self.set_theme_mode(m))
            self.theme_actions[mode] = act
        self.theme_btn.setMenu(menu)
        self.theme_btn.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        foot.addWidget(self.theme_btn)
        sl.addLayout(foot)
        root.addWidget(side)

        # ---- 工作区 ----
        work = QFrame(objectName="Workspace")
        wl = QVBoxLayout(work)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(0)

        header = QFrame(objectName="Header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(26, 18, 22, 10)
        hl.setSpacing(8)
        tl = QVBoxLayout()
        tl.setSpacing(2)
        self.page_title = QLabel(tr("pages"), objectName="PageTitle")
        self.page_sub = QLabel("", objectName="Muted")
        tl.addWidget(self.page_title)
        tl.addWidget(self.page_sub)
        hl.addLayout(tl, 1)
        self.select_all_btn = self._button(tr("select_all"), "check_all", self.select_all_current, "ghost", "muted")
        self.select_all_btn.setToolTip(tr("select_all_tip"))
        self.clear_sel_btn = self._button(tr("clear_sel"), "clear", self.clear_selection, "ghost", "muted")
        self.clear_sel_btn.setToolTip(tr("clear_sel_tip"))
        hl.addWidget(self.select_all_btn)
        hl.addWidget(self.clear_sel_btn)
        hl.addSpacing(10)
        self.zoom_out_btn = self._icon_button("zoom_out", tr("zoom_out"), lambda: self.zoom_slider.setValue(self.zoom_slider.value() - 30))
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(110, 340)
        self.zoom_slider.setValue(self.thumb_width)
        self.zoom_slider.setFixedWidth(110)
        self.zoom_slider.setCursor(Qt.PointingHandCursor)
        self.zoom_slider.valueChanged.connect(self._on_zoom)
        self.zoom_in_btn = self._icon_button("zoom_in", tr("zoom_in"), lambda: self.zoom_slider.setValue(self.zoom_slider.value() + 30))
        hl.addWidget(self.zoom_out_btn)
        hl.addWidget(self.zoom_slider)
        hl.addWidget(self.zoom_in_btn)
        wl.addWidget(header)

        self.stack = QStackedWidget()
        # 空状态
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(40, 20, 40, 40)
        zone = QFrame(objectName="DropZone")
        zl = QVBoxLayout(zone)
        zl.setAlignment(Qt.AlignCenter)
        zl.setSpacing(6)
        self.empty_icon = QLabel(alignment=Qt.AlignCenter)
        self.empty_title_lab = QLabel(tr("empty_title"), objectName="EmptyTitle", alignment=Qt.AlignCenter)
        self.empty_sub_lab = QLabel(tr("empty_sub"), objectName="EmptySub", alignment=Qt.AlignCenter)
        eb = self._button(tr("choose_pdf"), "folder", self.open_files, "primary")
        self.empty_btn = eb
        eb.setMinimumHeight(40)
        eb.setMinimumWidth(170)
        zl.addWidget(self.empty_icon)
        zl.addSpacing(8)
        zl.addWidget(self.empty_title_lab)
        zl.addWidget(self.empty_sub_lab)
        zl.addSpacing(16)
        zl.addWidget(eb, 0, Qt.AlignCenter)
        self.empty_tips_lab = QLabel(tr("empty_tips"), objectName="EmptySub", alignment=Qt.AlignCenter)
        zl.addSpacing(26)
        zl.addWidget(self.empty_tips_lab)
        el.addWidget(zone)
        self.stack.addWidget(empty)

        self.page_model = PageModel(self)
        self.grid = PageGrid(self)
        self.grid.setModel(self.page_model)
        self.grid.setItemDelegate(PageDelegate(self))
        self.grid.clicked.connect(self._on_page_clicked)
        self.grid.verticalScrollBar().valueChanged.connect(lambda _v: self.thumbs.drop_pending())
        self.stack.addWidget(self.grid)

        # 渲染/加载进度胶囊：浮在网格右上角，不参与布局与焦点
        self.busy_chip = QLabel("  " + tr("busy_rendering") + "…  ", objectName="BusyChip", parent=self.grid)
        self.busy_chip.setAlignment(Qt.AlignCenter)
        self.busy_chip.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.busy_chip.hide()
        self.busy_timer = QTimer(self, interval=400, timeout=self._animate_busy_chip)
        self.busy_dots = 0
        wl.addWidget(self.stack, 1)

        bar = QFrame(objectName="ActionBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(24, 12, 20, 12)
        bl.setSpacing(10)
        self.summary = QLabel("", objectName="Summary")
        bl.addWidget(self.summary, 1)
        self.each_btn = self._button(tr("export_each"), "split", self.export_each)
        self.each_btn.setToolTip(tr("export_each_tip"))
        self.one_btn = self._button(tr("export_one"), "export", self.export_selected, "primary")
        self.one_btn.setToolTip(tr("export_one_tip"))
        for b in (self.each_btn, self.one_btn):
            b.setMinimumHeight(38)
            bl.addWidget(b)
        wl.addWidget(bar)
        root.addWidget(work, 1)

        self.overlay = DropOverlay(central)
        self.toast = Toast(central)

    def _build_shortcuts(self):
        QShortcut(QKeySequence.Open, self, activated=self.open_files)
        QShortcut(QKeySequence.SelectAll, self, activated=self.select_all_current)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.clear_selection)
        QShortcut(QKeySequence.Save, self, activated=self.export_selected)
        QShortcut(QKeySequence(Qt.Key_Delete), self.file_list, activated=self.remove_current)

    # ---------------- 主题 ----------------
    def is_dark(self) -> bool:
        if self.theme_mode == "auto":
            return system_is_dark()
        return self.theme_mode == "dark"

    def set_theme_mode(self, mode: str):
        self.theme_mode = mode
        self.apply_theme()

    def apply_theme(self):
        dark = self.is_dark()
        self.colors = THEMES["dark" if dark else "light"]
        c = self.colors
        app = QApplication.instance()
        app.setPalette(make_palette(c))
        app.setStyleSheet(build_qss(c))
        for widget, name, key, size in self.themed_icons:
            widget.setIcon(svg_icon(name, c[key], size))
        self.theme_btn.setIcon(svg_icon({"auto": "auto", "light": "sun", "dark": "moon"}[self.theme_mode], c["muted"]))
        self.theme_btn.setToolTip(tr("theme") + ("：" if LANG == "zh" else ": ") + tr({"auto": "theme_auto", "light": "theme_light", "dark": "theme_dark"}[self.theme_mode]))
        for mode, act in self.theme_actions.items():
            act.setChecked(mode == self.theme_mode)
        self.empty_icon.setPixmap(svg_pixmap("upload", c["accent"], 56, self.devicePixelRatioF() or 2, 1.6))
        self.overlay.icon.setPixmap(svg_pixmap("upload", c["accent"], 56, self.devicePixelRatioF() or 2, 1.6))
        apply_native_titlebar(self, dark, c)
        self.grid.viewport().update()
        self.file_list.viewport().update()

    # ---------------- 语言 ----------------
    def toggle_lang(self):
        """点击切换：当前中文 → English；当前英文 → 中文。auto 状态下按当前生效语言切换。"""
        self.set_lang_mode("en" if LANG == "zh" else "zh")

    def set_lang_mode(self, mode: str):
        """mode: auto（跟随系统）/ zh / en。切换后全界面即时重译。"""
        self.lang_mode = mode
        self.apply_lang()

    def apply_lang(self):
        global LANG
        LANG = system_lang() if self.lang_mode == "auto" else self.lang_mode
        self.retranslate()
        # 空状态/网格等动态文本随 refresh_all 重算
        self.refresh_all()

    def retranslate(self):
        """把界面上的静态文本全部换成当前语言。"""
        self.setWindowTitle(app_title())
        self.app_title_label.setText(app_title())
        self.open_btn.setText(tr("open_pdf"))
        self.files_label.setText(tr("files"))
        self.up_btn.setToolTip(tr("move_up"))
        self.down_btn.setToolTip(tr("move_down"))
        self.remove_btn.setToolTip(tr("remove_file"))
        self.side_hint.setText(tr("side_hint"))
        self.merge_btn.setText(tr("merge_all"))
        self.merge_btn.setToolTip(tr("merge_all_tip"))
        self.clear_btn.setText(tr("clear_list"))
        self.select_all_btn.setText(tr("select_all"))
        self.select_all_btn.setToolTip(tr("select_all_tip"))
        self.clear_sel_btn.setText(tr("clear_sel"))
        self.clear_sel_btn.setToolTip(tr("clear_sel_tip"))
        self.zoom_in_btn.setToolTip(tr("zoom_in"))
        self.zoom_out_btn.setToolTip(tr("zoom_out"))
        self.each_btn.setText(tr("export_each"))
        self.each_btn.setToolTip(tr("export_each_tip"))
        self.one_btn.setText(tr("export_one"))
        self.one_btn.setToolTip(tr("export_one_tip"))
        # 语言切换按钮：显示目标语言的名字（中文界面显示 English，英文界面显示 中文）
        self.lang_btn.setText("English" if LANG == "zh" else "中文")
        self.lang_btn.setToolTip(tr("lang_toggle_tip"))
        self.overlay.retranslate()
        # 空状态面板
        self.empty_title_lab.setText(tr("empty_title"))
        self.empty_sub_lab.setText(tr("empty_sub"))
        self.empty_btn.setText(tr("choose_pdf"))
        self.empty_tips_lab.setText(tr("empty_tips"))
        # 进度胶囊当前文本重置
        if self.busy_chip.isVisible() and getattr(self, "busy_chip_key", None):
            self._set_busy_chip(self.busy_chip_key)

    def showEvent(self, e):
        super().showEvent(e)
        apply_native_titlebar(self, self.is_dark(), self.colors)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.overlay.setGeometry(self.centralWidget().rect())
        if self.toast.isVisible():
            self.toast.reposition()

    # ---------------- 关于 ----------------
    def _show_about(self):
        d = QDialog(self)
        d.setWindowTitle(tr("about"))
        d.setModal(True)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(28, 26, 28, 22)
        lay.setSpacing(10)
        icon_lab = QLabel(alignment=Qt.AlignCenter)
        pm = app_icon_pixmap(64)
        pm.setDevicePixelRatio(2)
        icon_lab.setPixmap(pm)
        title = QLabel(app_title(), alignment=Qt.AlignCenter, objectName="PageTitle")
        ver = QLabel(APP_VERSION[LANG], alignment=Qt.AlignCenter, objectName="Muted")
        credit = QLabel(APP_CREDIT, alignment=Qt.AlignCenter, objectName="Muted")
        lic = QLabel(APP_LICENSE[LANG], alignment=Qt.AlignCenter, objectName="Muted")
        src = QLabel(APP_SOURCE[LANG], alignment=Qt.AlignCenter, objectName="Muted")
        btn = QPushButton(tr("ok"))
        btn.setProperty("kind", "primary")
        btn.setMinimumHeight(34)
        btn.clicked.connect(d.accept)
        lay.addWidget(icon_lab)
        lay.addWidget(title)
        lay.addWidget(ver)
        lay.addWidget(credit)
        lay.addWidget(lic)
        lay.addWidget(src)
        lay.addSpacing(8)
        lay.addWidget(btn, 0, Qt.AlignCenter)
        d.exec()

    # ---------------- 拖放 ----------------
    @staticmethod
    def _pdf_urls(mime) -> List[str]:
        out = []
        for url in mime.urls():
            path = url.toLocalFile()
            if path and path.lower().endswith(".pdf"):
                out.append(path)
        return out

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self._pdf_urls(e.mimeData()):
            e.acceptProposedAction()
            self.overlay.setGeometry(self.centralWidget().rect())
            self.overlay.show()
            self.overlay.raise_()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.overlay.hide()

    def dropEvent(self, e):
        self.overlay.hide()
        paths = self._pdf_urls(e.mimeData())
        if paths:
            e.acceptProposedAction()
            self.add_files(paths)

    # ---------------- 文件 ----------------
    def open_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr("open_dlg_title"), "", tr("pdf_filter") + ";;" + tr("all_filter"))
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        added = 0
        for path in paths:
            path = os.path.abspath(path)
            if not (os.path.isfile(path) and path.lower().endswith(".pdf")):
                continue
            if path in self.items or path in self.loading:
                continue
            self.loading.add(path)
            # 立即在列表里放一行「读取中…」占位：用户马上看到文件被接收
            lw = QListWidgetItem()
            lw.setData(Qt.UserRole, path)
            lw.setData(Qt.UserRole + 1, "loading")
            lw.setToolTip(path)
            self.file_list.addItem(lw)
            if self.current is None:
                self.file_list.setCurrentRow(self.file_list.count() - 1)
            # 优先级 0：排在所有渲染任务（0）之前——插队用负值无法跨优先级，
            # QThreadPool 同优先级 FIFO，因此给 LoadTask 更高的优先级数值
            self.render_pool.start(LoadTask(self.bus, path), 5)
            added += 1
        if added:
            self._set_busy_chip("busy_reading")
            self.refresh_all()

    def _on_load_started(self, path: str):
        if path in self.loading:
            self._set_busy_chip("busy_reading")

    def _on_loaded(self, path, pages, ratio, error):
        if path not in self.loading:
            return  # 加载过程中被清空
        self.loading.discard(path)
        # 找到占位行并替换为正常条目
        for row in range(self.file_list.count()):
            it = self.file_list.item(row)
            if it is not None and it.data(Qt.UserRole) == path:
                it.setData(Qt.UserRole + 1, None)
                break
        if error:
            self.file_list.blockSignals(True)
            for row in range(self.file_list.count()):
                it = self.file_list.item(row)
                if it is not None and it.data(Qt.UserRole) == path:
                    self.file_list.takeItem(row)
                    break
            self.file_list.blockSignals(False)
            QMessageBox.warning(self, tr("cannot_read"), f"{os.path.basename(path)}\n\n{error}")
        else:
            self.items[path] = PdfItem(path, pages, ratio)
            self.order.append(path)
            # 加载完成时，若该行是当前选中行（占位期间已被选中），
            # currentRowChanged 不会再触发，需要手动装载页面模型
            if self.current == path:
                self.page_model.set_item(self.items[path])
                self.last_clicked = None
                self.thumbs.drop_pending()
                self.update_grid_size()
                self.grid.scrollToTop()
            elif self.current is None:
                row = -1
                for i in range(self.file_list.count()):
                    if self.file_list.item(i).data(Qt.UserRole) == path:
                        row = i
                        break
                if row >= 0:
                    self.file_list.setCurrentRow(row)
        # 读取完成。若此刻没有渲染任务在跑（例如加载失败或全部是占位骨架），
        # 关掉「正在读取」胶囊；渲染中的话 render_active 会自行接管。
        if not self.loading and not self.thumbs._busy:
            self._set_busy_chip(None)
        self.refresh_all()

    def sync_order_from_list(self):
        # 列表顺序 = 已加载文件的新顺序（读取中的行保持占位，不计入 order）
        self.order = [self.file_list.item(i).data(Qt.UserRole)
                      for i in range(self.file_list.count())
                      if self.file_list.item(i).data(Qt.UserRole) in self.items]
        row = self.order.index(self.current) if self.current in self.order else -1
        if row >= 0 and self.file_list.currentRow() != row:
            self.file_list.blockSignals(True)
            self.file_list.setCurrentRow(row)
            self.file_list.blockSignals(False)
        self.refresh_all()
        self.status_toast(tr("order_updated"))

    def _on_file_row(self, row: int):
        path = self.file_list.item(row).data(Qt.UserRole) if row >= 0 and self.file_list.item(row) else None
        if path == self.current:
            return
        self.current = path
        self.last_clicked = None
        self.thumbs.drop_pending()
        self.page_model.set_item(self.items.get(path) if path else None)
        self.update_grid_size()
        self.grid.scrollToTop()
        self.refresh_all()

    def move_current(self, delta: int):
        row = self.file_list.currentRow()
        new = row + delta
        if row < 0 or not (0 <= new < self.file_list.count()):
            return
        self.file_list.blockSignals(True)
        it = self.file_list.takeItem(row)
        self.file_list.insertItem(new, it)
        self.file_list.setCurrentRow(new)
        self.file_list.blockSignals(False)
        self.order = [self.file_list.item(i).data(Qt.UserRole)
                      for i in range(self.file_list.count())
                      if self.file_list.item(i).data(Qt.UserRole) in self.items]
        self.refresh_all()

    def remove_current(self):
        row = self.file_list.currentRow()
        if row < 0:
            return
        self.remove_path(self.file_list.item(row).data(Qt.UserRole))

    def remove_path(self, path: str):
        self.items.pop(path, None)
        if path in self.order:
            self.order.remove(path)
        self.loading.discard(path)
        self.history = [k for k in self.history if k[0] != path]
        self._reindex_history()
        self.thumbs.forget(path)
        self.render_pool.start(CloseDocsTask(), 5)
        self.file_list.blockSignals(True)
        for row in range(self.file_list.count()):
            if self.file_list.item(row).data(Qt.UserRole) == path:
                self.file_list.takeItem(row)
                break
        self.file_list.blockSignals(False)
        self.current = None
        if self.order:
            # 选第一个已完成加载的行
            for row in range(self.file_list.count()):
                p = self.file_list.item(row).data(Qt.UserRole)
                if p in self.items:
                    self.file_list.setCurrentRow(row)
                    break
            self._on_file_row(self.file_list.currentRow())
        else:
            self.file_list.setCurrentRow(-1)
            self.page_model.set_item(None)
        if not self.loading and not self.thumbs._busy:
            self._set_busy_chip(None)
        self.refresh_all()

    def clear_all(self):
        if not self.items and not self.loading:
            return
        self.items.clear()
        self.order.clear()
        self.loading.clear()
        self.history.clear()
        self.history_index.clear()
        self.current = None
        self.file_list.blockSignals(True)
        self.file_list.clear()
        self.file_list.blockSignals(False)
        self.page_model.set_item(None)
        self.thumbs.forget()
        self.render_pool.clear()
        self.render_pool.start(CloseDocsTask(), 5)
        self._set_busy_chip(None)
        self._zoom_settle.stop()
        self.refresh_all()

    def _file_menu(self, pos):
        it = self.file_list.itemAt(pos)
        if it is None:
            return
        path = it.data(Qt.UserRole)
        menu = QMenu(self)
        if path in self.items:
            menu.addAction(tr("menu_select_all"), lambda: self._select_all(path))
            menu.addAction(tr("menu_clear_file"), lambda: self._clear_file(path))
            menu.addSeparator()
        menu.addAction(tr("menu_open_folder"), lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path))))
        menu.addAction(tr("menu_remove"), lambda: self.remove_path(path))
        menu.exec(self.file_list.viewport().mapToGlobal(pos))

    # ---------------- 选择 ----------------
    def selection_number(self, path: str, page: int) -> Optional[int]:
        return self.history_index.get((path, page))

    def _reindex_history(self):
        self.history_index = {k: i for i, k in enumerate(self.history, 1)}

    def _on_page_clicked(self, index: QModelIndex):
        item = self.page_model.item
        if item is None:
            return
        page = index.row() + 1
        mods = QApplication.keyboardModifiers()
        if mods & Qt.ShiftModifier and self.last_clicked is not None:
            lo, hi = sorted((self.last_clicked, page))
            for n in range(lo, hi + 1):
                if n not in item.selected:
                    item.selected.add(n)
                    self.history.append((item.path, n))
        else:
            key = (item.path, page)
            if page in item.selected:
                item.selected.discard(page)
                self.history.remove(key)
            else:
                item.selected.add(page)
                self.history.append(key)
        self.last_clicked = page
        self._reindex_history()
        self.refresh_all()

    def _select_all(self, path: str):
        item = self.items.get(path)
        if not item:
            return
        for n in range(1, item.pages + 1):
            if n not in item.selected:
                item.selected.add(n)
                self.history.append((path, n))
        self._reindex_history()
        self.refresh_all()

    def _clear_file(self, path: str):
        item = self.items.get(path)
        if not item:
            return
        item.selected.clear()
        self.history = [k for k in self.history if k[0] != path]
        self._reindex_history()
        self.refresh_all()

    def select_all_current(self):
        if self.current:
            self._select_all(self.current)

    def clear_selection(self):
        for item in self.items.values():
            item.selected.clear()
        self.history.clear()
        self.history_index.clear()
        self.refresh_all()

    # ---------------- 缩略图 ----------------
    def render_width(self, dpr: float) -> int:
        px = self.thumb_width * max(1.0, dpr)
        return int((px + 63) // 64 * 64)

    def update_grid_size(self):
        size = self.grid.itemDelegate().card_size()
        self.grid.setGridSize(QSize(size.width() + 8, size.height() + 8))

    def _animate_busy_chip(self):
        self.busy_dots = (self.busy_dots + 1) % 4
        dots = "." * self.busy_dots
        base = tr(self.busy_chip_key) if self.busy_chip_key else ""
        self.busy_chip.setText(f"  {base}{dots}  " if dots else f"  {base}  ")
        self.busy_chip.adjustSize()

    def _set_busy_chip(self, key: Optional[str]):
        """key 为 TR 键；None 表示隐藏。存 key 以便语言切换时重译。"""
        if key:
            self.busy_chip_key = key
            text = tr(key)
            self.busy_chip.setText(f"  {text}…  ")
            self.busy_chip.adjustSize()
            self.busy_chip.move(self.grid.width() - self.busy_chip.width() - 22, 14)
            self.busy_chip.show()
            self.busy_chip.raise_()
            if not self.busy_timer.isActive():
                self.busy_dots = 0
                self.busy_timer.start()
        else:
            self.busy_chip_key = None
            self.busy_timer.stop()
            self.busy_chip.hide()

    def _on_render_active(self, active: bool):
        if self.exporting:
            return
        self._set_busy_chip("busy_rendering" if active else None)

    def _on_zoom(self, value: int):
        """缩放中只做快速重排与缓存图即时缩放；停手 180ms 后才按新尺寸渲染，避免拖动卡顿。"""
        self.thumb_width = value
        if not self._zoom_settle.isActive():
            self.thumbs.hold_requests(True)
        self.zoom_live = True          # delegate 走省资源绘制路径
        self._zoom_settle.start(180)
        self.update_grid_size()
        self.grid.viewport().update()

    def _on_zoom_settled(self):
        self.zoom_live = False
        self.thumbs.hold_requests(False)
        self.grid.viewport().update()   # 触发可见页按新宽度请求渲染；恢复正常绘制

    def _on_thumb_ready(self, path: str, page: int):
        if path == self.current:
            self.grid.update(self.page_model.index(page - 1))

    # ---------------- 刷新 ----------------
    def refresh_all(self):
        has_files = bool(self.order) or bool(self.loading)
        self.stack.setCurrentIndex(1 if has_files else 0)
        n_total = len(self.order) + len(self.loading)
        self.files_label.setText(tr("files_n").format(n=n_total) if has_files else tr("files"))
        row = self.file_list.currentRow()
        self.up_btn.setEnabled(row > 0)
        self.down_btn.setEnabled(0 <= row < self.file_list.count() - 1)
        self.remove_btn.setEnabled(row >= 0)
        self.clear_btn.setEnabled(has_files)
        self.side_hint.setVisible(n_total > 1)
        item = self.items.get(self.current) if self.current else None
        if item:
            self.page_title.setText(item.name)
            sel = len(item.selected)
            self.page_sub.setText((tr("pages_total_sel") if sel else tr("pages_total_tip")).format(n=item.pages, m=sel))
        elif self.current:
            self.page_title.setText(os.path.basename(self.current))
            self.page_sub.setText(tr("reading"))
        else:
            self.page_title.setText(tr("page_preview"))
            self.page_sub.setText(tr("no_files_yet"))
        for w in (self.select_all_btn, self.zoom_slider, self.zoom_in_btn, self.zoom_out_btn):
            w.setEnabled(item is not None)
        self.clear_sel_btn.setEnabled(bool(self.history))
        for b in (self.merge_btn, self.each_btn, self.one_btn):
            b.setEnabled(bool(self.order) and not self.exporting)
        self.merge_btn.setEnabled(len(self.order) > 1 and not self.exporting)
        self.refresh_summary()
        self.grid.viewport().update()
        self.file_list.viewport().update()

    def refresh_summary(self):
        if self.exporting:
            return
        if self.loading:
            if self.order:
                self.summary.setText(tr("reading_n_more").format(n=len(self.loading)))
            else:
                self.summary.setText(tr("reading_n").format(n=len(self.loading)))
            return
        if not self.order:
            self.summary.setText(tr("summary_start"))
            return
        if self.history:
            files = len({p for p, _ in self.history})
            self.summary.setText(tr("selected_summary").format(n=len(self.history), m=files))
        else:
            total = sum(i.pages for i in self.items.values())
            self.summary.setText(tr("all_pages_summary").format(m=len(self.order), n=total))

    def status_toast(self, text: str, folder: Optional[str] = None):
        self.toast.show_message(text, folder, 2500 if folder is None else 6000)

    # ---------------- 导出 ----------------
    def _jobs_for_selection(self) -> List[Tuple[str, int]]:
        if self.history:
            return list(self.history)
        return [(p, n) for p in self.order for n in range(1, self.items[p].pages + 1)]

    def _ask_save(self, title: str, default_name: str) -> Optional[str]:
        start = os.path.join(os.path.dirname(self.order[0]) if self.order else "", default_name)
        path, _ = QFileDialog.getSaveFileName(self, title, start, tr("pdf_filter"))
        if not path:
            return None
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        norm = os.path.normcase(os.path.abspath(path))
        if any(os.path.normcase(os.path.abspath(p)) == norm for p in self.order):
            QMessageBox.critical(self, tr("no_overwrite_title"), tr("no_overwrite"))
            return None
        return path

    def _start_export(self, mode: str, jobs, target: str):
        if PdfWriter is None:
            QMessageBox.critical(self, tr("tip"), tr("missing_pypdf"))
            return
        self.exporting = True
        self.summary.setText(tr("exporting_dots"))
        self.refresh_all()
        QApplication.setOverrideCursor(Qt.BusyCursor)
        self.export_pool.start(ExportTask(self.bus, mode, jobs, target))

    def _on_export_done(self, error: str, payload):
        QApplication.restoreOverrideCursor()
        self.exporting = False
        self.refresh_all()
        if error:
            QMessageBox.critical(self, tr("export_failed"), error)
            return
        count, path, mode = payload["count"], payload["path"], payload["mode"]
        if mode == "each":
            self.status_toast(tr("toast_each").format(n=count), path)
        elif mode == "merge":
            self.status_toast(tr("toast_merge").format(n=count, name=os.path.basename(path)), os.path.dirname(path))
        else:
            self.status_toast(tr("toast_export").format(n=count, name=os.path.basename(path)), os.path.dirname(path))

    def _guard(self) -> bool:
        if self.exporting:
            return False
        if not self.order:
            QMessageBox.information(self, tr("tip"), tr("need_files"))
            return False
        return True

    def export_selected(self):
        if not self._guard():
            return
        path = self._ask_save(tr("export_one_title"), tr("default_export_name"))
        if path:
            self._start_export("one", self._jobs_for_selection(), path)

    def export_each(self):
        if not self._guard():
            return
        path = self._ask_save(tr("export_each_title"), tr("default_export_name"))
        if path:
            self._start_export("each", self._jobs_for_selection(), path)

    def merge_all(self):
        if not self._guard():
            return
        path = self._ask_save(tr("export_merge_title"), tr("default_merge_name"))
        if path:
            jobs = [(p, n) for p in self.order for n in range(1, self.items[p].pages + 1)]
            self._start_export("merge", jobs, path)

    def closeEvent(self, e):
        self.render_pool.clear()
        self.render_pool.start(CloseDocsTask())
        self.render_pool.waitForDone(2000)
        self.export_pool.waitForDone(30000)
        super().closeEvent(e)


def main():
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PDFQuickEditor.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(app_title())
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC"])
    font.setPointSizeF(10)
    app.setFont(font)
    if PdfReader is None:
        QMessageBox.critical(None, tr("tip"), tr("missing_pypdf_boot"))
        return 1
    win = MainWindow()
    win.show()
    files = [a for a in sys.argv[1:] if a.lower().endswith(".pdf")]
    if files:
        win.add_files(files)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
