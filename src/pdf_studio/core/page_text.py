"""Use Qt's local fonts for both the editable text and the vector PDF output."""

import unicodedata
from pathlib import Path
from functools import lru_cache

import pymupdf as pdf
from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter, QPageLayout,
    QPageSize, QPdfWriter, QPen, QRawFont, QTextBlockFormat, QTextCharFormat, QTextCursor,
    QTextDocument,
)


@lru_cache(maxsize=1)
def _local_families():
    # Qt does not always discover user-installed Chinese fonts on macOS.
    roots = (Path.home() / "Library/Fonts", Path.home() / ".local/share/fonts")
    for root in roots:
        if root.is_dir():
            for path in root.iterdir():
                if path.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    QFontDatabase.addApplicationFont(str(path))
    return set(QFontDatabase.families())


FONT_CHOICES = {
    "系统字体": ("PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Arial Unicode MS"),
    "苹方": ("PingFang SC",),
    "宋体": ("Songti SC", "SimSun", "STSong", "Noto Serif CJK SC"),
    "黑体": ("Heiti SC", "SimHei", "Noto Sans CJK SC"),
    "等线": ("DengXian",),
    "仿宋": ("仿宋_GB2312", "FangSong", "STFangsong"),
    "楷体": ("楷体_GB2312", "KaiTi", "Kaiti SC", "STKaiti"),
    "Arial": ("Arial", "Liberation Sans"),
    "Times New Roman": ("Times New Roman", "Liberation Serif"),
}


def available_font_choices():
    families = _local_families()
    return [label for label, options in FONT_CHOICES.items()
            if label == "系统字体" or any(name in families for name in options)]


def page_text_font(family, fontsize, bold=False, italic=False, underline=False):
    if QGuiApplication.instance() is None:
        raise RuntimeError("文字排版需要在桌面程序中运行")
    families = _local_families()
    options = FONT_CHOICES.get(family)
    if options is None:
        raise ValueError("不支持所选字体")
    resolved = next((name for name in options if name in families), None)
    if resolved is None:
        if family != "系统字体":
            raise ValueError("本机尚未安装所选字体，请选择其他字体")
        resolved = QGuiApplication.font().family()
    font = QFont(resolved)
    font.setPointSizeF(float(fontsize))
    font.setBold(bool(bold))
    font.setItalic(bool(italic))
    font.setUnderline(bool(underline))
    return font


def _repair_cjk_unicode(document, source, font):
    # CoreText can map a CJK glyph to its Kangxi radical alias (文 -> ⽂).
    # Repair only aliases of characters actually present in the user's text.
    aliases = {}
    raw = QRawFont.fromFont(font)
    source_glyphs = {}
    for character in source:
        if 0x3400 <= ord(character) <= 0x9fff:
            glyphs = raw.glyphIndexesForString(character)
            if glyphs and glyphs[0]:
                source_glyphs[glyphs[0]] = character
    for codepoint in range(0x2E80, 0x2FD6):
        character = chr(codepoint)
        canonical = unicodedata.normalize("NFKC", character)
        if canonical == character:
            glyphs = raw.glyphIndexesForString(character)
            canonical = source_glyphs.get(glyphs[0], character) if glyphs else character
        if character not in source and canonical in source:
            aliases[character.encode("utf-16-be").hex().upper().encode()] = canonical.encode("utf-16-be").hex().upper().encode()
    for xref, *_ in document[0].get_fonts():
        kind, reference = document.xref_get_key(xref, "ToUnicode")
        if kind != "xref":
            continue
        target = int(reference.split()[0])
        stream = document.xref_stream(target)
        for old, new in aliases.items():
            stream = stream.replace(b"<" + old + b">", b"<" + new + b">")
        document.update_stream(target, stream)


def render_page_text(width, height, text, fontsize, family, color, bold, italic,
                     underline, align, border_width, border_color, fill_color):
    """Produce a searchable vector layer at PDF point dimensions; never rasterize."""
    if not str(text).strip():
        raise ValueError("请输入要插入的文字")
    if not 6 <= float(fontsize) <= 144:
        raise ValueError("字号需在 6 到 144 磅之间")
    if align not in (0, 1, 2):
        raise ValueError("文字对齐方式无效")
    if not 0 <= float(border_width) <= 12:
        raise ValueError("边框宽度需在 0 到 12 磅之间")
    for channels in (color, border_color, *([fill_color] if fill_color is not None else [])):
        if len(channels) != 3 or any(not 0 <= value <= 1 for value in channels):
            raise ValueError("文字颜色无效")
    if width < 12 or height < 12:
        raise ValueError("文本框太小，请扩大文本框")

    font = page_text_font(family, fontsize, bold, italic, underline)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setResolution(72)
    writer.setPageSize(QPageSize(QSizeF(width, height), QPageSize.Unit.Point))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
    document = QTextDocument()
    document.documentLayout().setPaintDevice(writer)
    document.setDefaultFont(font)
    document.setDocumentMargin(3 + float(border_width))
    document.setTextWidth(width)
    cursor = QTextCursor(document)
    char = QTextCharFormat()
    char.setFont(font)
    char.setForeground(QColor.fromRgbF(*color))
    block = QTextBlockFormat()
    block.setAlignment((Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignHCenter,
                        Qt.AlignmentFlag.AlignRight)[align])
    cursor.setBlockFormat(block)
    cursor.insertText(str(text), char)
    if document.size().height() > height + .01:
        raise ValueError("文字超出文本框，请扩大文本框或调小字号")

    painter = QPainter(writer)
    try:
        painter.setClipRect(QRectF(0, 0, width, height))
        if fill_color is not None:
            painter.fillRect(QRectF(0, 0, width, height), QColor.fromRgbF(*fill_color))
        if border_width:
            painter.setPen(QPen(QColor.fromRgbF(*border_color), border_width))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            inset = border_width / 2
            painter.drawRect(QRectF(inset, inset, width - border_width, height - border_width))
        document.drawContents(painter, QRectF(0, 0, width, height))
    finally:
        painter.end()
    # Destroy the writer before reading its finalized byte stream.
    del painter, document, writer
    layer = pdf.open(stream=bytes(buffer.data()), filetype="pdf")
    try:
        _repair_cjk_unicode(layer, str(text), font)
        return layer.tobytes(deflate=True)
    finally:
        layer.close()


def render_watermark_layer(width, height, text, fontsize, family, color,
                           opacity, angle, placement, center=None,
                           text_width=None):
    """Render one transparent, searchable vector watermark page layer."""
    if not str(text).strip():
        raise ValueError("请输入水印文字")
    if not 8 <= float(fontsize) <= 144:
        raise ValueError("水印字号需在 8 到 144 磅之间")
    if not 0.05 <= float(opacity) <= 1:
        raise ValueError("水印不透明度需在 5% 到 100% 之间")
    font = page_text_font(family, fontsize)
    width, height = float(width), float(height)
    if width < 20 or height < 20:
        raise ValueError("页面太小，无法添加水印")
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setResolution(72)
    writer.setPageSize(QPageSize(QSizeF(width, height), QPageSize.Unit.Point))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
    document = QTextDocument()
    document.documentLayout().setPaintDevice(writer)
    document.setDefaultFont(font)
    document.setDocumentMargin(0)
    text_width = min(width, float(text_width or width * .84))
    document.setTextWidth(text_width)
    cursor = QTextCursor(document)
    block = QTextBlockFormat()
    block.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    cursor.setBlockFormat(block)
    char = QTextCharFormat()
    char.setFont(font)
    char.setForeground(QColor.fromRgbF(*color, 1.0))
    cursor.insertText(str(text), char)
    text_height = document.size().height()
    if text_height > height * .66:
        raise ValueError("水印文字过多，请减少内容或字号")

    center_x, center_y = center or (
        width / 2, {"上方": .24, "居中": .5, "下方": .76}[placement] * height
    )
    painter = QPainter(writer)
    try:
        painter.setOpacity(float(opacity))
        painter.translate(center_x, center_y)
        painter.rotate(float(angle))
        painter.translate(-text_width / 2, -text_height / 2)
        document.drawContents(painter, QRectF(0, 0, text_width, text_height))
    finally:
        painter.end()
    del painter, document, writer
    layer = pdf.open(stream=bytes(buffer.data()), filetype="pdf")
    try:
        _repair_cjk_unicode(layer, str(text), font)
        return layer.tobytes(deflate=True)
    finally:
        layer.close()


def render_image_watermark_layer(width, height, image_data, opacity, angle,
                                 center, image_width, display_height=None):
    """Create a transparent PDF layer from a local bitmap at its aspect ratio."""
    image = QImage.fromData(image_data)
    if image.isNull():
        raise ValueError("无法读取水印图片，请重新选择 PNG、JPG、BMP 或 TIF 图片")
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setResolution(72)
    writer.setPageSize(QPageSize(QSizeF(width, height), QPageSize.Unit.Point))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
    target_width = float(image_width)
    target_height = target_width * image.height() / image.width()
    import math
    radians = math.radians(float(angle))
    box_width = abs(math.cos(radians)) * target_width + abs(math.sin(radians)) * target_height
    box_height = abs(math.sin(radians)) * target_width + abs(math.cos(radians)) * target_height
    fit = min(1, float(display_height or height) * .8 / max(1, target_height),
              2 * min(center[0], width - center[0]) / max(1, box_width),
              2 * min(center[1], height - center[1]) / max(1, box_height))
    target_width *= fit
    target_height *= fit
    painter = QPainter(writer)
    try:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(float(opacity))
        painter.translate(float(center[0]), float(center[1]))
        painter.rotate(float(angle))
        painter.drawImage(QRectF(-target_width / 2, -target_height / 2,
                                 target_width, target_height), image)
    finally:
        painter.end()
    del painter, writer
    return bytes(buffer.data())
