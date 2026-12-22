<div align="center">

# PDF Studio

**离线优先的桌面 PDF 阅读与编辑器**

在本机打开、阅读、批注、整理和保存 PDF，文档不会上传到云端。该项目全部为vibecoding，无代码审核

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52?logo=qt&logoColor=white)
![平台](https://img.shields.io/badge/平台-macOS%20优先-111111?logo=apple&logoColor=white)
![状态](https://img.shields.io/badge/状态-开发中-orange)

</div>

PDF Studio 是一个使用 Python、PySide6 和 PyMuPDF 构建的本地 PDF 工具。项目从 macOS 开始，界面和文档处理逻辑按跨平台方向设计。

## 功能一览

- 阅读 PDF：单页、双页、连续阅读、缩放、适合页面、适合宽度、夜间阅读和阅读位置恢复。
- 搜索文字：在现有 PDF 文字层中搜索，按页面查看命中并在结果间导航。
- 页面管理：插入、合并、排序、旋转、删除、提取、替换、裁剪、调整页面尺寸和拆分文档。
- 批注工具：高亮、区域高亮、下划线、删除线、便签、形状、直线、箭头、手绘和文字批注。
- 页面内容：插入文字、图片、签名外观、水印、页眉、页脚和页码。
- 文档处理：编辑部分文字和图片、填写 AcroForm 表单、压缩 PDF、提取嵌入图片、管理附件。
- 安全能力：密码保护、验证原密码后另存未加密副本、本地 PKCS#12 证书签名和签名验证。
- 大文档体验：缩略图和页面画布按需生成，批量操作显示进度并支持取消。
- 数据安全：本地恢复未保存文档，已签名 PDF 以只读方式打开。


## 快速开始

当前版本主要在 macOS 上开发和验证，需要 Conda 与 Python 3.11。也可以从 GitHub Actions 下载 macOS 应用包。克隆本仓库后，在仓库根目录执行：

```bash
cd pdf

conda env create -f environment.yml
conda activate pdf-studio
python -m pip install -e .
python -m pdf_studio
```

如果已经创建过 `pdf-studio` 环境，可以直接运行：

```bash
conda activate pdf-studio
python -m pdf_studio
```

## 当前状态

项目处于持续开发阶段。阅读、页面管理、批注、水印、页眉页脚、表单、压缩、附件和本地签名已有可运行实现；复杂文字排版、XFA 表单、跨阅读器兼容性以及 Linux 打包仍在完善。

完整的功能状态、限制和验收记录见[功能矩阵](docs/wps-feature-matrix.md)。

GitHub Actions 会生成 macOS `.app` 压缩包和 Windows x64 便携目录；目前还没有 `.dmg` 或 Windows 安装器。

## 截图说明

README 中的图片来自项目当前代码生成的界面截图，用于展示产品布局和交互方向。它们是 PDF Studio 自己的界面，不是 WPS PDF 或 PDFgear 的截图。

## 开发与测试

主要依赖：

- [PySide6](https://doc.qt.io/qtforpython-6/)：桌面界面
- [PyMuPDF](https://pymupdf.readthedocs.io/)：PDF 渲染、文字、批注和页面操作
- [pikepdf](https://pikepdf.readthedocs.io/)：PDF 结构处理
- [pyHanko](https://pyhanko.readthedocs.io/)：本地数字签名与验证

运行完整测试：

```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```




## 参与开发

欢迎提交 Issue 和改进建议。提交较大的功能改动前，请先说明使用场景、输入输出、撤销/重做行为和保存重开结果。

## 许可证

仓库当前尚未声明开源许可证。许可证明确前，请不要假定本项目可以按某种开源许可证使用、修改或再分发。

