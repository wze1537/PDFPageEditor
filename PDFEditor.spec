# -*- mode: python ; coding: utf-8 -*-
"""PDF 快速编辑器 — PyInstaller 打包配置（生成单文件 PDFEditor.exe）

用法（Windows，项目目录下）：
    pyinstaller --noconfirm --clean PDFEditor.spec
构建脚本 build_windows.cmd / build_windows.bat 会自动完成整个流程。
"""
import os

SPEC = SPECPATH  # spec 文件所在目录（PyInstaller 注入）

a = Analysis(
    [os.path.join(SPEC, 'app_qt.py')],
    pathex=[SPEC],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 旧版 Tk 界面（已移除）的依赖；Tk 相关模块一律不打包
        'tkinter', 'tkinterdnd2', 'PIL',
        # PyMuPDF 可选的机器学习/文档转 Markdown 功能的依赖。
        # 本程序只用 PyMuPDF 渲染缩略图，这些全部不需要；
        # 不排除的话 PyInstaller 静态扫描会把它们（数百 MB）打进 exe。
        'numpy', 'scipy', 'onnxruntime', 'pymupdf4llm',
        'networkx', 'yaml', 'protobuf', 'tabulate', 'psutil',
    ],
    noarchive=False,
    optimize=0,
)


def _dedup_mupdf(binaries):
    """去掉顶层的重复 mupdf 库。

    PyMuPDF 自带的 libmupdf/mupdf.dll 已随 pymupdf/ 包目录收集一份
    （_mupdf 通过 $ORIGIN RPATH / add_dll_directory 加载的就是这份），
    依赖分析又会把它复制到顶层一份。两份内容完全相同，删掉顶层的。
    若某平台只有顶层一份（pymupdf/ 内没有），则原样保留。
    """
    norm = [(dest.replace('\\', '/'), src, typ) for dest, src, typ in binaries]
    in_pkg = {dest.rsplit('/', 1)[-1] for dest, _, _ in norm if dest.startswith('pymupdf/')}
    return [e for e in norm if '/' in e[0] or e[0].rsplit('/', 1)[-1] not in in_pkg]


a.binaries = _dedup_mupdf(a.binaries)

# pymupdf 2.x 顺带收集的两种数据文件，运行期完全用不到：
#   pymupdf/layout/resources/…  ONNX 版面/表格识别模型（约 50MB）
#   pymupdf/mupdf-devel/…       MuPDF C 开发头文件（约 3MB）
a.datas = [
    e for e in a.datas
    if not (e[0].replace('\\', '/').startswith('pymupdf/layout/resources')
            or e[0].replace('\\', '/').startswith('pymupdf/mupdf-devel'))
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PDFEditor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX 压缩会显著拖慢单文件启动，且易触发杀毒软件误报
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(SPEC, 'icon.ico')],
)
