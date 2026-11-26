# 第三方组件声明

本项目（PDF页面编辑器）按 AGPL-3.0 开源，同时用到以下第三方组件。它们各自的许可证与版权方如下：

| 组件 | 用途 | 许可证 | 版权方 |
|---|---|---|---|
| [PyMuPDF](https://pymupdf.io)（含 MuPDF） | PDF 打开/解析/缩略图渲染/导出 | AGPL-3.0（另有商业授权） | Artifex Software, Ltd. |
| [PySide6](https://www.qt.io/qt-for-python/)（含 Qt 6） | 界面框架 | LGPL-3.0-only（另有 GPL / 商业授权） | The Qt Company |
| [pypdf](https://github.com/py-pdf/pypdf) | PDF 页面读写（导出后备实现） | BSD-3-Clause | py-pdf 开发者 |
| [PyInstaller](https://pyinstaller.org) | 打包为单文件 exe | GPL（附 bootloader 例外，允许任意许可的分发物） | PyInstaller 开发者 |

源码仓库与 `requirements.txt` 锁定的依赖版本共同构成对应源码。如需闭源商用 PyMuPDF，请联系 Artifex 获取商业授权。
