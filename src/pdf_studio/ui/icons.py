"""Consistent scalable line icons, independent of platform glyph fonts."""
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPicture, QPixmap


ICON_NAMES = {
    "新建 PDF": "new_pdf", "打开": "open", "保存": "save", "打印": "print", "撤销": "undo", "重做": "redo",
    "打开文件": "open", "播放": "play", "夜间阅读": "moon", "阅读模式": "moon", "适合页面": "fit",
    "适合宽度": "fit_width", "实际大小": "actual_size",
    "旋转文档": "rotate", "单页": "single", "双页": "double", "连续阅读": "continuous",
    "压缩": "compress", "文档加密": "lock", "移除密码": "lock",
    "页面": "insert_page", "导入页面": "import",
    "插入空白页": "insert_page", "添加页码": "number", "页眉页脚": "header_footer", "水印": "watermark",
    "文字": "text", "插入文字": "text", "图片": "image", "插入图片": "image", "签名": "signature",
    "随意画": "ink", "文字批注": "text_box", "更多批注": "comment", "编辑内容": "edit",
    "涂黑": "erase", "形状": "shape", "裁剪页面": "crop", "分割页面": "split_page",
    "合并文档": "merge", "拆分文档": "split", "删除页面": "delete", "提取页面": "extract",
    "替换页面": "replace", "页面大小": "fit", "左旋转": "rotate_left", "右旋转": "rotate_right", "高亮文本": "highlight",
    "区域高亮": "area", "矩形框": "rectangle", "椭圆": "ellipse", "直线": "line", "箭头": "arrow",
    "注解": "note", "下划线": "underline", "删除线": "strike", "批注管理": "comment",
    "隐藏批注": "hide", "数字签名": "signature", "验证签名": "verify", "密码保护": "lock",
    "插入符": "caret", "替换符": "replace", "批注样式": "edit", "批注显示": "visibility",
    "填写表单": "form", "点击表单": "clickform", "查找文本": "search", "提取文本": "text_extract",
    "提取图片": "extract", "本地朗读": "play", "停止朗读": "stop",
    "全屏": "fullscreen", "文档属性": "info", "书签": "bookmark", "缩略图": "pages",
    "搜索": "search", "批注": "note", "附件": "attachment",
    "手型": "hand", "选择": "select",
}


@lru_cache(maxsize=1)
def application_icon():
    """Return the packaged PDF Studio application icon."""
    return QIcon(str(Path(__file__).with_name("assets") / "app-icon.svg"))

class LineIconEngine(QIconEngine):
    def __init__(self, picture):
        super().__init__()
        self.picture = picture

    def clone(self):
        return LineIconEngine(self.picture)

    def paint(self, painter, rect, mode, state):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if mode == QIcon.Mode.Disabled:
            painter.setOpacity(.35)
        extent = min(rect.width(), rect.height())
        painter.translate(rect.center().x() - extent / 2, rect.center().y() - extent / 2)
        painter.scale(extent / 44, extent / 44)
        painter.drawPicture(0, 0, self.picture)
        painter.restore()

    def pixmap(self, size, mode, state):
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, pixmap.rect(), mode, state)
        painter.end()
        return pixmap

    def scaledPixmap(self, size, mode, state, scale):
        pixmap = self.pixmap(QSize(round(size.width() * scale), round(size.height() * scale)), mode, state)
        pixmap.setDevicePixelRatio(scale)
        return pixmap


@lru_cache(maxsize=128)
def line_icon(name):
    key = ICON_NAMES.get(name, name)
    picture = QPicture()
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor("#526074")
    painter.setPen(QPen(color, 2.1, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    def line(*points):
        if len(points) == 1:
            points = points[0]
        path = QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        painter.drawPath(path)

    def page():
        line((13, 6), (27, 6), (33, 12), (33, 37), (13, 37), (13, 6))
        line((27, 6), (27, 12), (33, 12))

    def arrow(points):
        line(*points)

    if key == "hand":
        path = QPainterPath()
        path.moveTo(12, 24); path.lineTo(12, 13)
        path.cubicTo(12, 9, 17, 9, 17, 13); path.lineTo(17, 22)
        path.lineTo(17, 7); path.cubicTo(17, 3, 22, 3, 22, 7); path.lineTo(22, 21)
        path.lineTo(22, 10); path.cubicTo(22, 6, 27, 6, 27, 10); path.lineTo(27, 22)
        path.lineTo(27, 14); path.cubicTo(27, 10, 32, 10, 32, 14); path.lineTo(32, 27)
        path.cubicTo(32, 38, 20, 41, 15, 35); path.lineTo(7, 26)
        path.cubicTo(4, 22, 8, 19, 12, 24); painter.drawPath(path)
    elif key == "select":
        line([(9, 5), (35, 22), (24, 24), (30, 36), (24, 39), (18, 27), (10, 35), (9, 5)])
    elif key == "open":
        line([(6, 15), (6, 9), (18, 9), (22, 14), (37, 14), (37, 20)])
        line([(6, 15), (6, 35), (34, 35), (39, 19), (12, 19), (6, 35)])
    elif key == "new_pdf":
        page()
        line([(34, 29), (42, 29)])
        line([(38, 25), (38, 33)])
    elif key == "import":
        page()
        arrow([(5, 24), (22, 24)])
        arrow([(17, 19), (22, 24), (17, 29)])
    elif key == "save":
        line([(9, 7), (32, 7), (36, 11), (36, 36), (8, 36), (8, 7)])
        line([(14, 7), (14, 18), (29, 18), (29, 7)])
        painter.drawRoundedRect(QRectF(14, 24, 16, 12), 1.5, 1.5)
    elif key == "print":
        painter.drawRoundedRect(QRectF(13, 5, 19, 11), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(7, 15, 32, 17), 3, 3)
        line([(13, 27), (13, 38), (33, 38), (33, 27)])
        line([(13, 7), (29, 7)])
    elif key in ("undo", "redo"):
        if key == "undo":
            line([(17, 13), (9, 20), (17, 27)])
            line([(10, 20), (24, 20), (33, 28), (33, 35)])
        else:
            line([(27, 13), (35, 20), (27, 27)])
            line([(34, 20), (20, 20), (11, 28), (11, 35)])
    elif key == "play":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        path = QPainterPath()
        path.moveTo(14, 8); path.lineTo(35, 22); path.lineTo(14, 36); path.closeSubpath()
        painter.drawPath(path)
    elif key == "moon":
        painter.drawArc(QRectF(8, 7, 29, 29), 35 * 16, 265 * 16)
        line([(28, 8), (25, 14), (25, 21), (29, 28), (36, 32)])
    elif key in ("single", "double", "continuous", "pages", "insert_page"):
        if key == "single":
            painter.drawRoundedRect(QRectF(12, 5, 21, 34), 2, 2)
        elif key == "double":
            painter.drawRoundedRect(QRectF(5, 8, 15, 29), 1.5, 1.5)
            painter.drawRoundedRect(QRectF(24, 8, 15, 29), 1.5, 1.5)
        elif key == "continuous":
            for y in (4, 17, 30): painter.drawRoundedRect(QRectF(11, y, 23, 10), 1.5, 1.5)
        elif key == "pages":
            for x, y in ((8, 5), (21, 5), (8, 22), (21, 22)):
                painter.drawRoundedRect(QRectF(x, y, 12, 15), 1.3, 1.3)
        else:
            page()
            line([(34, 27), (40, 27)])
            line([(37, 24), (37, 30)])
    elif key == "fit":
        painter.drawRoundedRect(QRectF(14, 10, 16, 24), 1, 1)
        line([(6, 13), (6, 5), (14, 5)])
        line([(30, 5), (38, 5), (38, 13)])
        line([(6, 31), (6, 39), (14, 39)])
        line([(30, 39), (38, 39), (38, 31)])
    elif key == "fit_width":
        painter.drawRoundedRect(QRectF(15, 8, 14, 28), 1, 1)
        line([(4, 22), (13, 22)]); line([(9, 18), (13, 22), (9, 26)])
        line([(40, 22), (31, 22)]); line([(35, 18), (31, 22), (35, 26)])
    elif key == "actual_size":
        page()
        painter.setFont(QFont("Arial", 10, QFont.Weight.DemiBold))
        painter.drawText(QRectF(10, 16, 27, 15), Qt.AlignmentFlag.AlignCenter, "1:1")
    elif key in ("rotate", "rotate_left", "rotate_right"):
        painter.drawRoundedRect(QRectF(16, 15, 13, 20), 1, 1)
        if key == "rotate_left":
            painter.drawArc(QRectF(7, 5, 30, 30), 0, 240 * 16)
            line([(12, 5), (9, 13), (18, 13)])
        else:
            painter.drawArc(QRectF(7, 5, 30, 30), 180 * 16, -240 * 16)
            line([(32, 5), (35, 13), (26, 13)])
    elif key in ("text", "number", "header_footer", "watermark", "text_extract"):
        page()
        if key == "text":
            painter.setFont(QFont("Arial", 23, QFont.Weight.Medium)); painter.drawText(QRectF(13, 10, 20, 26), Qt.AlignmentFlag.AlignCenter, "T")
        elif key == "number":
            painter.setFont(QFont("Arial", 16, QFont.Weight.DemiBold)); painter.drawText(QRectF(13, 11, 20, 24), Qt.AlignmentFlag.AlignCenter, "#")
        elif key == "header_footer":
            line([(17, 13), (29, 13)]); line([(17, 19), (29, 19)]); line([(17, 31), (29, 31)])
        elif key == "watermark":
            line([(16, 30), (29, 17)]); line([(18, 32), (31, 19)])
        else:
            painter.drawEllipse(QRectF(19, 12, 11, 11)); line([(21, 23), (17, 28), (23, 27), (29, 32)])
    elif key == "attachment":
        path = QPainterPath()
        path.moveTo(17, 13); path.lineTo(17, 29)
        path.cubicTo(17, 36, 26, 36, 26, 29); path.lineTo(26, 10)
        path.cubicTo(26, 1, 12, 1, 12, 10); path.lineTo(12, 30)
        path.cubicTo(12, 42, 32, 42, 32, 30); path.lineTo(32, 14)
        painter.drawPath(path)
    elif key in ("image", "signature"):
        page() if key != "image" else painter.drawRoundedRect(QRectF(6, 7, 32, 30), 2, 2)
        painter.drawEllipse(QRectF(12, 12, 7, 7))
        line([(9, 32), (18, 23), (24, 28), (29, 20), (36, 32)])
        if key == "signature": line([(25, 9), (36, 20), (22, 34), (18, 35), (20, 30), (34, 16)])
        if key == "attachment": line([(26, 8), (36, 18), (26, 28)])
    elif key == "text_box":
        painter.drawRoundedRect(QRectF(6, 8, 32, 28), 2, 2)
        line([(15, 15), (29, 15)]); line([(22, 15), (22, 29)])
        line([(17, 29), (27, 29)])
    elif key in ("note", "comment"):
        painter.drawRoundedRect(QRectF(6, 8, 32, 25), 4, 4)
        line([(14, 33), (10, 39), (23, 33)])
        line([(13, 16), (31, 16)]); line([(13, 22), (28, 22)])
        if key == "comment": painter.drawEllipse(QRectF(28, 26, 10, 10))
    elif key in ("erase", "crop", "edit", "replace"):
        page()
        if key == "erase":
            line([(17, 28), (28, 17), (37, 26), (26, 37), (17, 28)])
            line([(22, 33), (32, 23)])
        elif key == "crop":
            line([(24, 5), (24, 26), (40, 26)])
            line([(9, 17), (9, 38), (29, 38)])
        else:
            line([(23, 31), (36, 18), (30, 12), (17, 25), (15, 34), (23, 31)])
            if key == "replace": line([(5, 15), (11, 15), (11, 21)])
    elif key in ("shape", "rectangle", "ellipse", "line", "arrow", "underline", "strike", "area", "highlight", "ink"):
        if key == "ellipse": painter.drawEllipse(QRectF(7, 9, 30, 26))
        elif key in ("line", "arrow"):
            line([(8, 33), (35, 9)])
            if key == "arrow": line([(25, 9), (35, 9), (35, 19)])
        elif key in ("underline", "strike"):
            painter.setFont(QFont("Arial", 22, QFont.Weight.Medium)); painter.drawText(QRectF(8, 4, 30, 26), Qt.AlignmentFlag.AlignCenter, "A")
            line([(8, 34 if key == "underline" else 22), (36, 34 if key == "underline" else 22)])
        elif key in ("highlight", "area"):
            painter.drawRoundedRect(QRectF(7, 9, 30, 25), 2, 2)
            for y in (15, 21, 27): line([(12, y), (32, y)])
            if key == "highlight": line([(9, 36), (35, 36)])
        elif key == "ink":
            line([(6, 31), (12, 19), (18, 24), (25, 10), (30, 20), (38, 8)])
        else: painter.drawRect(QRectF(8, 8, 28, 28))
    elif key in ("split", "split_page", "merge"):
        page()
        if key in ("split", "split_page"): line([(23, 8), (23, 35)])
        else: line([(8, 20), (22, 20), (22, 12), (34, 12)]); line([(8, 27), (22, 27), (22, 34), (34, 34)])
    elif key in ("search_previous", "search_next"):
        painter.setPen(QPen(color, 2.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if key == "search_previous":
            line([(32, 8), (12, 22), (32, 36)])
        else:
            line([(12, 8), (32, 22), (12, 36)])
    elif key in ("delete", "extract", "verify", "form", "clickform", "hide", "visibility", "caret", "bookmark", "info", "lock", "compress", "search", "fullscreen", "plus", "minus", "first", "last", "previous", "next", "stop"):
        if key in ("first", "last", "previous", "next"):
            direction = -1 if key in ("first", "previous") else 1
            if key in ("first", "last"): line([(18 if direction < 0 else 26, 10), (18 if direction < 0 else 26, 34)])
            x = 28 if direction < 0 else 16
            line([(x - direction * 5, 10), (x + direction * 7, 22), (x - direction * 5, 34)])
        elif key in ("plus", "minus"):
            line([(9, 22), (35, 22)])
            if key == "plus": line([(22, 9), (22, 35)])
        elif key == "delete":
            line([(12, 12), (33, 12)]); line([(16, 12), (17, 36), (30, 36), (31, 12)]); line([(19, 7), (27, 7)])
        elif key == "extract":
            page(); line([(23, 35), (23, 23), (18, 28)]); line([(23, 23), (28, 28)])
        elif key == "verify":
            painter.drawEllipse(QRectF(7, 7, 30, 30)); line([(14, 22), (20, 28), (31, 15)])
        elif key in ("form", "clickform"):
            painter.drawRoundedRect(QRectF(7, 7, 30, 30), 2, 2)
            for y in (15, 23, 31):
                painter.drawRect(QRectF(12, y-2, 4, 4)); line([(20, y), (32, y)])
        elif key == "hide":
            line([(5, 22), (12, 14), (22, 10), (32, 14), (39, 22), (32, 30), (22, 34), (12, 30), (5, 22)])
            painter.drawEllipse(QRectF(17, 17, 10, 10)); line([(8, 36), (36, 8)])
        elif key == "bookmark":
            line([(12, 6), (32, 6), (32, 38), (22, 31), (12, 38), (12, 6)])
        elif key == "info":
            painter.drawEllipse(QRectF(7, 7, 30, 30)); painter.setFont(QFont("Arial", 23, QFont.Weight.DemiBold)); painter.drawText(QRectF(7, 5, 30, 32), Qt.AlignmentFlag.AlignCenter, "i")
        elif key == "lock":
            painter.drawRoundedRect(QRectF(8, 19, 28, 19), 3, 3); painter.drawArc(QRectF(14, 6, 16, 25), 0, 180 * 16)
        elif key == "compress":
            line([(6, 15), (15, 15), (15, 6)]); line([(38, 15), (29, 15), (29, 6)])
            line([(6, 29), (15, 29), (15, 38)]); line([(38, 29), (29, 29), (29, 38)])
        elif key == "search":
            painter.drawEllipse(QRectF(7, 6, 23, 23)); line([(26, 26), (37, 37)])
        elif key == "stop":
            painter.drawRoundedRect(QRectF(9, 9, 26, 26), 4, 4)
        elif key == "visibility":
            line([(5, 22), (12, 14), (22, 10), (32, 14), (39, 22),
                  (32, 30), (22, 34), (12, 30), (5, 22)])
            painter.drawEllipse(QRectF(17, 17, 10, 10))
        elif key == "caret":
            line([(11, 17), (22, 8), (33, 17)])
            line([(22, 9), (22, 34)])
            line([(11, 35), (33, 35)])
        else:
            line([(6, 16), (6, 7), (16, 7)]); line([(28, 7), (38, 7), (38, 17)])
            line([(6, 28), (6, 38), (16, 38)]); line([(28, 38), (38, 38), (38, 28)])
    painter.end()
    return QIcon(LineIconEngine(picture))
