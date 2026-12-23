from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import base64
import json
import math
import os
import shutil
import tempfile
import unicodedata
import re
import uuid

import pymupdf as pdf
import pikepdf


class ImageExportBatch:
    """Stage image files incrementally, then install or discard the batch."""

    def __init__(self, targets, overwrite=False):
        self.targets = [Path(path).expanduser().resolve() for path in targets]
        self.overwrite = bool(overwrite)
        if not self.targets:
            raise ValueError("请选择要提取的图片")
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("输出图片文件名重复，请调整命名或格式")
        if any(not path.parent.is_dir() for path in self.targets):
            raise ValueError("保存文件夹不存在，请重新选择保存位置")
        existing = [path for path in self.targets if path.exists()]
        if existing and not self.overwrite:
            raise FileExistsError(f"输出文件已存在：{existing[0].name}")
        if any(path.is_dir() for path in existing):
            raise IsADirectoryError("输出路径是文件夹，请检查文件名")
        self.staged = [None] * len(self.targets)
        self._finished = False

    def stage(self, index, data):
        if self._finished:
            raise RuntimeError("图片导出批次已结束")
        if not 0 <= index < len(self.targets):
            raise IndexError("图片导出序号超出范围")
        if self.staged[index] is not None:
            raise ValueError("该图片已写入临时文件")
        target = self.targets[index]
        fd, temporary = tempfile.mkstemp(
            prefix=".pdf-studio-image-", suffix=target.suffix, dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(bytes(data))
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            Path(temporary).unlink(missing_ok=True)
            raise
        self.staged[index] = Path(temporary)

    def commit(self):
        if self._finished:
            raise RuntimeError("图片导出批次已结束")
        if any(path is None for path in self.staged):
            raise ValueError("图片导出尚未准备完整")
        backups, installed = {}, []
        completed = False
        try:
            for target in self.targets:
                if target.exists():
                    if not self.overwrite:
                        raise FileExistsError(f"输出文件已存在：{target.name}")
                    fd, backup_name = tempfile.mkstemp(
                        prefix=".pdf-studio-image-backup-",
                        suffix=target.suffix, dir=target.parent)
                    os.close(fd)
                    os.unlink(backup_name)
                    os.replace(target, backup_name)
                    backups[target] = Path(backup_name)
            for target, temporary in zip(self.targets, self.staged):
                os.replace(temporary, target)
                installed.append(target)
            completed = True
        except Exception:
            for target in installed:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            for target, backup in backups.items():
                try:
                    if backup.exists():
                        os.replace(backup, target)
                except OSError:
                    pass
            raise
        finally:
            for temporary in self.staged:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            if completed:
                for backup in backups.values():
                    backup.unlink(missing_ok=True)
            self._finished = True
        return list(self.targets)

    def cancel(self):
        if self._finished:
            return
        for temporary in self.staged:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self._finished = True


class PdfDocument:
    """Owns an offline PDF and bounded, transactional edit history."""

    HISTORY_BYTES = 64 * 1024 * 1024
    WATERMARK_SUBJECT_PREFIX = "%%PDFStudioWatermark:"
    FREETEXT_STYLE_PREFIX = "PDFStudioTextStyle:v1:"

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path).resolve() if path else None
        self._document = pdf.open(str(self.path)) if self.path else pdf.open()
        if not self._document.is_pdf:
            self.close()
            raise ValueError("请选择 PDF 文件")
        self._password = ""
        self._undo: list[tuple[bytes, int]] = []
        self._redo: list[tuple[bytes, int]] = []
        self._revision = 0
        self._saved_revision = 0
        self._next_revision = 1
        self._edit_depth = 0

    @property
    def page_count(self):
        return self._document.page_count

    @property
    def is_encrypted(self):
        # PyMuPDF clears is_encrypted after successful authentication while
        # needs_pass remains set. Keep reporting the file's protected state.
        return bool(self._document.is_encrypted or self._document.needs_pass
                    or self._password)

    @property
    def is_signed(self):
        """Whether the PDF advertises a signed field/document signature."""
        try:
            flags = int(self._document.get_sigflags())
            return flags >= 0 and bool(flags & 1)
        except Exception:
            return False

    @property
    def dirty(self):
        return self._revision != self._saved_revision

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    @property
    def metadata(self):
        return self._document.metadata or {}

    def set_metadata(self, **values):
        allowed = {"title", "author", "subject", "keywords", "creator", "producer"}
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"不支持的文档属性：{', '.join(sorted(unknown))}")
        metadata = dict(self.metadata)
        metadata.update({key: str(value) for key, value in values.items()})
        with self._edit():
            self._document.set_metadata(metadata)

    def authenticate(self, password: str) -> bool:
        result = bool(self._document.authenticate(password))
        if result:
            self._password = password
            # Authentication changes permission bits: do not keep stale undo
            # snapshots captured before the document was unlocked.
            self._undo.clear()
            self._redo.clear()
        return result

    def _page(self, number):
        if not 0 <= number < self.page_count:
            raise ValueError("页码超出范围")
        return self._document[number]

    def page_size(self, number):
        rect = self._page(number).rect
        return rect.width, rect.height

    def page_rotation(self, number):
        return self._page(number).rotation

    def page_point(self, number, point):
        """Convert a displayed page point into unrotated PDF coordinates."""
        return pdf.Point(point) * self._page(number).derotation_matrix

    def page_rect(self, number, rect):
        return pdf.Rect(rect) * self._page(number).derotation_matrix

    def display_rect(self, number, rect):
        return pdf.Rect(rect) * self._page(number).rotation_matrix

    def render_page(self, number, scale=1.0, annots=True):
        return self._page(number).get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False,
                                             annots=annots)

    def thumbnail(self, number, width=120):
        return self.render_page(number, width / self._page(number).rect.width)

    @staticmethod
    def compile_search_pattern(query, match_case=False, whole_words=False, regex=False):
        """Compile the same literal/regular-expression rules used by PDF search."""
        query = str(query)
        if not query.strip():
            return None
        pattern = query if regex else r"\s+".join(
            re.escape(part) for part in query.split())
        if whole_words:
            pattern = r"(?<!\w)(?:" + pattern + r")(?!\w)"
        try:
            return re.compile(pattern, 0 if match_case else re.IGNORECASE)
        except re.error as error:
            raise ValueError(f"正则表达式无效：{error}") from error

    def search_page_match_details(self, number, query, match_case=False,
                                  whole_words=False, regex=False, context=12):
        """Return each match's painted rectangles and a nearby text excerpt.

        Character locations allow Unicode word-boundary checks and keep the
        excerpt aligned with the exact occurrence even when a page repeats text.
        """
        compiled = self.compile_search_pattern(
            query, match_case, whole_words, regex)
        if compiled is None:
            return []
        page = self._page(number)
        flags = (pdf.TEXTFLAGS_RAWDICT | pdf.TEXT_DEHYPHENATE) & ~pdf.TEXT_PRESERVE_IMAGES
        text_data = page.get_text("rawdict", flags=flags)
        characters, locations = [], []
        line_number = 0
        for block in text_data.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    for char in span.get("chars", []):
                        # Dehyphenation can put two physical lines in one raw
                        # line. Retain origins so each painted line is boxed.
                        origin = char.get("origin", (0, 0))
                        direction = line.get("dir", (1, 0))
                        baseline = round(origin[0] * -direction[1]
                                         + origin[1] * direction[0], 1)
                        identity = (line_number, baseline)
                        for value in char.get("c", ""):
                            characters.append(value)
                            locations.append((pdf.Rect(char["bbox"]), identity))
                characters.append("\n")
                locations.append(None)
                line_number += 1
        text = "".join(characters)
        matches = []
        for match in compiled.finditer(text):
            parts = {}
            for location in locations[match.start():match.end()]:
                if location is None:
                    continue
                rect, identity = location
                parts[identity] = parts[identity] | rect if identity in parts else rect
            if parts:
                start = max(0, match.start() - max(0, int(context)))
                end = min(len(text), match.end() + max(0, int(context)))
                if start:
                    word_start = text.find(" ", start, match.start())
                    if word_start >= 0:
                        start = word_start + 1
                if (end < len(text) and end > match.end()
                        and text[end - 1].isalnum() and text[end].isalnum()):
                    word_end = text.rfind(" ", match.end(), end)
                    if word_end >= match.end():
                        end = word_end
                excerpt = " ".join(text[start:end].split())
                if start:
                    excerpt = "…" + excerpt
                if end < len(text):
                    excerpt += "…"
                matches.append({
                    "rects": list(parts.values()),
                    "excerpt": excerpt,
                    "match": match.group(0),
                })
        return matches

    def search_page_matches(self, number, query, match_case=False,
                            whole_words=False, regex=False):
        """Return one list of rectangles per textual match on a page."""
        return [detail["rects"] for detail in self.search_page_match_details(
            number, query, match_case, whole_words, regex)]

    def search(self, query, match_case=False, whole_words=False):
        if not query.strip():
            return []
        result = []
        for number in range(self.page_count):
            matches = self.search_page_matches(number, query, match_case, whole_words)
            if matches:
                result.append((number, [rect for parts in matches for rect in parts]))
        return result

    def _text_selection_lines(self, number):
        # Keep just one page, invalidated by edits, undo or document reload.
        # Pointer movement then reuses character geometry without extracting
        # the whole page for every preview frame.
        key = (number, self._revision, id(self._document))
        cached = getattr(self, "_markup_lines_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        lines = []
        offset = 0
        for block in self._page(number).get_text("rawdict", sort=True)["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                characters = [pdf.recover_char_quad(line["dir"], span, char)
                              for span in line.get("spans", [])
                              for char in span.get("chars", []) if char.get("c")]
                if not characters:
                    continue
                bounds = pdf.Rect(characters[0].rect)
                for quad in characters[1:]:
                    bounds |= quad.rect
                direction = line["dir"]
                lines.append((offset, characters, bounds, direction))
                offset += len(characters)
        self._markup_lines_cache = (key, lines)
        return lines

    def text_selection_quads(self, number, start, end):
        """Resolve unrotated drag endpoints to character ranges per line.

        Multiline selections follow reading order and partial words retain
        their character boundaries instead of expanding to whole words.
        """
        lines = self._text_selection_lines(number)
        if not lines:
            return []

        def boundary(value):
            point = pdf.Point(value)
            def distance(item):
                bounds = item[2]
                dx = max(bounds.x0 - point.x, 0, point.x - bounds.x1)
                dy = max(bounds.y0 - point.y, 0, point.y - bounds.y1)
                return dx * dx + dy * dy
            item = min(lines, key=distance)
            if distance(item) > 24 ** 2:
                return None
            line_start, quads, _bounds, (dx, dy) = item
            positions = [quads[0].ul.x * dx + quads[0].ul.y * dy]
            positions.extend(quad.ur.x * dx + quad.ur.y * dy for quad in quads)
            position = point.x * dx + point.y * dy
            return line_start + min(range(len(positions)),
                                    key=lambda index: abs(positions[index] - position))

        first, last = boundary(start), boundary(end)
        if first is None or last is None or first == last:
            return []
        first, last = sorted((first, last))
        result = []
        for line_start, quads, _bounds, (dx, dy) in lines:
            selected = quads[max(0, first - line_start):max(0, last - line_start)]
            if not selected:
                continue
            nx, ny = -dy, dx
            corners = [point for quad in selected for point in quad]
            along = [point.x * dx + point.y * dy for point in corners]
            across = [point.x * nx + point.y * ny for point in corners]
            left, right = min(along), max(along)
            top, bottom = min(across), max(across)
            def point(u, v):
                return pdf.Point(dx * u + nx * v, dy * u + ny * v)
            result.append(pdf.Quad(point(left, top), point(right, top),
                                   point(left, bottom), point(right, bottom)))
        return result

    def words_in(self, number, rect):
        page = self._page(number)
        rect = pdf.Rect(rect)
        return [pdf.Rect(word[:4]) for word in page.get_text("words")
                if rect.intersects(pdf.Rect(word[:4]))]

    def text_in_rect(self, number, rect):
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 的权限不允许复制文字")
        return self._page(number).get_textbox(pdf.Rect(rect)).strip()

    def editable_text_spans(self, number):
        spans = []
        for block in self._page(number).get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        spans.append({**span, "rect": pdf.Rect(span["bbox"]),
                                      "direction": tuple(line.get("dir", (1, 0))),
                                      "writing_mode": line.get("wmode", 0)})
        return spans

    def image_objects(self, number):
        page = self._page(number)
        objects = []
        # get_images() lists resource references, including unused resources
        # left behind after replacing an image. get_image_info() reports only
        # actual paint operations and keeps repeated uses as distinct objects.
        paint_records = self._image_paint_records(page)
        used_records = set()
        for occurrence in page.get_image_info(xrefs=True):
            xref = int(occurrence.get("xref", 0))
            if not xref:
                continue
            rect = pdf.Rect(occurrence["bbox"])
            transform = occurrence.get("transform", (1, 0, 0, 1, 0, 0))
            angle = math.degrees(math.atan2(transform[1], transform[0]))
            rotation = (-round(angle / 90) * 90) % 360
            candidates = [(sum(abs(a - b) for a, b in zip(item["rect"], rect)), index, item)
                          for index, item in enumerate(paint_records)
                          if index not in used_records and item["xref"] == xref]
            opacity = 1.0
            if candidates:
                _, index, match = min(candidates, key=lambda item: item[0])
                if sum(abs(a - b) for a, b in zip(match["rect"], rect)) <= 3:
                    opacity = match["opacity"]
                    used_records.add(index)
            objects.append({"xref": xref, "name": "",
                            "rect": rect, "rotation": rotation,
                            "opacity": opacity})
        return objects

    def image_export_items_for_page(self, number):
        """List visible image paint instances on one zero-based page."""
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取图片")
        items = []
        for index, occurrence in enumerate(self.image_objects(number), start=1):
            image = self._document.extract_image(int(occurrence["xref"])) or {}
            if not image.get("image"):
                continue
            has_mask = bool(image.get("smask"))
            extension = "png" if has_mask else str(image.get("ext") or "png").lower()
            items.append({
                "page": number, "index": index,
                "xref": int(occurrence["xref"]),
                "rect": pdf.Rect(occurrence["rect"]),
                "width": int(image.get("width", 0)),
                "height": int(image.get("height", 0)),
                "extension": extension, "has_mask": has_mask,
            })
        return items

    def iter_image_export_items(self):
        """Yield page number and image instances for cancellable scans."""
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取图片")
        for number in range(self.page_count):
            yield number, self.image_export_items_for_page(number)

    def image_export_items(self):
        """List visible image instances; repeated XObjects remain separate."""
        return [item for _number, page_items in self.iter_image_export_items()
                for item in page_items]

    def image_export_bytes(self, item):
        """Return original image bytes, recombining a PDF soft mask as PNG."""
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取图片")
        page_number = int(item["page"])
        xref = int(item["xref"])
        rect = pdf.Rect(item["rect"])
        matches = [image for image in self.image_objects(page_number)
                   if image["xref"] == xref
                   and all(abs(a - b) <= .75 for a, b in zip(image["rect"], rect))]
        if not matches:
            raise ValueError("所选图片已不存在，请刷新列表后重试")
        extracted = self._document.extract_image(xref) or {}
        if not extracted.get("image"):
            raise ValueError("无法读取所选图片")
        if extracted.get("smask"):
            return "png", self._image_source_pixmap(xref).tobytes("png")
        return str(extracted.get("ext") or "png").lower(), bytes(extracted["image"])

    def write_image_exports(self, outputs, overwrite=False):
        """Atomically install locally encoded image files as one export batch."""
        outputs = [(Path(path).expanduser().resolve(), bytes(data))
                   for path, data in outputs]
        if not outputs:
            raise ValueError("请选择要提取的图片")
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取图片")
        targets = [path for path, _data in outputs]
        if self.path and any(path == self.path for path in targets):
            raise ValueError("图片导出文件不能覆盖当前 PDF")
        batch = self.begin_image_export_batch(targets, overwrite=overwrite)
        try:
            for index, (_target, data) in enumerate(outputs):
                batch.stage(index, data)
            return batch.commit()
        except Exception:
            batch.cancel()
            raise

    def begin_image_export_batch(self, targets, overwrite=False):
        """Create a staged batch without retaining encoded images in memory."""
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取图片")
        normalized = [Path(path).expanduser().resolve() for path in targets]
        if self.path and any(path == self.path for path in normalized):
            raise ValueError("图片导出文件不能覆盖当前 PDF")
        return ImageExportBatch(normalized, overwrite=overwrite)

    def _image_paint_records(self, page):
        """Read per-draw opacity from the PDF graphics state for this page."""
        try:
            image_names = {str(image[7]).lstrip("/"): int(image[0])
                           for image in page.get_images(full=True)}
            with pikepdf.new() as parser:
                instructions = []
                for stream_xref in page.get_contents():
                    content = self._document.xref_stream(stream_xref)
                    if content:
                        stream = pikepdf.Stream(parser, content)
                        instructions.extend(pikepdf.parse_content_stream(stream))
            ctm = pikepdf.Matrix()
            opacity = 1.0
            saved = []
            records = []
            transformation = page.transformation_matrix
            for instruction in instructions:
                operator = str(instruction.operator)
                operands = instruction.operands
                if operator == "q":
                    saved.append((ctm, opacity))
                elif operator == "Q" and saved:
                    ctm, opacity = saved.pop()
                elif operator == "cm":
                    ctm = ctm @ pikepdf.Matrix(*(float(value) for value in operands))
                elif operator == "gs" and operands:
                    name = str(operands[0]).lstrip("/")
                    ca = self._page_resource_value(page, f"ExtGState/{name}/ca")
                    if ca is not None:
                        opacity = max(0.0, min(1.0, float(ca)))
                elif operator == "Do" and operands:
                    xref = image_names.get(str(operands[0]).lstrip("/"), 0)
                    if not xref:
                        continue
                    points = [
                        pdf.Point(*ctm.transform(point)) * transformation
                        for point in ((0, 0), (1, 0), (0, 1), (1, 1))
                    ]
                    rect = pdf.Rect(min(point.x for point in points),
                                    min(point.y for point in points),
                                    max(point.x for point in points),
                                    max(point.y for point in points))
                    records.append({"xref": xref, "rect": rect, "opacity": opacity})
            return records
        except Exception:
            return []

    def _page_resource_value(self, page, path):
        current = page.xref
        while current:
            kind, value = self._document.xref_get_key(current, f"Resources/{path}")
            if kind not in {"null", "none"}:
                return value
            parent_kind, parent_value = self._document.xref_get_key(current, "Parent")
            if parent_kind != "xref":
                break
            current = int(parent_value.split()[0])
        return None

    @staticmethod
    def _font_resource(name, flags=0):
        normalized = name.split("+")[-1].lower()
        if any(token in normalized for token in ("cjk", "song", "hei", "kai", "fang", "gothic", "mincho")):
            return "china-s"
        if "courier" in normalized or "mono" in normalized:
            return "cobi" if flags & 16 and flags & 2 else "cobo" if flags & 16 else "coit" if flags & 2 else "cour"
        if "times" in normalized or "serif" in normalized:
            return "tibi" if flags & 16 and flags & 2 else "tibo" if flags & 16 else "tiit" if flags & 2 else "tiro"
        return "hebi" if flags & 16 and flags & 2 else "hebo" if flags & 16 else "heit" if flags & 2 else "helv"

    def text_span_replacement(self, number, span_index, text, fontsize=None, color=None):
        """Validate a horizontal span replacement before touching the source PDF."""
        spans = self.editable_text_spans(number)
        if not 0 <= span_index < len(spans):
            raise ValueError("文字对象已不存在，请重新选择")
        span = spans[span_index]
        rect = pdf.Rect(span["rect"])
        size = float(fontsize if fontsize is not None else span.get("size", 11))
        if not 4 <= size <= 144:
            raise ValueError("字号需在 4 到 144 磅之间")
        if span["writing_mode"] or any(abs(a - b) > .001
                                         for a, b in zip(span["direction"], (1, 0))):
            raise ValueError("旋转或竖排文字暂不支持安全编辑")
        page = self._page(number)
        if self._page_text_records(page) or self._page_watermark_records(page):
            raise ValueError("此页包含可管理的文字或水印，暂不支持重写外部文字")
        if any(annot.type[0] == pdf.PDF_ANNOT_REDACT for annot in page.annots() or ()):
            raise ValueError("此页已有待应用的涂黑标记，请先处理后再编辑文字")
        if any(index != span_index and (rect & other["rect"]).get_area() > .01
               for index, other in enumerate(spans)):
            raise ValueError("所选文字与其他文字重叠，无法安全修改")
        content_traces, content_bounds = self.content_paint_records(number)
        traces = [trace for trace in content_traces
                  if span["text"] in "".join(chr(character[0]) for character in trace["chars"])
                  and any(abs(character[2][0] - span["origin"][0]) < .1
                          and abs(character[2][1] - span["origin"][1]) < .1
                          for character in trace["chars"])]
        if not traces or any(trace["type"] != 0 or trace["opacity"] < .999 for trace in traces):
            raise ValueError("此文字包含透明、描边或复杂绘制，暂不支持安全编辑")
        sequence = min(trace["seqno"] for trace in traces)
        if any(index > sequence and kind in ("fill-path", "stroke-path", "fill-image", "fill-shade")
               and (rect & pdf.Rect(bounds)).get_area() > .01
               for index, (kind, bounds) in enumerate(content_bounds)):
            raise ValueError("所选文字被其他页面内容覆盖，无法安全修改")
        text = str(text)
        if any(character in text for character in "\r\n\t"):
            raise ValueError("当前只支持单行文字，请逐行编辑")
        original_color = span.get("color", 0)
        rgb = color if color is not None else tuple(((original_color >> shift) & 255) / 255 for shift in (16, 8, 0))
        rgb = tuple(float(value) for value in rgb)
        if len(rgb) != 3 or any(not 0 <= value <= 1 for value in rgb):
            raise ValueError("文字颜色无效")
        font = self._font_resource(span.get("font", "helv"), int(span.get("flags", 0)))
        metrics = pdf.Font(font)
        if any(not metrics.has_glyph(ord(character)) for character in text if not character.isspace()):
            raise ValueError("替代字体缺少输入字形，请使用新增文字工具")
        origin = pdf.Point(span["origin"])
        if text:
            target = pdf.Rect(origin.x, origin.y - size * metrics.ascender,
                              origin.x + metrics.text_length(text, fontsize=size),
                              origin.y - size * metrics.descender)
            if not (rect + (-.1, -.1, .1, .1)).contains(target):
                raise ValueError("新文字超出原文字区域，请缩短内容或调小字号")
        return dict(rect=rect, origin=origin, text=text, font=font, fontsize=size, color=rgb)

    def content_paint_records(self, number):
        # get_bboxlog / get_texttrace include annotation appearances. Inspect a
        # content-only copy so highlights and widgets do not count as occluders,
        # and rotation handling in those APIs never mutates the source page.
        with pdf.open() as scratch:
            scratch.insert_pdf(self._document, from_page=number, to_page=number,
                               links=False, annots=False, widgets=False)
            return scratch[0].get_texttrace(), scratch[0].get_bboxlog()

    @staticmethod
    def _apply_text_span_replacement(page, values):
        # Redactions also remove links that overlap the selected text. Restore
        # their original PDF objects and annotation order after rewriting.
        raw = page.parent
        annotations = raw.xref_get_key(page.xref, "Annots")
        array_xref = int(annotations[1].split()[0]) if annotations[0] == "xref" else None
        array_object = raw.xref_object(array_xref) if array_xref else None
        links = {link["xref"]: raw.xref_object(link["xref"])
                 for link in page.get_links() if link.get("xref")}
        page.add_redact_annot(values["rect"], fill=False, cross_out=False)
        page.apply_redactions(images=0, graphics=0, text=0)
        for xref, content in links.items():
            raw.update_object(xref, content)
        if array_xref:
            raw.update_object(array_xref, array_object)
        if annotations[0] in ("array", "xref"):
            raw.xref_set_key(page.xref, "Annots", annotations[1])
        if values["text"]:
            page.insert_text(values["origin"], values["text"], fontname=values["font"],
                             fontsize=values["fontsize"], color=values["color"], overlay=True)

    def replace_text_span(self, number, span_index, text, fontsize=None, color=None):
        values = self.text_span_replacement(number, span_index, text, fontsize, color)
        with self._edit():
            self._apply_text_span_replacement(self._page(number), values)
            # Restoring PDF objects does not invalidate MuPDF's cached link
            # list, and reload_page can fail while another Page is referenced.
            # Reopen the in-memory result so subsequent selection / rendering
            # uses the restored annotations and links consistently.
            self._restore(self._snapshot())

    def preview_text_span_replacement(self, number, span_index, text, fontsize=None, color=None):
        values = self.text_span_replacement(number, span_index, text, fontsize, color)
        source = self._page(number)
        clip = (values["rect"] + (-25, -35, 25, 35)) * source.rotation_matrix
        with pdf.open() as scratch:
            scratch.insert_pdf(self._document, from_page=number, to_page=number,
                               links=False, annots=False, widgets=False)
            self._apply_text_span_replacement(scratch[0], values)
            return source.get_pixmap(matrix=pdf.Matrix(2, 2), clip=clip, alpha=False, annots=False), scratch[0].get_pixmap(
                matrix=pdf.Matrix(2, 2), clip=clip, alpha=False, annots=False)

    def delete_text_span(self, number, span_index):
        self.replace_text_span(number, span_index, "")

    def replace_image(self, number, xref, rect, image_path, rotation=0, opacity=1.0):
        rect = pdf.Rect(rect)
        opacity = self._validate_image_opacity(opacity)
        page = self._page(number)
        self._validate_single_image_use(page, xref, rect)
        with self._edit():
            page = self._page(number)
            insertion_index = self._remove_image_content(page, xref, rect)
            inserted_xref = page.insert_image(
                rect, filename=str(image_path), keep_proportion=True,
                rotate=int(rotation) % 360, overlay=True)
            self._restore_image_stack_position(page, inserted_xref, insertion_index, opacity)

    def move_image(self, number, xref, old_rect, new_rect, rotation=0,
                   keep_proportion=True, opacity=1.0, crop_margins=(0, 0, 0, 0)):
        old_rect, new_rect = pdf.Rect(old_rect), pdf.Rect(new_rect)
        opacity = self._validate_image_opacity(opacity)
        crop_margins = self._validate_image_crop(crop_margins)
        page = self._page(number)
        self._validate_single_image_use(page, xref, old_rect)
        with self._edit():
            page = self._page(number)
            source_pixmap = None
            target_rect = new_rect
            if any(crop_margins):
                source_pixmap = self._image_source_pixmap(int(xref))
                source_pixmap, target_rect = self._crop_image_pixmap(
                    source_pixmap, new_rect, crop_margins, rotation, keep_proportion)
            insertion_index = self._remove_image_content(page, xref, old_rect)
            if source_pixmap is None:
                inserted_xref = page.insert_image(
                    new_rect, xref=int(xref), keep_proportion=keep_proportion,
                    rotate=int(rotation) % 360, overlay=True)
            else:
                inserted_xref = page.insert_image(
                    target_rect, pixmap=source_pixmap, keep_proportion=False,
                    rotate=int(rotation) % 360, overlay=True)
            self._restore_image_stack_position(page, inserted_xref, insertion_index, opacity)

    @staticmethod
    def _validate_image_opacity(opacity):
        opacity = float(opacity)
        if not 0 <= opacity <= 1:
            raise ValueError("图片透明度需在 0% 到 100% 之间")
        return opacity

    @staticmethod
    def _validate_image_crop(margins):
        if len(margins) != 4:
            raise ValueError("裁剪需要左、上、右、下四个边距")
        margins = tuple(float(value) for value in margins)
        if any(not 0 <= value < 50 for value in margins):
            raise ValueError("单边裁剪比例需在 0% 到 50% 之间")
        if margins[0] + margins[2] >= 99 or margins[1] + margins[3] >= 99:
            raise ValueError("相对两边的裁剪比例之和需小于 99%")
        return margins

    def _image_source_pixmap(self, xref):
        try:
            pixmap = pdf.Pixmap(self._document, int(xref))
            image = self._document.extract_image(int(xref)) or {}
            mask_xref = int(image.get("smask", 0) or 0)
            if mask_xref:
                mask = pdf.Pixmap(self._document, mask_xref)
                pixmap = pdf.Pixmap(pixmap, mask)
            if not pixmap.width or not pixmap.height:
                raise ValueError("图片像素尺寸无效")
            return pixmap
        except ValueError:
            raise
        except Exception as error:
            raise ValueError("无法读取所选图片的像素数据") from error

    @staticmethod
    def _crop_image_pixmap(pixmap, target_rect, margins, rotation, keep_proportion):
        left, top, right, bottom = margins
        x0 = round(pixmap.width * left / 100)
        y0 = round(pixmap.height * top / 100)
        x1 = pixmap.width - round(pixmap.width * right / 100)
        y1 = pixmap.height - round(pixmap.height * bottom / 100)
        if x1 - x0 < 1 or y1 - y0 < 1:
            raise ValueError("裁剪后图片至少要保留 1 个像素")
        clip = pdf.IRect(x0, y0, x1, y1)
        cropped = pdf.Pixmap(pixmap, pixmap.width, pixmap.height, clip)
        cropped.set_origin(0, 0)

        rotation = int(rotation) % 360
        if rotation not in {0, 90, 180, 270}:
            raise ValueError("图片只支持旋转 0°、90°、180° 或 270°")
        target = pdf.Rect(target_rect)
        if keep_proportion:
            image_ratio = pixmap.width / pixmap.height
            display_ratio = image_ratio if rotation in {0, 180} else 1 / image_ratio
            draw_width = min(target.width, target.height * display_ratio)
            draw_height = draw_width / display_ratio
        else:
            draw_width, draw_height = target.width, target.height
        x = target.x0 + (target.width - draw_width) / 2
        y = target.y0 + (target.height - draw_height) / 2
        if rotation == 0:
            matrix = (draw_width, 0, 0, draw_height, x, y)
        elif rotation == 90:
            matrix = (0, -draw_height, draw_width, 0, x, y + draw_height)
        elif rotation == 180:
            matrix = (-draw_width, 0, 0, -draw_height, x + draw_width, y + draw_height)
        else:
            matrix = (0, draw_height, -draw_width, 0, x + draw_width, y)

        u0, v0 = x0 / pixmap.width, y0 / pixmap.height
        u1, v1 = x1 / pixmap.width, y1 / pixmap.height
        a, b, c, d, e, f = matrix
        points = [pdf.Point(a * u + c * v + e, b * u + d * v + f)
                  for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
        result_rect = pdf.Rect(min(point.x for point in points), min(point.y for point in points),
                               max(point.x for point in points), max(point.y for point in points))
        return cropped, result_rect

    def delete_image(self, number, xref, rect):
        rect = pdf.Rect(rect)
        page = self._page(number)
        self._validate_single_image_use(page, xref, rect)
        with self._edit():
            page = self._page(number)
            self._remove_image_content(page, xref, rect)

    @staticmethod
    def _image_objects_for_page(page):
        """Yield drawn image instances, excluding stale page resources."""
        for occurrence in page.get_image_info(xrefs=True):
            xref = int(occurrence.get("xref", 0))
            if xref:
                yield {"xref": xref, "rect": pdf.Rect(occurrence["bbox"])}

    @staticmethod
    def _validate_single_image_use(page, xref, rect):
        objects = [item for item in PdfDocument._image_objects_for_page(page)
                   if item["xref"] == int(xref)]
        target = pdf.Rect(rect)
        matches = [item for item in objects
                   if all(abs(a - b) <= .75 for a, b in zip(item["rect"], target))]
        if not matches:
            raise ValueError("选中的图片已不存在")
        if len(matches) > 1:
            raise ValueError("页面中有多张重叠的同一图片，无法确定要修改哪一张")

    def _remove_image_content(self, page, xref, rect):
        """Remove only the selected image paint operation, preserving neighbors."""
        target = pdf.Rect(rect)
        page_number = page.number
        source = self._document.tobytes(encryption=pdf.PDF_ENCRYPT_KEEP)
        try:
            with pikepdf.open(BytesIO(source), password=self._password) as parsed:
                pike_page = parsed.pages[page_number]
                resources = pike_page.obj.get("/Resources", None)
                parent = pike_page.obj.get("/Parent", None)
                while resources is None and parent is not None:
                    resources = parent.get("/Resources", None)
                    parent = parent.get("/Parent", None)
                xobjects = resources.get("/XObject", {}) if resources is not None else {}
                instructions = []
                stream_ranges = []
                for stream_xref in page.get_contents():
                    start = len(instructions)
                    data = self._document.xref_stream(stream_xref) or b""
                    instructions.extend(pikepdf.parse_content_stream(pikepdf.Stream(parsed, data)))
                    stream_ranges.append((stream_xref, start, len(instructions)))
                ctm = pikepdf.Matrix()
                saved = []
                q_pairs = {}
                matches = []
                transformation = page.transformation_matrix
                for index, instruction in enumerate(instructions):
                    operator = str(instruction.operator)
                    operands = instruction.operands
                    if operator == "q":
                        saved.append((index, ctm))
                    elif operator == "Q":
                        if not saved:
                            raise ValueError("图像内容流的图形状态不平衡")
                        q_index, ctm = saved.pop()
                        q_pairs[q_index] = index
                    elif operator == "cm":
                        ctm = ctm @ pikepdf.Matrix(*(float(value) for value in operands))
                    elif operator == "Do" and operands:
                        name = str(operands[0])
                        resource = xobjects.get(name)
                        if resource is None or str(resource.get("/Subtype", "")) != "/Image":
                            continue
                        resource_xref = int(resource.objgen[0]) if resource.objgen else 0
                        if resource_xref != int(xref) or not saved:
                            continue
                        points = []
                        for x, y in ((0, 0), (1, 0), (0, 1), (1, 1)):
                            px, py = ctm.transform((x, y))
                            point = pdf.Point(px, py) * transformation
                            points.append(point)
                        bounds = pdf.Rect(min(p.x for p in points), min(p.y for p in points),
                                          max(p.x for p in points), max(p.y for p in points))
                        error = sum(abs(a - b) for a, b in zip(bounds, target))
                        matches.append((error, index, saved[0][0]))
                if not matches:
                    raise ValueError("无法在 PDF 绘制指令中定位这张图片")
                matches.sort(key=lambda item: item[0])
                error, do_index, q_index = matches[0]
                if error > 3.0:
                    raise ValueError("图片位置与 PDF 绘制指令不匹配")
                if len(matches) > 1 and abs(matches[1][0] - error) <= .25:
                    raise ValueError("多张图片绘制位置重叠，无法确定要修改哪一张")
                q_end = q_pairs.get(q_index)
                if q_end is None or not q_index < do_index < q_end:
                    raise ValueError("图片的图形状态结构不受支持")
                block = instructions[q_index:q_end + 1]
                operators = [str(item.operator) for item in block]
                if operators.count("Do") != 1 or any(
                        operator not in {"q", "Q", "cm", "gs", "Do"} for operator in operators):
                    raise ValueError("图片与其它绘图指令共用图形组，无法安全单独修改")
                # Replace the isolated image group as one unit. Inserting the
                # new page-coordinate transform inside its old q/cm state
                # would apply that transform a second time.
                stream = next((item for item in stream_ranges
                               if item[1] <= q_index and q_end < item[2]), None)
                if stream is None:
                    raise ValueError("图片绘制组跨越多个内容流，无法安全单独修改")
                stream_xref, start, end = stream
                rewritten = instructions[start:q_index] + instructions[q_end + 1:end]
                content = pikepdf.unparse_content_stream(rewritten)
        except ValueError:
            raise
        except Exception as error:
            raise ValueError("无法安全解析这张图片的 PDF 绘制指令") from error

        self._document.update_stream(stream_xref, content)
        return stream_xref, q_index - start

    def _restore_image_stack_position(self, page, xref, insertion_index, opacity=1.0):
        """Put a reinserted image back at its original drawing-order position."""
        opacity = self._validate_image_opacity(opacity)
        gs_name = f"PDFStudioOpacity{uuid.uuid4().hex}"
        source = self._document.tobytes(encryption=pdf.PDF_ENCRYPT_KEEP)
        try:
            with pikepdf.open(BytesIO(source), password=self._password) as parsed:
                pike_page = parsed.pages[page.number]
                resources = pike_page.obj.get("/Resources", None)
                parent = pike_page.obj.get("/Parent", None)
                while resources is None and parent is not None:
                    resources = parent.get("/Resources", None)
                    parent = parent.get("/Parent", None)
                xobjects = resources.get("/XObject", {}) if resources is not None else {}
                contents = page.get_contents()
                inserted_stream = contents[-1]
                instructions = pikepdf.parse_content_stream(pikepdf.Stream(
                    parsed, self._document.xref_stream(inserted_stream) or b""))
                saved = []
                q_pairs = {}
                candidates = []
                for index, instruction in enumerate(instructions):
                    operator = str(instruction.operator)
                    operands = instruction.operands
                    if operator == "q":
                        saved.append(index)
                    elif operator == "Q":
                        if not saved:
                            raise ValueError("图像内容流的图形状态不平衡")
                        q_pairs[saved.pop()] = index
                    elif operator == "Do" and operands and saved:
                        resource = xobjects.get(str(operands[0]))
                        if (resource is not None and str(resource.get("/Subtype", "")) == "/Image"
                                and resource.objgen and int(resource.objgen[0]) == int(xref)):
                            candidates.append((index, saved[-1]))
                if not candidates:
                    raise ValueError("无法在 PDF 绘制指令中找到已修改的图片")
                do_index, q_index = candidates[-1]
                q_end = q_pairs.get(q_index)
                if q_end is None or not q_index < do_index < q_end:
                    raise ValueError("图片的图形状态结构不受支持")
                block = instructions[q_index:q_end + 1]
                if [str(item.operator) for item in block].count("Do") != 1:
                    raise ValueError("图片的绘制指令与其它对象共用图形组")
                do_offset = next(i for i, item in enumerate(block)
                                 if str(item.operator) == "Do")
                block = (block[:do_offset]
                         + [pikepdf.ContentStreamInstruction(
                             [pikepdf.Name("/" + gs_name)], pikepdf.Operator("gs"))]
                         + block[do_offset:])
                target_stream, index = insertion_index
                remaining = pikepdf.parse_content_stream(pikepdf.Stream(
                    parsed, self._document.xref_stream(target_stream) or b""))
                index = max(0, min(int(index), len(remaining)))
                rewritten = remaining[:index] + block + remaining[index:]
                content = pikepdf.unparse_content_stream(rewritten)
        except ValueError:
            raise
        except Exception as error:
            raise ValueError("无法恢复图片在页面中的绘制顺序") from error

        self._add_image_opacity_state(page, gs_name, opacity)
        self._document.update_stream(target_stream, content)
        references = " ".join(f"{item} 0 R" for item in contents if item != inserted_stream)
        self._document.xref_set_key(page.xref, "Contents", f"[{references}]")

    def _add_image_opacity_state(self, page, name, opacity):
        graphics_state = (
            f"<</Type/ExtGState/ca {opacity:.6f}/CA {opacity:.6f}/BM/Normal>>"
        )
        current = page.xref
        while current:
            kind, value = self._document.xref_get_key(current, "Resources")
            if kind == "xref":
                resources_xref = int(value.split()[0])
                self._document.xref_set_key(resources_xref,
                                            f"ExtGState/{name}", graphics_state)
                return
            if kind == "dict":
                self._document.xref_set_key(current,
                                            f"Resources/ExtGState/{name}", graphics_state)
                return
            parent_kind, parent_value = self._document.xref_get_key(current, "Parent")
            if parent_kind != "xref":
                break
            current = int(parent_value.split()[0])
        raise ValueError("无法为图片添加透明度设置")

    def _snapshot(self):
        return self._document.tobytes(encryption=pdf.PDF_ENCRYPT_KEEP)

    def _restore(self, data):
        replacement = pdf.open(stream=data, filetype="pdf")
        if replacement.is_encrypted and not replacement.authenticate(self._password):
            replacement.close()
            raise ValueError("恢复文档时密码验证失败")
        self._document.close()
        self._document = replacement

    @contextmanager
    def _edit(self, permission=pdf.PDF_PERM_MODIFY):
        if self.is_signed:
            raise PermissionError("数字签名文档为只读；编辑会使现有签名失效")
        if not self._document.permissions & permission:
            raise PermissionError("此 PDF 的权限不允许该操作")
        if self._edit_depth:
            self._edit_depth += 1
            try:
                yield
            finally:
                self._edit_depth -= 1
            return
        before = self._snapshot()
        revision = self._revision
        self._edit_depth = 1
        try:
            yield
        except Exception:
            self._restore(before)
            raise
        else:
            self._undo.append((before, revision))
            self._redo.clear()
            self._revision = self._next_revision
            self._next_revision += 1
            while len(self._undo) > 1 and sum(len(s[0]) for s in self._undo) > self.HISTORY_BYTES:
                self._undo.pop(0)
        finally:
            self._edit_depth = 0

    def batch_edit(self):
        """Group several normal edit methods into one undoable transaction."""
        return self._edit()

    def undo(self):
        if self._undo:
            data, revision = self._undo.pop()
            self._redo.append((self._snapshot(), self._revision))
            self._restore(data)
            self._revision = revision

    def redo(self):
        if self._redo:
            data, revision = self._redo.pop()
            self._undo.append((self._snapshot(), self._revision))
            self._restore(data)
            self._revision = revision

    def rotate_page(self, number, degrees=90):
        self.rotate_pages([number], degrees)

    def rotate_pages(self, numbers, degrees=90, progress_callback=None):
        if degrees % 90:
            raise ValueError("旋转角度必须是 90 度的倍数")
        numbers = sorted(set(numbers))
        if not numbers:
            return
        for number in numbers:
            self._page(number)
        with self._edit():
            for ordinal, number in enumerate(numbers, start=1):
                page = self._page(number)
                page.set_rotation((page.rotation + degrees) % 360)
                if (progress_callback is not None
                        and progress_callback(ordinal, len(numbers)) is False):
                    raise InterruptedError("已取消页面旋转")

    def delete_pages(self, numbers, progress_callback=None):
        numbers = sorted(set(numbers), reverse=True)
        if not numbers or len(numbers) >= self.page_count:
            raise ValueError("至少保留一页")
        for number in numbers:
            self._page(number)
        toc = self._document.get_toc(simple=False)
        with self._edit():
            for ordinal, number in enumerate(numbers, start=1):
                self._document.delete_page(number)
                if (progress_callback is not None
                        and progress_callback(ordinal, len(numbers)) is False):
                    raise InterruptedError("已取消删除页面")
            if toc:
                current_toc = self._document.get_toc(simple=False)
                deleted = set(numbers)
                valid_toc = [entry for previous, entry in zip(toc, current_toc)
                             if not (previous[3].get("kind") == pdf.LINK_GOTO
                                     and int(previous[2]) - 1 in deleted)]
                if len(valid_toc) != len(current_toc):
                    # Removing a bookmarked page leaves a dangling outline
                    # destination in MuPDF. Drop those entries and reattach
                    # surviving children to their nearest surviving ancestor.
                    normalized_toc = []
                    ancestors = []
                    for entry in valid_toc:
                        level = int(entry[0])
                        while ancestors and ancestors[-1][0] >= level:
                            ancestors.pop()
                        mapped_level = ancestors[-1][1] + 1 if ancestors else 1
                        normalized = list(entry)
                        normalized[0] = mapped_level
                        normalized_toc.append(normalized)
                        ancestors.append((level, mapped_level))
                    self._document.set_toc(normalized_toc)

    def move_page(self, number, destination):
        self._page(number)
        self._page(destination)
        if number == destination:
            return
        # MuPDF inserts BEFORE the given page, using the original indices.
        target = destination if destination < number else destination + 1
        if target == self.page_count:
            target = -1
        with self._edit():
            self._document.move_page(number, target)

    def reorder_pages(self, order, progress_callback=None):
        order = list(order)
        if sorted(order) != list(range(self.page_count)):
            raise ValueError("页面排序列表无效")
        if order == list(range(self.page_count)):
            return
        with self._edit():
            current = list(range(self.page_count))
            for destination, page_id in enumerate(order, start=1):
                source = current.index(page_id)
                target_destination = destination - 1
                if source != target_destination:
                    target = target_destination if target_destination < source else target_destination + 1
                    if target == self.page_count:
                        target = -1
                    self._document.move_page(source, target)
                    current.insert(target_destination, current.pop(source))
                if (progress_callback is not None
                        and progress_callback(destination, len(order)) is False):
                    raise InterruptedError("已取消页面排序")

    def insert_blank(self, before, width=None, height=None):
        if not 0 <= before <= self.page_count:
            raise ValueError("插入位置超出范围")
        if (width is None) != (height is None):
            raise ValueError("页面宽度和高度必须同时提供")
        if width is None:
            if self.page_count:
                width, height = self.page_size(min(before, self.page_count - 1))
            else:
                width, height = 595.0, 842.0
        width, height = float(width), float(height)
        if not 1 <= width <= 14400 or not 1 <= height <= 14400:
            raise ValueError("页面宽度和高度必须在 1 到 14400 磅之间")
        # MuPDF cannot serialize a zero-page document, so the first page of a
        # new in-memory PDF needs a small direct transaction. A blank document
        # is not a user-visible state, and there is no meaningful zero-page
        # undo target; the new page still becomes dirty and all later edits use
        # the normal snapshot-backed history.
        if self.page_count == 0:
            self._document.new_page(pno=0, width=width, height=height)
            self._undo.clear()
            self._redo.clear()
            self._revision = self._next_revision
            self._next_revision += 1
            return
        with self._edit():
            self._document.new_page(pno=before, width=width, height=height)

    def insert_pdf(self, path, before, password=""):
        self.insert_pdf_sources([{"path": path, "password": password}], before)

    def insert_pdf_sources(self, sources, before, progress_callback=None):
        """Insert page ranges from an ordered file list as one undoable edit."""
        if not 0 <= int(before) <= self.page_count:
            raise ValueError("插入位置超出范围")
        if not sources:
            raise ValueError("请先选择要插入的 PDF 文件")

        sources = [dict(specification) for specification in sources]
        progress_total = 0
        progress_value = 0
        opened = []
        try:
            for specification in sources:
                path = Path(specification["path"]).expanduser().resolve()
                if self.path and path == self.path:
                    raise ValueError("不能把当前文档作为来源重新插入，请先另存为副本")
                source = pdf.open(str(path))
                opened.append(source)
                password = specification.get("password", "")
                if source.is_encrypted and not source.authenticate(password):
                    raise ValueError(f"文件“{path.name}”需要正确密码")
                if not source.is_pdf or not source.page_count:
                    raise ValueError("请选择包含页面的 PDF")
                numbers = list(specification.get("pages", range(source.page_count)))
                if not numbers:
                    raise ValueError(f"文件“{path.name}”的页码范围不能为空")
                if len(set(numbers)) != len(numbers):
                    raise ValueError(f"文件“{path.name}”的页码范围包含重复页面")
                for number in numbers:
                    if not 0 <= int(number) < source.page_count:
                        raise ValueError(f"文件“{path.name}”的页码超出范围")
                specification["_normalized_pages"] = [int(number) for number in numbers]
                specification["_source"] = source
                specification["_path"] = path

            progress_total = sum(len(item["_normalized_pages"]) for item in sources)

            if not self._document.permissions & pdf.PDF_PERM_MODIFY:
                raise PermissionError("此 PDF 的权限不允许插入页面")

            next_page = int(before)
            mappings = []
            with self._edit():
                for specification in sources:
                    source = specification["_source"]
                    numbers = specification["_normalized_pages"]
                    page_mapping = {}
                    ranges = []
                    for number in numbers:
                        if ranges and number == ranges[-1][-1] + 1:
                            ranges[-1].append(number)
                        else:
                            ranges.append([number])
                    copy_chunks = [
                        (page_range[start], page_range[min(start + 24, len(page_range) - 1)])
                        for page_range in ranges
                        for start in range(0, len(page_range), 25)
                    ]
                    for chunk_index, (first_page, last_page) in enumerate(copy_chunks):
                        self._document.insert_pdf(
                            source, from_page=first_page, to_page=last_page,
                            start_at=next_page, links=False, annots=True, widgets=True,
                            final=chunk_index == len(copy_chunks) - 1,
                        )
                        for offset, source_page in enumerate(range(first_page, last_page + 1)):
                            page_mapping[source_page] = next_page + offset
                        copied = last_page - first_page + 1
                        next_page += copied
                        progress_value += copied
                        if (progress_callback is not None
                                and progress_callback(progress_value, progress_total) is False):
                            raise InterruptedError("已取消页面导入")
                    mappings.append((source, page_mapping))

                self._restore_imported_links(mappings)
                self._merge_imported_bookmarks(sources, mappings)
        finally:
            for source in opened:
                source.close()

    def _restore_imported_links(self, mappings):
        supported = {pdf.LINK_GOTO, pdf.LINK_GOTOR, pdf.LINK_URI,
                     pdf.LINK_LAUNCH, pdf.LINK_NAMED}
        for source, page_mapping in mappings:
            for source_number, destination_number in page_mapping.items():
                source_page = source[source_number]
                target_page = self._document[destination_number]
                for link in source_page.get_links():
                    if link["kind"] not in supported:
                        continue
                    copied = {key: value for key, value in link.items()
                              if key not in {"xref", "id"}}
                    copied["from"] = link["from"] * source_page.derotation_matrix
                    if link["kind"] == pdf.LINK_GOTO:
                        target_number = link.get("page", -1)
                        if target_number not in page_mapping:
                            continue
                        copied["page"] = page_mapping[target_number]
                        if isinstance(link.get("to"), pdf.Point):
                            copied["to"] = link["to"] * source[target_number].derotation_matrix
                    elif link["kind"] == pdf.LINK_NAMED:
                        continue
                    target_page.insert_link(copied)

    def _merge_imported_bookmarks(self, specifications, mappings):
        # Keep the full destination dictionaries for existing entries. Rebuilding
        # the TOC from the simple form silently resets XYZ coordinates and zoom.
        toc = list(self._document.get_toc(simple=False))
        for specification, (source, page_mapping) in zip(specifications, mappings):
            if not page_mapping:
                continue
            first_destination = min(page_mapping.values())
            toc.append([1, specification["_path"].stem, first_destination + 1])
            retained = [
                (int(entry[0]), entry[1], int(entry[2]), entry[3])
                for entry in source.get_toc(simple=False)
                if int(entry[2]) - 1 in page_mapping
            ]
            # Selected ranges can omit a bookmark's ancestors. Attach each
            # retained entry to its nearest retained ancestor, with the first
            # retained entry below the imported-file heading.
            ancestors = []
            for level, title, page, destination_info in retained:
                destination = page_mapping[page - 1]
                while ancestors and ancestors[-1][0] >= level:
                    ancestors.pop()
                mapped_level = ancestors[-1][1] + 1 if ancestors else 2
                mapped_destination = dict(destination_info)
                mapped_destination["page"] = destination
                toc.append([mapped_level, str(title), destination + 1, mapped_destination])
                ancestors.append((level, mapped_level))
        if toc:
            self._document.set_toc(toc)

    def replace_pages(self, numbers, path, password="", source_numbers=None,
                      progress_callback=None):
        """Replace whole pages while keeping the target page identities.

        Existing bookmarks and links to those pages keep their destinations;
        the selected source supplies all page content, annotations and widgets.
        """
        numbers = list(numbers)
        if not numbers or len(set(numbers)) != len(numbers):
            raise ValueError("请选择不重复的目标页码")
        for number in numbers:
            self._page(number)
        with pdf.open(str(path)) as other:
            if other.is_encrypted and not other.authenticate(password):
                raise ValueError("来源 PDF 需要正确的打开密码")
            if not other.is_pdf or not other.page_count:
                raise ValueError("请选择包含页面的 PDF")
            if not other.permissions & pdf.PDF_PERM_COPY:
                raise PermissionError("来源 PDF 的权限不允许复制页面")
            sources = list(range(other.page_count)) if source_numbers is None else list(source_numbers)
            if len(sources) != len(numbers):
                raise ValueError("目标页数必须与来源页数一致")
            if len(set(sources)) != len(sources):
                raise ValueError("来源页码不能重复")
            if any(not 0 <= number < other.page_count for number in sources):
                raise ValueError("来源页码超出范围")
            original_count = self.page_count
            targets = [self._document.page_xref(number) for number in numbers]
            incoming_links = []
            target_set = set(numbers)
            progress_total = original_count + len(sources)
            progress_value = 0
            for page_number in range(original_count):
                if page_number in target_set:
                    progress_value += 1
                    if (progress_callback is not None
                            and progress_callback(progress_value, progress_total) is False):
                        raise InterruptedError("已取消替换页面")
                    continue
                page = self._page(page_number)
                for link in page.get_links():
                    if link["kind"] == pdf.LINK_GOTO and link.get("page") in target_set:
                        link["from"] = link["from"] * page.derotation_matrix
                        incoming_links.append((page_number, link))
                progress_value += 1
                if (progress_callback is not None
                        and progress_callback(progress_value, progress_total) is False):
                    raise InterruptedError("已取消替换页面")
            bookmarks = [(index, entry[3]) for index, entry in enumerate(
                self._document.get_toc(simple=False))
                if entry[3].get("kind") == pdf.LINK_GOTO
                and entry[3].get("page") in target_set]
            with self._edit():
                for index, number in enumerate(sources):
                    self._document.insert_pdf(
                        other, from_page=number, to_page=number,
                        links=False, annots=True, widgets=True,
                        final=index == len(sources) - 1,
                    )
                    progress_value += 1
                    if (progress_callback is not None
                            and progress_callback(progress_value, progress_total) is False):
                        raise InterruptedError("已取消替换页面")
                for index, target_xref in enumerate(targets):
                    imported_xref = self._document.page_xref(original_count + index)
                    parent = self._document.xref_get_key(target_xref, "Parent")[1]
                    self._document.xref_copy(imported_xref, target_xref)
                    self._document.xref_set_key(target_xref, "Parent", parent)
                    page = self._document[numbers[index]]
                    for annot_xref, *_ in page.annot_xrefs():
                        self._document.xref_set_key(annot_xref, "P", f"{target_xref} 0 R")
                self._document.delete_pages(original_count, self.page_count - 1)
                for page_number, link in incoming_links:
                    destination = self._page(link["page"])
                    point = pdf.Point(link.get("to", (0, 0)))
                    point = pdf.Point(max(0, min(point.x, destination.rect.width)),
                                      max(0, min(point.y, destination.rect.height)))
                    link["to"] = point * destination.derotation_matrix
                    self._page(page_number).update_link(link)
                for index, bookmark in bookmarks:
                    destination = self._page(bookmark["page"])
                    point = pdf.Point(bookmark.get("to", (0, 0)))
                    point = pdf.Point(max(0, min(point.x, destination.rect.width)),
                                      max(0, min(point.y, destination.rect.height)))
                    bookmark["to"] = point * destination.derotation_matrix
                    self._document.set_toc_item(index, dest_dict=bookmark)
                self._restore_imported_links([(other, dict(zip(sources, numbers)))])

    def extract_pages(self, numbers, output):
        self.extract_page_outputs([(output, list(numbers))])

    def top_level_bookmark_groups(self):
        """Return zero-based page groups delimited by level-one bookmarks."""
        titles_by_page = {}
        for level, title, page, *_ in self._document.get_toc(simple=True):
            if level != 1:
                continue
            number = int(page) - 1
            if 0 <= number < self.page_count:
                titles_by_page.setdefault(number, str(title).strip() or f"第 {number + 1} 页")
        starts = sorted(titles_by_page.items())
        if not starts:
            return []

        groups = []
        if starts[0][0] > 0:
            groups.append(("前置页面", list(range(0, starts[0][0]))))
        for index, (start, title) in enumerate(starts):
            end = starts[index + 1][0] if index + 1 < len(starts) else self.page_count
            if end > start:
                groups.append((title, list(range(start, end))))
        return groups

    def extract_page_outputs(self, outputs, delete_source=False, watermark="",
                             overwrite=False, image_only=False, image_dpi=150,
                             progress_callback=None):
        """Export one or more page groups and optionally remove them atomically.

        Every output is rendered to a same-directory temporary file first. If
        one write or the source-page deletion fails, installed outputs are
        removed and any files that were being replaced are restored.
        """
        outputs = [(Path(path).expanduser().resolve(), list(numbers))
                   for path, numbers in outputs]
        image_only = bool(image_only)
        image_dpi = int(image_dpi)
        if image_only and not 72 <= image_dpi <= 300:
            raise ValueError("图片型 PDF 分辨率需在 72 到 300 DPI 之间")
        watermark_spec = None
        if isinstance(watermark, dict):
            watermark_spec = self._normalize_watermark_spec(watermark)
        elif watermark and str(watermark).strip():
            text = str(watermark).strip()
            watermark_spec = self._normalize_watermark_spec({
                "label": text[:24], "text": text, "font": "黑体",
                "fontsize": 36, "color": [.55, .58, .63],
                "opacity": .22, "angle": -45, "placement": "居中",
                "pages": [], "all_pages": True,
            })
        if not outputs or any(not numbers for _, numbers in outputs):
            raise ValueError("请选择要提取的页面")
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取页面")

        source_pages = []
        for _, numbers in outputs:
            for number in numbers:
                self._page(number)
                source_pages.append(number)
        source_pages = sorted(set(source_pages))
        if delete_source:
            if not self._document.permissions & pdf.PDF_PERM_MODIFY:
                raise PermissionError("此 PDF 的权限不允许删除源页面")
            if len(source_pages) >= self.page_count:
                raise ValueError("至少要在当前文档中保留一页")

        targets = [path for path, _ in outputs]
        if len(set(targets)) != len(targets):
            raise ValueError("输出文件名重复，请检查书签标题或目标文件夹")
        if self.path and any(path == self.path for path in targets):
            raise ValueError("提取文件不能覆盖当前文档")
        if any(not path.parent.is_dir() for path in targets):
            raise ValueError("保存文件夹不存在，请重新选择保存位置")
        existing = [path for path in targets if path.exists()]
        if existing and not overwrite:
            raise FileExistsError(f"输出文件已存在：{existing[0].name}")
        if any(path.is_dir() for path in existing):
            raise IsADirectoryError("输出路径是文件夹，请重新选择文件名")

        staged = []
        backups = {}
        installed = []
        completed = False
        output_page_total = sum(len(numbers) for _target, numbers in outputs)
        progress_total = output_page_total
        if image_only:
            progress_total *= 2  # copy pages, then render each copied page
        if watermark_spec:
            progress_total += output_page_total
        progress_value = 0
        try:
            for target, numbers in outputs:
                fd, temporary = tempfile.mkstemp(
                    prefix=".pdf-studio-extract-", suffix=".pdf", dir=target.parent
                )
                os.close(fd)
                staged.append((target, Path(temporary)))
                with pdf.open() as result:
                    ranges = []
                    for number in numbers:
                        if ranges and number == ranges[-1][-1] + 1:
                            ranges[-1].append(number)
                        else:
                            ranges.append([number])
                    copy_chunks = [
                        (page_range[start], page_range[min(start + 24, len(page_range) - 1)])
                        for page_range in ranges
                        for start in range(0, len(page_range), 25)
                    ]
                    for index, (first_page, last_page) in enumerate(copy_chunks):
                        result.insert_pdf(
                            self._document, from_page=first_page,
                            to_page=last_page, links=False, annots=True,
                            widgets=True, final=index == len(copy_chunks) - 1,
                        )
                        progress_value += last_page - first_page + 1
                        if (progress_callback is not None
                                and progress_callback(progress_value, progress_total) is False):
                            message = ("已取消图片型 PDF 提取" if image_only
                                       else "已取消页面提取")
                            raise InterruptedError(message)
                    self._copy_extracted_navigation(result, numbers)
                    metadata = {key: value for key, value in self.metadata.items()
                                if key in {"title", "author", "subject", "keywords",
                                           "creator", "producer"} and value}
                    if metadata:
                        result.set_metadata(metadata)
                    if watermark_spec:
                        output_spec = dict(watermark_spec)
                        output_spec.update({
                            "id": uuid.uuid4().hex,
                            "pages": list(range(len(numbers))),
                            "all_pages": True,
                            "page_filter": "全部页面",
                        })
                        output_spec.pop("_image_asset_xref", None)
                        for ordinal, page in enumerate(result, start=1):
                            self._add_watermark_layer(page, output_spec)
                            progress_value += 1
                            if (progress_callback is not None
                                    and progress_callback(progress_value, progress_total) is False):
                                raise InterruptedError("已取消页面水印处理")
                    if image_only:
                        flattened = pdf.open()
                        try:
                            for source_page in result:
                                pixmap = source_page.get_pixmap(
                                    dpi=image_dpi, alpha=False, annots=True)
                                target_page = flattened.new_page(
                                    width=source_page.rect.width,
                                    height=source_page.rect.height)
                                target_page.insert_image(target_page.rect, pixmap=pixmap)
                                progress_value += 1
                                if (progress_callback is not None
                                        and progress_callback(progress_value, progress_total) is False):
                                    raise InterruptedError("已取消图片型 PDF 提取")
                            toc = result.get_toc(simple=True)
                            if toc:
                                flattened.set_toc(toc)
                            flattened.set_metadata(metadata)
                            flattened.save(temporary, garbage=4, deflate=True)
                        finally:
                            flattened.close()
                    else:
                        result.save(temporary, garbage=4, deflate=True)
                with open(temporary, "rb") as handle:
                    os.fsync(handle.fileno())

            for target, _temporary in staged:
                if target.exists():
                    fd, backup_name = tempfile.mkstemp(
                        prefix=".pdf-studio-backup-", suffix=".pdf", dir=target.parent
                    )
                    os.close(fd)
                    os.unlink(backup_name)
                    os.replace(target, backup_name)
                    backups[target] = Path(backup_name)

            for target, temporary in staged:
                os.replace(temporary, target)
                installed.append(target)

            if delete_source:
                self.delete_pages(source_pages)
            completed = True
        except Exception:
            for target in installed:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            for target, backup in backups.items():
                try:
                    if backup.exists():
                        os.replace(backup, target)
                except OSError:
                    pass
            raise
        finally:
            for _target, temporary in staged:
                temporary.unlink(missing_ok=True)
            if completed:
                for backup in backups.values():
                    backup.unlink(missing_ok=True)

        return targets

    def _copy_extracted_navigation(self, result, numbers):
        # insert_pdf only retains internal links within a single copied range.
        # Rebuild links after every range exists so disjoint selections can
        # still navigate to one another. Excluded target pages are omitted.
        mapping = {}
        for destination, source_number in enumerate(numbers):
            mapping.setdefault(source_number, destination)
        supported = {pdf.LINK_GOTO, pdf.LINK_GOTOR, pdf.LINK_URI,
                     pdf.LINK_LAUNCH, pdf.LINK_NAMED}
        for destination, source_number in enumerate(numbers):
            source = self._page(source_number)
            page = result[destination]
            for link in source.get_links():
                if link["kind"] not in supported:
                    continue
                copied = {key: value for key, value in link.items()
                          if key not in {"xref", "id"}}
                copied["from"] = link["from"] * source.derotation_matrix
                if link["kind"] == pdf.LINK_GOTO:
                    target = link.get("page", -1)
                    if target not in mapping:
                        continue
                    copied["page"] = mapping[target]
                    if isinstance(link.get("to"), pdf.Point):
                        copied["to"] = link["to"] * self._page(target).derotation_matrix
                elif link["kind"] == pdf.LINK_NAMED and "nameddest" in link:
                    # Named destinations live in a document-level name tree
                    # and are not copied by insert_pdf. Avoid dangling links.
                    continue
                page.insert_link(copied)

        toc = []
        previous_level = 0
        for level, title, old_page, *_ in self._document.get_toc(simple=True):
            target = mapping.get(int(old_page) - 1)
            if target is None:
                continue
            level = min(int(level), previous_level + 1)
            toc.append([max(1, level), title, target + 1])
            previous_level = max(1, level)
        if toc:
            result.set_toc(toc)

    def crop_page(self, number, rect):
        with self._edit():
            page = self._page(number)
            # CropBox is expressed relative to the MediaBox, not the current crop.
            region = pdf.Rect(rect) + (page.cropbox.x0, page.cropbox.y0,
                                       page.cropbox.x0, page.cropbox.y0)
            page.set_cropbox(region)

    @staticmethod
    def _crop_rect_from_margins(page, margins):
        left, top, right, bottom = (float(value) for value in margins)
        if min(left, top, right, bottom) < 0:
            raise ValueError("裁剪边距不能为负数")
        width, height = page.rect.width, page.rect.height
        rect = pdf.Rect(left, top, width - right, height - bottom)
        if rect.is_empty or rect.is_infinite or rect.width < 10 or rect.height < 10:
            raise ValueError("裁剪范围太小或超出页面，请调整边距")
        return rect

    def crop_pages_by_margins(self, numbers, margins):
        """Crop one or more pages with the same visible point margins."""
        numbers = sorted(set(int(number) for number in numbers))
        if not numbers:
            raise ValueError("请选择要裁剪的页面")
        for number in numbers:
            page = self._page(number)
            self._crop_rect_from_margins(page, margins)
        with self.batch_edit():
            for number in numbers:
                page = self._page(number)
                displayed = self._crop_rect_from_margins(page, margins)
                unrotated = displayed * page.derotation_matrix
                self.crop_page(number, unrotated)
        return numbers

    def preview_crop_by_margins(self, number, margins, scale=1.0):
        page = self._page(number)
        displayed = self._crop_rect_from_margins(page, margins)
        scratch = pdf.open()
        try:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            preview = scratch[0]
            unrotated = displayed * preview.derotation_matrix
            region = unrotated + (preview.cropbox.x0, preview.cropbox.y0,
                                  preview.cropbox.x0, preview.cropbox.y0)
            preview.set_cropbox(region)
            scale = max(.1, min(float(scale), 1600 / max(1, preview.rect.width),
                                1200 / max(1, preview.rect.height)))
            return preview.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
        finally:
            scratch.close()

    def split_page(self, number, direction="vertical", position=0.5):
        if direction not in ("vertical", "horizontal"):
            raise ValueError("请选择左右拆分或上下拆分")
        return self.split_page_grid(number, **{direction: [position]})

    def split_page_grid(self, number, vertical=(), horizontal=()):
        from pdf_studio.core.page_split import (
            annotation_groups, apply_named_destinations, copy_region_streams,
            split_destinations, split_named_destinations, split_regions,
        )

        source = self._page(number)
        regions = split_regions(source.rect.width, source.rect.height, vertical, horizontal)
        if self.is_signed:
            raise PermissionError("数字签名文档为只读；编辑会使现有签名失效")
        if not self._document.permissions & pdf.PDF_PERM_MODIFY:
            raise PermissionError("此 PDF 的权限不允许该操作")
        crop = source.cropbox
        offset = (crop.x0, crop.y0, crop.x0, crop.y0)
        boxes = [region * source.derotation_matrix for region in regions]
        document = self._document
        named_destinations = split_named_destinations(
            document, number, regions, self._password)
        groups = annotation_groups(source, regions)
        destinations = split_destinations(document, number, regions)
        streams = source.get_contents()
        text_objects = dict(self._page_text_records(source))
        pages = tuple(range(number, number + len(regions)))
        with self._edit():
            document.xref_set_key(source.xref, "Annots", "null")
            document.xref_set_key(source.xref, "Contents", "null")
            for index in pages[1:]:
                document.fullcopy_page(number, index if index < self.page_count else -1)
            for index, box, annotations in zip(pages, boxes, groups):
                page_xref = document.page_xref(index)
                for xref in annotations:
                    document.xref_set_key(xref, "P", f"{page_xref} 0 R")
                if annotations:
                    refs = " ".join(f"{xref} 0 R" for xref in annotations)
                    document.xref_set_key(page_xref, "Annots", f"[{refs}]")
                copy_region_streams(document, page_xref, streams, text_objects, box, index == number)
                document[index].set_cropbox(box + offset)
            for xref, key, destination, suffix in destinations:
                target = document.page_xref(pages[destination])
                document.xref_set_key(xref, key, f"[{target} 0 R{suffix}")
            apply_named_destinations(
                document, named_destinations, pages, self._password)
            if any(destination for destination in named_destinations.values()):
                # MuPDF caches resolved named destinations. Refresh before the
                # transaction commits so a failed reload rolls back atomically.
                self._restore(self._snapshot())
        return pages

    def set_page_size(self, numbers, width, height, alignment="center",
                      content_mode="crop", progress_callback=None):
        """Resize displayed paper, optionally fitting visible vector content.

        An isolated snapshot is prepared first. Cancelled and failed operations
        leave the live document, source file and edit history untouched.
        """
        from pdf_studio.core.page_resize import resize_pages

        numbers = sorted(set(int(number) for number in numbers))
        width, height = float(width), float(height)
        if not numbers:
            raise ValueError("请选择要调整的页面")
        if not 1 <= width <= 14400 or not 1 <= height <= 14400:
            raise ValueError("页面宽度和高度必须在 1 到 14400 磅之间")
        if alignment not in ("center", "lower_left"):
            raise ValueError("页面对齐方式无效")
        if content_mode not in ("crop", "fit"):
            raise ValueError("页面内容处理方式无效")
        if self.is_signed:
            raise PermissionError("数字签名文档为只读；编辑会使现有签名失效")
        if not self._document.permissions & pdf.PDF_PERM_MODIFY:
            raise PermissionError("此 PDF 的权限不允许调整页面大小")
        for number in numbers:
            self._page(number)
        with self._edit():
            result = resize_pages(self._snapshot(), self._password, numbers, width, height,
                                  alignment, content_mode, progress_callback)
            self._restore(result)
        return numbers

    def add_text(self, number, rect, text, fontsize=14):
        from html import escape
        if not text.strip():
            raise ValueError("请输入文字")
        with self._edit():
            page = self._page(number)
            height, _ = page.insert_htmlbox(
                pdf.Rect(rect), '<div>' + escape(text).replace('\n', '<br>') + '</div>',
                css=f"* {{font-family: sans-serif; font-size: {fontsize}pt; color: #111;}}",
                scale_low=1,
            )
            if height < 0:
                raise ValueError("文字无法放入选框，请扩大选框或缩小字号")

    @staticmethod
    def _watermark_metadata_from_stream(data):
        marker = PdfDocument.WATERMARK_SUBJECT_PREFIX.encode("ascii")
        start = data.find(marker)
        if start < 0:
            return None
        try:
            payload = data[start + len(marker):].splitlines()[0]
            return json.loads(payload.decode("ascii"))
        except (IndexError, UnicodeDecodeError, TypeError, ValueError):
            return None

    def watermark_list(self):
        """Return managed watermarks grouped by persistent document ID."""
        grouped = {}
        for page_number, page in enumerate(self._document):
            for metadata in self._page_watermark_records(page):
                if not metadata or not metadata.get("id"):
                    continue
                metadata = dict(metadata)
                if metadata.get("source_type") == "image":
                    names = set(metadata.get("xobject_names", ()))
                    for xref, name, parent, _bbox in page.get_xobjects():
                        if name not in names or parent != 0:
                            continue
                        kind, value = self._document.xref_get_key(xref, "PDFStudioImageSource")
                        if kind == "xref":
                            data = self._document.xref_stream(int(value.split()[0]))
                            metadata["image_data"] = base64.b64encode(data).decode("ascii")
                            break
                entry = grouped.setdefault(metadata["id"], {
                    "id": metadata["id"],
                    "label": metadata.get("label") or "文字水印",
                    "text": metadata.get("text", ""),
                    "pages": [],
                    "spec": metadata,
                })
                entry["pages"].append(page_number)
        return sorted(grouped.values(), key=lambda item: item["label"].casefold())

    @staticmethod
    def _page_watermark_records(page):
        kind, value = page.parent.xref_get_key(
            page.xref, "PieceInfo/PDFStudioWatermark/Private")
        if kind != "string":
            return []
        try:
            records = json.loads(value)
        except (TypeError, ValueError):
            return []
        return records if isinstance(records, list) else []

    @staticmethod
    def _store_page_watermark_records(page, records):
        document = page.parent
        if records:
            value = json.dumps(records, ensure_ascii=True, separators=(",", ":"))
            document.xref_set_key(
                page.xref, "PieceInfo/PDFStudioWatermark/Private",
                pdf.get_pdf_str(value),
            )
        else:
            document.xref_set_key(
                page.xref, "PieceInfo/PDFStudioWatermark", "null")

    @staticmethod
    def _remove_page_watermark_xobject(page, name):
        document = page.parent
        resources_kind, resources_value = document.xref_get_key(page.xref, "Resources")
        resources_xref = (int(resources_value.split()[0])
                          if resources_kind == "xref" else page.xref)
        kind, value = document.xref_get_key(resources_xref, "XObject")
        if kind == "xref":
            object_xref = int(value.split()[0])
            document.xref_set_key(object_xref, name, "null")
        else:
            document.xref_set_key(resources_xref, f"XObject/{name}", "null")

    @staticmethod
    def _add_watermark_layer(page, specification):
        from pdf_studio.core.page_text import render_image_watermark_layer, render_watermark_layer

        display = page.rect
        target_rect = display * page.derotation_matrix
        display_centers = {"上方": .24, "居中": .5, "下方": .76}
        display_center = pdf.Point(display.width / 2,
                                   display.height * display_centers[specification["placement"]])
        unrotated_center = display_center * page.derotation_matrix
        local_center = (unrotated_center.x - target_rect.x0,
                        unrotated_center.y - target_rect.y0)
        angle = (int(specification["angle"]) - page.rotation) % 360
        display_width = display.width
        if specification.get("source_type") == "image":
            layer_data = render_image_watermark_layer(
                target_rect.width, target_rect.height,
                base64.b64decode(specification["image_data"]),
                specification["opacity"], angle, local_center,
                display_width * specification["image_scale"] / 100,
                display_height=display.height)
        else:
            layer_data = render_watermark_layer(
                target_rect.width, target_rect.height, specification["text"],
                specification["fontsize"], specification["font"],
                specification["color"], specification["opacity"], angle,
                specification["placement"], center=local_center,
                text_width=display_width * .84,
            )
        existing_xobject_names = {item[1] for item in page.get_xobjects()}
        existing_contents = set(page.get_contents())
        with pdf.open(stream=layer_data, filetype="pdf") as layer:
            page.show_pdf_page(target_rect, layer, 0, keep_proportion=False,
                               overlay=specification.get("overlay", True))
        added_contents = set(page.get_contents()) - existing_contents
        if len(added_contents) != 1:
            raise ValueError("无法记录水印图层")
        content_xref = added_contents.pop()
        document = page.parent
        added_xobject_names = [item[1] for item in page.get_xobjects()
                               if item[1] not in existing_xobject_names]
        metadata = {key: specification[key] for key in (
            "id", "font", "fontname", "fontsize", "color", "opacity",
            "angle", "placement", "all_pages", "page_filter",
        )}
        metadata["label"] = specification["label"]
        metadata["text"] = specification["text"]
        metadata["overlay"] = specification.get("overlay", True)
        metadata["source_type"] = specification.get("source_type", "text")
        if metadata["source_type"] == "image":
            metadata["image_scale"] = specification["image_scale"]
            metadata["image_name"] = specification["image_name"]
            # Keep the exact source in a referenced stream, not duplicated in
            # JSON page metadata. PDF garbage collection preserves this link.
            asset_xref = specification.get("_image_asset_xref")
            if not asset_xref:
                asset_xref = document.get_new_xref()
                document.update_object(asset_xref, "<<>>")
                document.update_stream(asset_xref, base64.b64decode(specification["image_data"]))
                specification["_image_asset_xref"] = asset_xref
            for xref, name, parent, _bbox in page.get_xobjects():
                if name in added_xobject_names and parent == 0:
                    document.xref_set_key(xref, "PDFStudioImageSource", f"{asset_xref} 0 R")
        metadata["xobject_names"] = added_xobject_names
        marker = (PdfDocument.WATERMARK_SUBJECT_PREFIX
                  + json.dumps(metadata, ensure_ascii=True, separators=(",", ":")))
        content = document.xref_stream(content_xref) or b""
        document.update_stream(content_xref, marker.encode("ascii") + b"\n" + content)
        records = PdfDocument._page_watermark_records(page)
        records.append(metadata)
        PdfDocument._store_page_watermark_records(page, records)

    @staticmethod
    def _normalize_watermark_spec(specification, watermark_id=None):
        value = dict(specification)
        text = str(value.get("text", "")).strip()
        source_type = value.get("source_type", "text")
        if source_type not in ("text", "image"):
            raise ValueError("水印来源无效")
        image_data, image_name, image_scale = "", "", 45.0
        if source_type == "image":
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice
            from PySide6.QtGui import QImageReader
            image_data = str(value.get("image_data", ""))
            if image_data:
                if len(image_data) > 88 * 1024 * 1024:
                    raise ValueError("水印图片不能超过 64 MB")
                try:
                    data = base64.b64decode(image_data, validate=True)
                except (ValueError, UnicodeError) as error:
                    raise ValueError("水印图片数据损坏，请重新选择图片") from error
            else:
                path = Path(value.get("image_path", ""))
                if not path.is_file():
                    raise ValueError("请选择本地水印图片")
                if path.stat().st_size > 64 * 1024 * 1024:
                    raise ValueError("水印图片不能超过 64 MB")
                data = path.read_bytes()
                image_data = base64.b64encode(data).decode("ascii")
            if len(data) > 64 * 1024 * 1024:
                raise ValueError("水印图片不能超过 64 MB")
            buffer = QBuffer()
            buffer.setData(QByteArray(data))
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            size = reader.size()
            if not size.isValid():
                raise ValueError("无法读取水印图片")
            if size.width() * size.height() > 40_000_000:
                raise ValueError("水印图片不能超过 4000 万像素，请先缩小图片")
            image_name = str(value.get("image_name") or Path(value.get("image_path", "图片水印")).name)
            image_scale = float(value.get("image_scale", 45))
            if not 5 <= image_scale <= 90:
                raise ValueError("图片水印宽度比例需在 5% 到 90% 之间")
        if not text and source_type == "text":
            raise ValueError("请输入水印文字")
        if len(text) > 200:
            raise ValueError("水印文字不能超过 200 个字符")
        label = str(value.get("label", "")).strip() or (image_name if source_type == "image" else text[:24])
        font = str(value.get("font", "黑体"))
        fontnames = {"黑体": "china-s", "宋体": "china-t"}
        if font not in fontnames:
            raise ValueError("请选择支持的水印字体")
        fontsize = float(value.get("fontsize", 36))
        opacity = float(value.get("opacity", .25))
        angle = int(value.get("angle", -30))
        placement = str(value.get("placement", "居中"))
        color = tuple(float(channel) for channel in value.get("color", (.35, .39, .46)))
        if not 8 <= fontsize <= 144:
            raise ValueError("水印字号需在 8 到 144 磅之间")
        if not .05 <= opacity <= 1:
            raise ValueError("水印不透明度需在 5% 到 100% 之间")
        if not -90 <= angle <= 90:
            raise ValueError("水印角度需在 -90 到 90 度之间")
        if len(color) != 3 or any(not 0 <= channel <= 1 for channel in color):
            raise ValueError("水印颜色无效")
        if placement not in ("居中", "上方", "下方"):
            raise ValueError("水印位置无效")
        return {
            "id": watermark_id or value.get("id") or uuid.uuid4().hex,
            "label": label, "text": text, "font": font,
            "source_type": source_type, "image_data": image_data,
            "image_name": image_name, "image_scale": image_scale,
            "overlay": bool(value.get("overlay", True)),
            "fontname": fontnames[font], "fontsize": fontsize,
            "color": color, "opacity": opacity, "angle": angle,
            "placement": placement,
            "all_pages": bool(value.get("all_pages", False)),
            "page_filter": value.get("page_filter", "全部页面"),
            "pages": list(dict.fromkeys(int(number) for number in value.get("pages", ()))),
        }

    def apply_watermark(self, specification, watermark_id=None,
                        progress_callback=None):
        """Add or replace one managed watermark group as a single edit."""
        value = self._normalize_watermark_spec(specification, watermark_id)
        pages = value["pages"]
        if value["all_pages"]:
            pages = list(range(self.page_count))
        if value["page_filter"] == "仅奇数页":
            pages = [number for number in pages if (number + 1) % 2 == 1]
        elif value["page_filter"] == "仅偶数页":
            pages = [number for number in pages if (number + 1) % 2 == 0]
        if not pages:
            raise ValueError("所选范围中没有符合奇偶页条件的页面")
        if len(set(pages)) != len(pages):
            raise ValueError("水印页码不能重复")
        for number in pages:
            self._page(number)
        progress_total = (self.page_count if watermark_id else 0) + len(pages)
        progress_value = 0
        with self._edit(pdf.PDF_PERM_MODIFY):
            if watermark_id:
                def delete_progress(value, _total):
                    nonlocal progress_value
                    progress_value = value
                    return (progress_callback(progress_value, progress_total)
                            if progress_callback is not None else True)
                self._delete_watermark_layers(
                    watermark_id, progress_callback=delete_progress)
            for number in pages:
                self._add_watermark_layer(self._page(number), value)
                progress_value += 1
                if (progress_callback is not None
                        and progress_callback(progress_value, progress_total) is False):
                    raise InterruptedError("已取消水印操作")
        return value["id"]

    def _delete_watermark_layers(self, watermark_id, document=None,
                                 progress_callback=None, progress_offset=0,
                                 progress_total=None):
        document = self._document if document is None else document
        deleted = 0
        total = progress_total or len(document)
        for ordinal, page in enumerate(document, start=1):
            records = self._page_watermark_records(page)
            remaining = [record for record in records
                         if record.get("id") != watermark_id]
            if len(remaining) == len(records):
                if (progress_callback is not None
                        and progress_callback(progress_offset + ordinal, total) is False):
                    raise InterruptedError("已取消水印删除")
                continue
            matches = []
            for content_xref in page.get_contents():
                metadata = self._watermark_metadata_from_stream(
                    document.xref_stream(content_xref) or b"")
                if metadata and metadata.get("id") == watermark_id:
                    matches.append(content_xref)
            if not matches:
                self._store_page_watermark_records(page, remaining)
                if (progress_callback is not None
                        and progress_callback(progress_offset + ordinal, total) is False):
                    raise InterruptedError("已取消水印删除")
                continue
            for record in records:
                if record.get("id") != watermark_id:
                    continue
                for name in record.get("xobject_names", ()):
                    if re.fullmatch(r"[A-Za-z0-9_.-]+", str(name)):
                        self._remove_page_watermark_xobject(page, name)
            kind, contents = document.xref_get_key(page.xref, "Contents")
            references = [int(value) for value in re.findall(r"(\d+)\s+\d+\s+R", contents)]
            keep = [xref for xref in references if xref not in set(matches)]
            if len(keep) == 0:
                document.xref_set_key(page.xref, "Contents", "null")
            elif len(keep) == 1:
                document.xref_set_key(page.xref, "Contents", f"{keep[0]} 0 R")
            else:
                refs = " ".join(f"{xref} 0 R" for xref in keep)
                document.xref_set_key(page.xref, "Contents", f"[{refs}]")
            deleted += len(matches)
            self._store_page_watermark_records(page, remaining)
            if (progress_callback is not None
                    and progress_callback(progress_offset + ordinal, total) is False):
                raise InterruptedError("已取消水印删除")
        return deleted

    def remove_watermark(self, watermark_id, progress_callback=None):
        page_total = self.page_count
        found = False
        for ordinal, page in enumerate(self._document, start=1):
            found = found or any(
                item.get("id") == watermark_id
                for item in self._page_watermark_records(page))
            if (progress_callback is not None
                    and progress_callback(ordinal, page_total * 2) is False):
                raise InterruptedError("已取消水印删除")
        if not found:
            raise ValueError("找不到要删除的水印")
        with self._edit(pdf.PDF_PERM_MODIFY):
            self._delete_watermark_layers(
                watermark_id, progress_callback=progress_callback,
                progress_offset=page_total, progress_total=page_total * 2)

    def preview_watermark(self, number, specification, scale=1.0, watermark_id=None):
        """Render one page with a watermark in a scratch document only."""
        value = self._normalize_watermark_spec(specification)
        self._page(number)
        scratch = pdf.open()
        try:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            if watermark_id:
                self._store_page_watermark_records(
                    scratch[0], self._page_watermark_records(self._page(number)))
                self._delete_watermark_layers(watermark_id, document=scratch)
            page = scratch[0]
            self._add_watermark_layer(page, value)
            display_rect = page.rect
            scale = max(.1, min(float(scale), 1600 / max(1, display_rect.width),
                                1200 / max(1, display_rect.height)))
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False,
                                   annots=True)
        finally:
            scratch.close()

    @staticmethod
    def _insert_styled_page_text(page, rect, text, fontsize, family, color, bold,
                                 italic, underline, align, border_width,
                                 border_color, fill_color):
        from pdf_studio.core.page_text import render_page_text
        rect = pdf.Rect(rect)
        rotation = page.rotation
        display_rect = rect * page.rotation_matrix
        layer_data = render_page_text(
            display_rect.width, display_rect.height, text, fontsize, family,
            color, bold, italic, underline, align, border_width, border_color,
            fill_color)
        with pdf.open(stream=layer_data, filetype="pdf") as layer:
            # show_pdf_page expects unrotated coordinates; counter the page's
            # display rotation so text remains upright on rotated pages.
            page.set_rotation(0)
            try:
                page.show_pdf_page(rect, layer, 0, rotate=rotation, overlay=True)
            finally:
                page.set_rotation(rotation)

    def add_styled_text(self, number, rect, text, fontsize=12, family="系统字体",
                        color=(.12, .16, .22), bold=False, italic=False,
                        underline=False, align=0, border_width=0,
                        border_color=(.2, .42, .8), fill_color=None, *, replace_id=None,
                        group_id=None, group_role=None, group_spec=None):
        rect = pdf.Rect(rect)
        page = self._page(number)
        visible = page.rect * page.derotation_matrix
        if not visible.contains(rect):
            raise ValueError("文本框需完整位于页面内")
        identifier = replace_id or uuid.uuid4().hex
        with self._edit():
            replace_stream = None
            if replace_id:
                replace_stream = next(
                    (xref for xref, values in self._page_text_records(self._page(number))
                     if values["id"] == replace_id), None)
                if replace_stream is None:
                    raise ValueError("文字对象已不存在，请重新选择")
            page = self._page(number)
            before = set(page.get_contents())
            self._insert_styled_page_text(
                page, rect, text, fontsize, family, color, bold,
                italic, underline, align, border_width, border_color, fill_color)
            specification = dict(id=identifier, rect=list(rect), text=text, fontsize=fontsize,
                                 family=family, color=list(color), bold=bold, italic=italic,
                                 underline=underline, align=align, border_width=border_width,
                                 border_color=list(border_color),
                                 fill_color=list(fill_color) if fill_color is not None else None,
                                 group_id=group_id, group_role=group_role,
                                 group_spec=group_spec)
            header = b"%PDFStudioText:" + base64.b64encode(json.dumps(
                specification, ensure_ascii=False).encode("utf-8")) + b"\n"
            added = set(page.get_contents()) - before
            if len(added) != 1:
                raise RuntimeError("无法记录文字对象，请重新添加")
            stream = added.pop()
            content = self._document.xref_stream(stream)
            if replace_stream is not None:
                # Keep the original content-stream position so editing or
                # moving text does not change its stacking order.
                self._document.update_stream(replace_stream, header + content)
                self._document.update_stream(stream, b"")
            else:
                self._document.update_stream(stream, header + content)
        return identifier

    @staticmethod
    def _page_text_records(page):
        records = []
        for xref in page.get_contents():
            stream = page.parent.xref_stream(xref)
            if not stream.startswith(b"%PDFStudioText:"):
                continue
            try:
                encoded = stream.split(b"\n", 1)[0].split(b":", 1)[1]
                values = json.loads(base64.b64decode(encoded, validate=True))
                if not all(key in values for key in ("id", "rect", "text", "fontsize", "family")):
                    continue
                values["rect"] = pdf.Rect(values["rect"])
                records.append((xref, values))
            except (ValueError, TypeError, KeyError):
                continue
        return records

    def editable_page_texts(self, number):
        return [values for _, values in self._page_text_records(self._page(number))]

    def page_furniture_list(self):
        """List persistent header/footer/page-number groups created here."""
        groups = {}
        for number, page in enumerate(self._document):
            for _, values in self._page_text_records(page):
                identifier = values.get("group_id")
                specification = values.get("group_spec")
                if not identifier or not isinstance(specification, dict):
                    continue
                entry = groups.setdefault(identifier, {
                    "id": identifier,
                    "label": specification.get("label", "页眉、页脚与页码"),
                    "spec": specification,
                    "pages": [],
                    "roles": [],
                })
                entry["pages"].append(number)
                entry["roles"].append(values.get("group_role", ""))
        for item in groups.values():
            item["pages"] = sorted(set(item["pages"]))
        return sorted(groups.values(), key=lambda item: item["label"].casefold())

    @staticmethod
    def _page_furniture_placements(page, specification, page_number, ordinal, total):
        width, height = page.rect.width, page.rect.height
        margin_left = float(specification.get("margin_left", specification.get("margin_x", 36)))
        margin_right = float(specification.get("margin_right", specification.get("margin_x", 36)))
        top_margin = float(specification["margin_top"])
        bottom_margin = float(specification["margin_bottom"])
        fontsize = float(specification["fontsize"])
        line_height = fontsize * 1.65
        max_rect = pdf.Rect(margin_left, 0, width - margin_right, height)
        if max_rect.width < 24:
            raise ValueError("左右边距过大，页眉和页脚没有足够空间")
        page_number_position = specification.get("page_number_position", "页脚")
        if page_number_position not in ("页眉", "页脚"):
            raise ValueError("页码位置无效")

        def expand(template):
            rendered = str(template).replace("{pages}", str(total)).replace(
                "{page}", str(ordinal))
            if "{" in rendered or "}" in rendered:
                raise ValueError("内容格式只支持 {page} 和 {pages} 页码变量")
            return rendered

        placements = []
        header = expand(specification.get("header", "")).strip()
        footer = expand(specification.get("footer", "")).strip()
        page_format = expand(specification.get("page_format", "")).strip()
        if header:
            y0 = top_margin + (line_height if page_format and page_number_position == "页眉" else 0)
            y1 = y0 + line_height * 1.45
            placements.append((pdf.Rect(margin_left, y0, width - margin_right, y1),
                               header, specification["header_align"], "页眉"))
        if page_format and page_number_position == "页眉":
            y0 = top_margin
            y1 = y0 + line_height * 1.45
            placements.append((pdf.Rect(margin_left, y0, width - margin_right, y1),
                               page_format, specification["page_align"], "页码"))
        if footer:
            lines_below = 2 if page_format and page_number_position == "页脚" else 1
            y1 = height - bottom_margin - (lines_below - 1) * line_height
            y0 = y1 - line_height * 1.45
            placements.append((pdf.Rect(margin_left, y0, width - margin_right, y1),
                               footer, specification["footer_align"], "页脚"))
        if page_format and page_number_position == "页脚":
            y1 = height - bottom_margin
            y0 = y1 - line_height * 1.45
            placements.append((pdf.Rect(margin_left, y0, width - margin_right, y1),
                               page_format, specification["page_align"], "页码"))
        for rect, _text, _align, _role in placements:
            if not max_rect.contains(rect) or rect.y0 < 0 or rect.y1 > height:
                raise ValueError("页眉/页脚边距或字号超出页面，请调整后重试")
        return [(rect * page.derotation_matrix, text, align, role)
                for rect, text, align, role in placements]

    @staticmethod
    def _remove_page_furniture_group(page, identifier):
        for _xref, values in PdfDocument._page_text_records(page):
            if values.get("group_id") == identifier:
                PdfDocument._remove_page_text_stream(page, values["id"])

    def apply_page_furniture(self, specification, group_id=None,
                             progress_callback=None):
        """Add/update a header/footer/page-number group in one undo record."""
        value = dict(specification)
        pages = sorted(set(int(number) for number in value.get("pages", ())))
        if value.get("all_pages"):
            pages = list(range(self.page_count))
        scope_mode = value.get("scope_mode", "全部页面")
        if scope_mode == "从当前页开始":
            start_page = int(value.get("scope_start_page", 0))
            if not 0 <= start_page < self.page_count:
                raise ValueError("起始页面超出范围")
            pages = list(range(start_page, self.page_count))
        elif scope_mode == "仅当前页添加":
            page = int(value.get("scope_start_page", 0))
            if not 0 <= page < self.page_count:
                raise ValueError("当前页面超出范围")
            pages = [page]
        elif scope_mode not in ("全部页面", "自定义"):
            raise ValueError("页面范围选项无效")
        page_filter = value.get("page_filter", "全部页面")
        if page_filter not in ("全部页面", "仅奇数页", "仅偶数页"):
            raise ValueError("页码范围选项无效")
        if page_filter == "仅奇数页":
            pages = [number for number in pages if (number + 1) % 2]
        elif page_filter == "仅偶数页":
            pages = [number for number in pages if not (number + 1) % 2]
        if not pages:
            raise ValueError("所选范围中没有符合奇偶页条件的页面")
        if any(not 0 <= number < self.page_count for number in pages):
            raise ValueError("页码超出范围")
        if not any(str(value.get(key, "")).strip()
                   for key in ("header", "footer", "page_format")):
            raise ValueError("请至少填写页眉、页脚或页码格式")
        start_number = int(value.get("start_number", 1))
        if not 1 <= start_number <= 999999:
            raise ValueError("起始页码需在 1 到 999999 之间")
        fontsize = float(value.get("fontsize", 10))
        if not 6 <= fontsize <= 72:
            raise ValueError("字号需在 6 到 72 磅之间")
        color = tuple(float(channel) for channel in value.get("color", (.2, .24, .3)))
        if len(color) != 3 or any(not 0 <= channel <= 1 for channel in color):
            raise ValueError("文字颜色无效")
        family = str(value.get("family", "系统字体"))
        if family not in ("系统字体", "苹方", "宋体", "黑体", "等线", "仿宋", "楷体", "Arial", "Times New Roman"):
            raise ValueError("页眉/页脚字体不受支持")
        for key in ("header_align", "footer_align", "page_align"):
            if int(value.get(key, 1)) not in (0, 1, 2):
                raise ValueError("文字对齐方式无效")
        margin_x = float(value.get("margin_x", 36))
        value.update(
            id=group_id or value.get("id") or uuid.uuid4().hex,
            label=str(value.get("label", "")).strip() or
                  (str(value.get("header") or value.get("footer") or "页码")[:24]),
            pages=pages,
            page_filter=page_filter,
            scope_mode=scope_mode,
            start_number=start_number,
            page_number_position=value.get("page_number_position", "页脚"),
            family=family,
            fontsize=fontsize,
            color=list(color),
            header_align=int(value.get("header_align", 0)),
            footer_align=int(value.get("footer_align", 0)),
            page_align=int(value.get("page_align", 1)),
            margin_x=margin_x,
            margin_left=float(value.get("margin_left", margin_x)),
            margin_right=float(value.get("margin_right", margin_x)),
            margin_top=float(value.get("margin_top", 24)),
            margin_bottom=float(value.get("margin_bottom", 24)),
        )
        if min(value["margin_left"], value["margin_right"],
               value["margin_top"], value["margin_bottom"]) < 0:
            raise ValueError("页面边距不能为负数")
        progress_total = len(pages) * 2 + (self.page_count if group_id else 0)
        progress_value = 0
        for number in pages:
            self._page_furniture_placements(
                self._page(number), value, number,
                number - pages[0] + start_number, self.page_count)
            progress_value += 1
            if (progress_callback is not None
                    and progress_callback(progress_value, progress_total) is False):
                raise InterruptedError("已取消页眉、页脚或页码操作")
        with self._edit():
            if group_id:
                for page in self._document:
                    self._remove_page_furniture_group(page, group_id)
                    progress_value += 1
                    if (progress_callback is not None
                            and progress_callback(progress_value, progress_total) is False):
                        raise InterruptedError("已取消页眉、页脚或页码操作")
            for ordinal, number in enumerate(pages, start=1):
                page = self._page(number)
                placements = self._page_furniture_placements(
                    page, value, number, number - pages[0] + start_number,
                    self.page_count)
                for rect, text, align, role in placements:
                    self.add_styled_text(
                        number, rect, text, value["fontsize"], value["family"],
                        value["color"], bool(value.get("bold")),
                        bool(value.get("italic")), bool(value.get("underline")),
                        align, group_id=value["id"], group_role=role,
                        group_spec=value,
                    )
                progress_value += 1
                if (progress_callback is not None
                        and progress_callback(progress_value, progress_total) is False):
                    raise InterruptedError("已取消页眉、页脚或页码操作")
        return value["id"]

    def remove_page_furniture(self, identifier, progress_callback=None):
        page_total = self.page_count
        found = False
        for ordinal, page in enumerate(self._document, start=1):
            found = found or any(
                values.get("group_id") == identifier
                for _, values in self._page_text_records(page))
            if (progress_callback is not None
                    and progress_callback(ordinal, page_total * 2) is False):
                raise InterruptedError("已取消页眉、页脚或页码删除")
        if not found:
            raise ValueError("找不到要删除的页眉、页脚或页码")
        with self._edit():
            for ordinal, page in enumerate(self._document, start=1):
                self._remove_page_furniture_group(page, identifier)
                if (progress_callback is not None
                        and progress_callback(page_total + ordinal, page_total * 2) is False):
                    raise InterruptedError("已取消页眉、页脚或页码删除")

    def preview_page_furniture(self, number, specification, group_id=None, scale=1.0):
        """Render a page with a furniture group in a temporary copy."""
        self._page(number)
        value = dict(specification)
        pages = sorted(set(int(item) for item in value.get("pages", ())))
        if value.get("all_pages"):
            pages = list(range(self.page_count))
        scope_mode = value.get("scope_mode", "全部页面")
        if scope_mode == "从当前页开始":
            pages = list(range(int(value.get("scope_start_page", 0)), self.page_count))
        elif scope_mode == "仅当前页添加":
            pages = [int(value.get("scope_start_page", 0))]
        page_filter = value.get("page_filter", "全部页面")
        if page_filter == "仅奇数页":
            pages = [item for item in pages if (item + 1) % 2]
        elif page_filter == "仅偶数页":
            pages = [item for item in pages if not (item + 1) % 2]
        if number not in pages and not group_id:
            return self._page(number).get_pixmap(
                matrix=pdf.Matrix(scale, scale), alpha=False)
        scratch = pdf.open()
        try:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            page = scratch[0]
            if group_id:
                self._remove_page_furniture_group(page, group_id)
            ordinal = number - pages[0] + int(value.get("start_number", 1)) if pages else 1
            placements = self._page_furniture_placements(
                page, value, number, ordinal, self.page_count) if number in pages else []
            for rect, text, align, _role in placements:
                self._insert_styled_page_text(
                    page, rect, text, value["fontsize"], value["family"],
                    tuple(value["color"]), bool(value.get("bold")),
                    bool(value.get("italic")), bool(value.get("underline")),
                    align, 0, (.2, .42, .8), None)
            scale = max(.1, min(float(scale), 1600 / max(1, page.rect.width),
                                1200 / max(1, page.rect.height)))
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
        finally:
            scratch.close()

    @staticmethod
    def _remove_page_text_stream(page, identifier):
        for xref, values in PdfDocument._page_text_records(page):
            if values["id"] == identifier:
                page.parent.update_stream(xref, b"")
                return
        raise ValueError("文字对象已不存在，请重新选择")

    def remove_page_text(self, number, identifier):
        with self._edit():
            self._remove_page_text_stream(self._page(number), identifier)

    def move_page_text(self, number, identifier, rect):
        """Move one editor-created page text object as a single undoable edit."""
        page = self._page(number)
        values = next((item for _, item in self._page_text_records(page)
                       if item["id"] == identifier), None)
        if values is None:
            raise ValueError("文字对象已不存在，请重新选择")
        if values.get("group_id"):
            raise ValueError("页眉、页脚和页码需通过对象管理窗口修改")
        rect = pdf.Rect(rect)
        visible = page.rect * page.derotation_matrix
        if rect.is_empty or rect.is_infinite or not visible.contains(rect):
            raise ValueError("文字对象需完整位于页面内")
        if rect == values["rect"]:
            return False
        with self._edit():
            self.add_styled_text(
                number, rect, values["text"], values["fontsize"],
                values["family"], tuple(values["color"]),
                bool(values.get("bold")), bool(values.get("italic")),
                bool(values.get("underline")), int(values.get("align", 0)),
                float(values.get("border_width", 0)),
                tuple(values.get("border_color", (.2, .42, .8))),
                values.get("fill_color"), replace_id=identifier)
        return True

    def render_without_page_text(self, number, identifier, scale=1):
        with pdf.open() as scratch:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            page = scratch[0]
            self._remove_page_text_stream(page, identifier)
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)

    def preview_styled_text(self, number, rect, text, fontsize=12, family="系统字体",
                            color=(.12, .16, .22), bold=False, italic=False,
                            underline=False, align=0, border_width=0,
                            border_color=(.2, .42, .8), fill_color=None, scale=1.0,
                            replace_id=None):
        page = self._page(number)
        visible_rect = page.rect * page.derotation_matrix
        if not visible_rect.contains(pdf.Rect(rect)):
            raise ValueError("文本框需完整位于页面内")
        scratch = pdf.open()
        try:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            preview_page = scratch[0]
            if replace_id:
                self._remove_page_text_stream(preview_page, replace_id)
            self._insert_styled_page_text(
                preview_page, rect, text, fontsize, family, color, bold, italic,
                underline, align, border_width, border_color, fill_color)
            display_rect = pdf.Rect(rect) * preview_page.rotation_matrix
            clip = display_rect & preview_page.rect
            scale = max(.1, min(float(scale), 1800 / max(1, clip.width),
                                1300 / max(1, clip.height)))
            return preview_page.get_pixmap(matrix=pdf.Matrix(scale, scale),
                                           clip=clip, alpha=False, annots=True)
        finally:
            scratch.close()

    def add_freetext_annotation(self, number, rect, text, fontsize=12,
                                color=(0.12, 0.16, 0.22), align=0, replace_xref=None,
                                font_family="系统字体", bold=False, italic=False,
                                fill_color=None):
        """Add styled, selectable PDF FreeText markup in one undoable edit."""
        text = str(text).strip()
        rect = pdf.Rect(rect)
        if not text:
            raise ValueError("请输入批注内容")
        if rect.is_empty or rect.is_infinite or rect.width < 24 or rect.height < 18:
            raise ValueError("文字批注区域太小，请重新框选")
        if not 6 <= float(fontsize) <= 72:
            raise ValueError("字号需在 6 到 72 磅之间")
        if align not in (0, 1, 2):
            raise ValueError("文字对齐方式无效")
        rgb = tuple(float(channel) for channel in color)
        if len(rgb) != 3 or any(channel < 0 or channel > 1 for channel in rgb):
            raise ValueError("文字颜色无效")
        fill_rgb = (tuple(float(channel) for channel in fill_color)
                    if fill_color is not None else None)
        if fill_rgb is not None and (len(fill_rgb) != 3
                                     or any(channel < 0 or channel > 1 for channel in fill_rgb)):
            raise ValueError("底色无效")
        style = dict(font_family=str(font_family), bold=bool(bold), italic=bool(italic),
                     fill_color=list(fill_rgb) if fill_rgb is not None else None)
        source = self._page(number)
        retained_author = ""
        if replace_xref is not None:
            previous = source.load_annot(int(replace_xref))
            if (previous is None or previous.type[0] != pdf.PDF_ANNOT_FREE_TEXT
                    or previous.info.get("subject") != "PDF Studio 文字批注"):
                raise ValueError("文字批注已不存在，请重新选择")
            retained_author = previous.info.get("title", "")
            style["opacity"] = previous.opacity if previous.opacity >= 0 else 1.0
        visible = source.rect * source.derotation_matrix
        if not visible.contains(rect):
            raise ValueError("批注区域需完整位于页面内")
        self._check_freetext_fits(rect, text, fontsize, rgb, align, source.rotation)
        layer_data = self._render_freetext_appearance(
            source, rect, text, float(fontsize), rgb, align, style)
        with self._edit(pdf.PDF_PERM_ANNOTATE):
            page = self._page(number)
            if replace_xref is not None:
                previous = page.load_annot(int(replace_xref))
                if (previous is None or previous.type[0] != pdf.PDF_ANNOT_FREE_TEXT
                        or previous.info.get("subject") != "PDF Studio 文字批注"):
                    raise ValueError("文字批注已不存在，请重新选择")
                page.delete_annot(previous)
            annotation = page.add_freetext_annot(
                rect, text, fontsize=float(fontsize), fontname="china-s",
                text_color=rgb, border_width=0, fill_color=fill_rgb, align=align,
                rotate=page.rotation)
            annotation.set_info(subject="PDF Studio 文字批注", title=retained_author)
            annotation.set_opacity(float(style.get("opacity", 1.0)))
            if layer_data is None:
                annotation.update()
            else:
                self._set_freetext_appearance(
                    page, annotation, rect, text, float(fontsize), rgb, align,
                    style, layer_data)

    def editable_freetext_annotations(self, number):
        """Recognise plain text annotations authored by this editor after reopening."""
        result = []
        page = self._page(number)
        for annotation in page.annots() or ():
            if (annotation.type[0] != pdf.PDF_ANNOT_FREE_TEXT
                    or annotation.info.get("subject") != "PDF Studio 文字批注"):
                continue
            style = self._freetext_style(annotation)
            appearance = self._document.xref_get_key(annotation.xref, "DA")[1]
            size = re.search(r"([0-9.]+)\s+Tf", appearance)
            color = re.search(r"([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+rg", appearance)
            alignment = self._document.xref_get_key(annotation.xref, "Q")
            result.append(dict(
                xref=annotation.xref, rect=pdf.Rect(annotation.rect),
                text=annotation.info.get("content", ""),
                fontsize=max(6, min(72, float(size[1]))) if size else 12,
                color=tuple(float(v) for v in color.groups()) if color else (.19, .22, .27),
                align=int(alignment[1]) if alignment[0] == "int" else 0,
                font_family=style.get("font_family", "系统字体"),
                bold=bool(style.get("bold", False)),
                italic=bool(style.get("italic", False)),
                fill_color=tuple(style["fill_color"]) if style.get("fill_color") else None,
                opacity=annotation.opacity if annotation.opacity >= 0 else 1.0))
        return result

    @staticmethod
    def _check_freetext_fits(rect, text, fontsize, color, align, rotation):
        """Use MuPDF's actual appearance layout to reject clipped text."""
        with pdf.open() as scratch:
            page = scratch.new_page(width=max(rect.x1 + 10, 50),
                                    height=max(rect.y1 + 10, 50))
            annotation = page.add_freetext_annot(
                rect, text, fontsize=float(fontsize), fontname="china-s",
                text_color=color, align=align, rotate=rotation)
            normalize = lambda value: "".join(unicodedata.normalize("NFKC", value).split())
            if normalize(annotation.get_text()) != normalize(text):
                raise ValueError("文字超出批注框，请扩大区域或调小字号")

    @staticmethod
    def _freetext_style(annotation):
        marker = annotation.info.get("id", "")
        if not marker.startswith(PdfDocument.FREETEXT_STYLE_PREFIX):
            return {}
        encoded = marker[len(PdfDocument.FREETEXT_STYLE_PREFIX):]
        try:
            encoded += "=" * (-len(encoded) % 4)
            values = json.loads(base64.urlsafe_b64decode(encoded.encode()).decode("utf-8"))
            return values if isinstance(values, dict) else {}
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _render_freetext_appearance(page, rect, text, fontsize, color, align, style):
        if not (style.get("bold") or style.get("italic")
                or style.get("fill_color") is not None
                or style.get("font_family", "系统字体") != "系统字体"
                or float(style.get("opacity", 1.0)) < 1.0):
            # Keep the headless document API usable for ordinary PDF FreeText
            # annotations; Qt typesetting is only needed for styled UI drafts.
            return None
        from pdf_studio.core.page_text import render_page_text
        rect = pdf.Rect(rect)
        display_rect = rect * page.rotation_matrix
        layer_data = render_page_text(
            display_rect.width, display_rect.height, text, fontsize,
            style.get("font_family", "系统字体"), tuple(color),
            bool(style.get("bold")), bool(style.get("italic")), False,
            int(align), 0, (.2, .42, .8), style.get("fill_color"))
        return layer_data

    def _set_freetext_appearance(self, page, annotation, rect, text, fontsize, color, align,
                                  style, layer_data=None):
        owner = page.parent
        rect = pdf.Rect(rect)
        if layer_data is None:
            layer_data = self._render_freetext_appearance(
                page, rect, text, fontsize, color, align, style)
        if layer_data is None:
            annotation.update()
            return
        rotation = page.rotation
        before = set(page.get_contents())
        before_xobjects = {item[0] for item in page.get_xobjects()}
        with pdf.open(stream=layer_data, filetype="pdf") as layer:
            page.set_rotation(0)
            try:
                page.show_pdf_page(rect, layer, 0, rotate=rotation, overlay=True)
            finally:
                page.set_rotation(rotation)
        added_streams = set(page.get_contents()) - before
        xobjects = [item for item in page.get_xobjects()
                    if item[0] not in before_xobjects]
        wrapper_xrefs = {xref for xref, name, parent, _ in xobjects
                         if name.startswith("fzFrm") and parent == 0}
        # The outer form carries the rotation/placement matrix needed by the
        # annotation rectangle. Keep its nested page form for opacity edits.
        appearance = next(iter(wrapper_xrefs), None)
        if appearance is None:
            raise RuntimeError("无法生成文字批注外观")
        content_appearance = next((xref for xref, name, parent, _ in xobjects
                                   if name == "fullpage" and parent in wrapper_xrefs),
                                  appearance)
        for xref in added_streams:
            owner.update_stream(xref, b"")
        owner.xref_set_key(annotation.xref, "AP/N", f"{appearance} 0 R")
        payload = dict(font_family=style.get("font_family", "系统字体"),
                       bold=bool(style.get("bold")), italic=bool(style.get("italic")),
                       fill_color=style.get("fill_color"),
                       opacity=float(style.get("opacity", 1.0)))
        encoded = base64.urlsafe_b64encode(json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")).encode()).decode().rstrip("=")
        marker = self.FREETEXT_STYLE_PREFIX + encoded
        owner.xref_set_key(annotation.xref, "NM", pdf.get_pdf_str(marker))
        owner.xref_set_key(annotation.xref, "Contents", pdf.get_pdf_str(text))
        opacity = max(.05, min(1.0, float(style.get("opacity", 1.0))))
        resources = owner.xref_get_key(content_appearance, "Resources")
        if resources[0] == "xref":
            resource_xref = int(resources[1].split()[0])
            ext_state = owner.xref_get_key(resource_xref, "ExtGState/GSa")
            if ext_state[0] == "xref":
                ext_xref = int(ext_state[1].split()[0])
                ext_clone = owner.get_new_xref()
                owner.update_object(ext_clone, owner.xref_object(ext_xref))
                owner.xref_set_key(ext_clone, "ca", str(opacity))
                owner.xref_set_key(ext_clone, "CA", str(opacity))
                resources_clone = owner.get_new_xref()
                owner.update_object(resources_clone, owner.xref_object(resource_xref))
                owner.xref_set_key(resources_clone, "ExtGState/GSa",
                                   f"{ext_clone} 0 R")
                owner.xref_set_key(content_appearance, "Resources",
                                   f"{resources_clone} 0 R")

    def preview_freetext_annotation(self, number, rect, text, fontsize=12,
                                    color=(0.12, 0.16, 0.22), align=0, scale=1.0,
                                    replace_xref=None, font_family="系统字体",
                                    bold=False, italic=False, fill_color=None):
        """Render a serialized one-page scratch copy without changing the source PDF."""
        rect = pdf.Rect(rect)
        if not 6 <= float(fontsize) <= 72 or not text.strip():
            raise ValueError("请输入文字批注，并选择 6 到 72 磅的字号")
        source = self._page(number)
        style = dict(font_family=str(font_family), bold=bool(bold), italic=bool(italic),
                     fill_color=list(fill_color) if fill_color is not None else None)
        if replace_xref is not None:
            previous = source.load_annot(int(replace_xref))
            if previous is not None:
                style["opacity"] = previous.opacity if previous.opacity >= 0 else 1.0
        self._check_freetext_fits(rect, text, fontsize, tuple(color), align, source.rotation)
        layer_data = self._render_freetext_appearance(
            source, rect, text, fontsize, tuple(color), align, style)
        scratch = pdf.open()
        try:
            scratch.insert_pdf(self._document, from_page=number, to_page=number)
            page = scratch[0]
            if replace_xref is not None:
                previous = source.load_annot(replace_xref)
                if previous is not None:
                    annotation_id = previous.info.get("id")
                    for existing in list(page.annots() or ()):
                        if existing.info.get("id") == annotation_id:
                            page.delete_annot(existing)
            annotation = page.add_freetext_annot(
                rect, text, fontsize=float(fontsize), fontname="china-s",
                text_color=tuple(color), border_width=0,
                fill_color=tuple(fill_color) if fill_color is not None else None,
                align=align,
                rotate=page.rotation)
            annotation.set_opacity(float(style.get("opacity", 1.0)))
            if layer_data is None:
                annotation.update()
            else:
                self._set_freetext_appearance(
                    page, annotation, rect, text, fontsize, tuple(color), align,
                    style, layer_data)
            preview_data = scratch.tobytes(deflate=True)
        finally:
            scratch.close()
        # Rendering the live scratch object can use MuPDF's cached annotation
        # appearance. Reopen the serialized copy so preview and saved PDFs use
        # the same appearance transforms.
        with pdf.open(stream=preview_data, filetype="pdf") as preview_doc:
            page = preview_doc[0]
            display_rect = rect * page.rotation_matrix
            scale = max(.1, min(float(scale), 1600 / max(1, display_rect.width),
                                1200 / max(1, display_rect.height)))
            clip = display_rect & page.rect
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip,
                                   alpha=False, annots=True)

    def add_image(self, number, rect, path):
        self.add_image_bytes(number, rect, Path(path).read_bytes())

    def add_image_bytes(self, number, rect, data, rotate=0):
        """Embed image bytes as one undoable page object."""
        payload = bytes(data)
        if not payload:
            raise ValueError("图片内容为空")
        with self._edit():
            self._page(number).insert_image(
                pdf.Rect(rect), stream=payload, keep_proportion=True, rotate=rotate)

    def annotate(self, number, kind, rect=None, text="", points=None, style=None):
        with self._edit(pdf.PDF_PERM_ANNOTATE):
            page = self._page(number)
            if kind in ("highlight", "underline", "strikeout", "replace"):
                words = (self.text_selection_quads(number, points[0], points[1])
                         if points is not None else self.words_in(number, rect))
                if not words:
                    raise ValueError("选框中没有可标注的文字；扫描件不支持文字标注")
                methods = {"highlight": page.add_highlight_annot,
                           "underline": page.add_underline_annot,
                           "strikeout": page.add_strikeout_annot,
                           "replace": page.add_strikeout_annot}
                annotation = methods[kind](words)
            elif kind == "caret":
                annotation = page.add_caret_annot(pdf.Rect(rect).tl)
            elif kind == "note":
                annotation = page.add_text_annot(pdf.Rect(rect).tl, text)
            elif kind == "rectangle":
                annotation = page.add_rect_annot(pdf.Rect(rect))
            elif kind == "area_highlight":
                annotation = page.add_rect_annot(pdf.Rect(rect))
                annotation.set_colors(stroke=(1.0, .72, .05), fill=(1.0, .86, .12))
                annotation.set_opacity(.35)
            elif kind in ("line", "arrow"):
                if points is not None:
                    endpoints = [pdf.Point(point) for point in points]
                    if len(endpoints) != 2 or abs(endpoints[1] - endpoints[0]) < .01:
                        raise ValueError("请拖动确定线条的起点和终点")
                    annotation = page.add_line_annot(*endpoints)
                else:
                    area = pdf.Rect(rect)
                    annotation = page.add_line_annot(area.tl, area.br)
                if kind == "arrow":
                    annotation.set_line_ends(0, 4)
            elif kind == "ellipse":
                annotation = page.add_circle_annot(pdf.Rect(rect))
            elif kind == "ink":
                # PyMuPDF requires plain coordinate pairs here. page_point
                # returns pdf.Point objects, which look sequence-like but
                # are rejected by add_ink_annot in current PyMuPDF versions.
                stroke = [(float(point[0]), float(point[1])) for point in points]
                annotation = page.add_ink_annot([stroke])
            else:
                raise ValueError("未知批注类型")
            if kind in ("rectangle", "line", "arrow", "ellipse", "ink"):
                annotation.set_colors(stroke=(0.86, 0.18, 0.22))
                annotation.set_border(width=1.5)
            if kind in ("caret", "replace"):
                annotation.set_info(content=text, subject="插入文本" if kind == "caret" else "替换文本")
            if style:
                self._apply_annotation_style(annotation, style)
            if kind == "area_highlight":
                # Multiply keeps page text legible even with a full-opacity style.
                annotation.set_blendmode("Multiply")
            annotation.update()
            return annotation.xref

    @staticmethod
    def _apply_annotation_style(annotation, style):
        stroke = (tuple(float(c) for c in style["stroke"])
                  if "stroke" in style else None)
        fill_value = style.get("fill")
        fill = (tuple(float(c) for c in fill_value)
                if fill_value is not None else None)
        opacity = float(style["opacity"]) if "opacity" in style else None
        width = float(style["width"]) if "width" in style else None
        if ((stroke is not None and (len(stroke) != 3
                                     or any(not 0 <= c <= 1 for c in stroke)))
                or (fill is not None and (len(fill) != 3
                                          or any(not 0 <= c <= 1 for c in fill)))):
            raise ValueError("批注颜色无效")
        if ((opacity is not None and not .05 <= opacity <= 1)
                or (width is not None and not 0 <= width <= 20)):
            raise ValueError("批注不透明度或线宽超出范围")
        annotation_kind = annotation.type[1]
        if opacity is not None:
            annotation.set_opacity(opacity)
        if annotation_kind != "FreeText":
            fill_types = {"Square", "Circle", "Line", "Polygon", "PolyLine"}
            if stroke is not None:
                annotation.set_colors(stroke=stroke)
            if "fill" in style and annotation_kind in fill_types:
                # PyMuPDF treats None as a no-op. An empty color array removes the fill.
                annotation.set_colors(fill=fill if fill is not None else [])
            if width is not None and annotation_kind in {
                    "Square", "Circle", "Line", "Ink", "Polygon", "PolyLine"}:
                annotation.set_border(width=width)
        if "author" in style:
            annotation.set_info(title=str(style["author"]))

    def annotation_properties(self, number, xref):
        page = self._page(number)
        annotation = page.load_annot(int(xref))
        info, colors = annotation.info, annotation.colors
        stroke = colors.get("stroke") or (.86, .18, .22)
        fill = colors.get("fill") or None
        def rgb(value):
            if value is None:
                return None
            if len(value) == 1:
                return (value[0],) * 3
            if len(value) == 4:
                return tuple(1 - min(1, value[i] + value[3]) for i in range(3))
            return tuple(value[:3])
        return dict(stroke=rgb(stroke), fill=rgb(fill),
                    opacity=annotation.opacity if annotation.opacity >= 0 else 1,
                    width=max(0, annotation.border.get("width", 1)),
                    author=info.get("title", ""), content=info.get("content", ""),
                    kind=annotation.type[1])

    def update_annotation(self, number, xref, values):
        with self._edit(pdf.PDF_PERM_ANNOTATE):
            page = self._page(number)
            annotation = page.load_annot(int(xref))
            styled_freetext = (annotation.type[1] == "FreeText"
                               and annotation.info.get("subject") == "PDF Studio 文字批注")
            retained_style = self._freetext_style(annotation) if styled_freetext else None
            self._apply_annotation_style(annotation, values)
            if annotation.type[1] != "FreeText" and "content" in values:
                annotation.set_info(content=str(values["content"]))
            annotation.update()
            if styled_freetext:
                details = next((item for item in self.editable_freetext_annotations(number)
                                if item["xref"] == int(xref)), None)
                if details is None:
                    raise ValueError("文字批注样式无法恢复，请重新打开文档")
                retained_style = dict(retained_style or {})
                retained_style.setdefault("font_family", "系统字体")
                retained_style.setdefault("bold", False)
                retained_style.setdefault("italic", False)
                retained_style.setdefault("fill_color", None)
                if "opacity" in values:
                    retained_style["opacity"] = float(values["opacity"])
                self._set_freetext_appearance(
                    page, annotation, details["rect"], details["text"],
                    details["fontsize"], details["color"], details["align"],
                    retained_style)

    def redact(self, number, rects):
        """Permanently remove covered text and image pixels from the page."""
        rects = [pdf.Rect(r) for r in rects]
        if not rects:
            raise ValueError("请选择要遮盖的区域")
        with self._edit():
            self._page(number)
            redacted = self._redacted_snapshot(number, rects)
            previous = self._document
            self._document = redacted
            previous.close()

    def _redacted_snapshot(self, number, rects):
        """Apply redactions to the serialized document state used by preview."""
        scratch = pdf.open(stream=self._snapshot(), filetype="pdf")
        try:
            if scratch.is_encrypted and not scratch.authenticate(self._password):
                raise PermissionError("涂黑无法解锁当前 PDF")
            self._apply_redactions(scratch[int(number)], rects)
            return scratch
        except Exception:
            scratch.close()
            raise

    @staticmethod
    def _apply_redactions(page, rects):
        """Apply crop-relative redactions with a stable page coordinate space.

        PyMuPDF applies redaction annotations at the wrong visible position on
        cropped, rotated pages while the page rotation is active. Temporarily
        clear the rotation and keep the original CropBox so that the supplied
        rectangles remain in the page's visible, unrotated coordinate space.
        Keeping the CropBox also supports PDFs whose MediaBox has a negative
        or otherwise non-zero origin; PyMuPDF rejects some of those MediaBoxes
        as a temporary CropBox even though they are valid page boxes.
        """
        original_cropbox = pdf.Rect(page.cropbox)
        original_rotation = page.rotation
        page.set_rotation(0)
        try:
            for rect in rects:
                page.add_redact_annot(rect, fill=(0, 0, 0), cross_out=False)
            # Keep image pixels intact while painting the redaction fill over
            # the selected area. Blanking a page-sized background image makes
            # the selected region turn white before the black fill is drawn,
            # which is visible as a background color jump in the preview.
            # Vector objects are removed only when fully contained so a small
            # selection cannot erase a page-sized background path.
            page.apply_redactions(images=0, graphics=1, text=0)
        finally:
            page.set_cropbox(original_cropbox)
            page.set_rotation(original_rotation)

    def preview_redaction(self, number, rects, scale=1.0):
        """Render the exact redaction result on an isolated copy of one page."""
        rects = [pdf.Rect(rect) for rect in rects]
        if not rects:
            raise ValueError("请选择要遮盖的区域")
        if not 0 <= int(number) < self.page_count:
            raise ValueError("涂黑页面超出文档范围")
        scale = max(.1, min(float(scale), 1600 / max(1, self.page_size(number)[0]),
                             1200 / max(1, self.page_size(number)[1])))
        scratch = self._redacted_snapshot(int(number), rects)
        try:
            page = scratch[int(number)]
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
        finally:
            scratch.close()

    def compress_images(self, dpi=160, quality=75):
        if not 72 <= dpi <= 600 or not 20 <= quality <= 100:
            raise ValueError("分辨率需为 72–600 DPI，图片质量需为 20–100")
        with self._edit():
            self._document.rewrite_images(dpi_threshold=dpi + 1, dpi_target=dpi, quality=quality)

    @staticmethod
    def build_compressed_preview(data, dpi=160, quality=75, password="", page_number=0):
        """Compress an isolated PDF snapshot and return sizes plus page previews."""
        if not 72 <= int(dpi) <= 600 or not 20 <= int(quality) <= 100:
            raise ValueError("分辨率需为 72–600 DPI，图片质量需为 20–100")
        source_bytes = bytes(data)
        source = pdf.open(stream=source_bytes, filetype="pdf")
        try:
            if source.is_encrypted and not source.authenticate(password):
                raise PermissionError("压缩预览无法解锁当前 PDF")
            if not source.is_pdf or source.page_count < 1:
                raise ValueError("当前 PDF 没有可压缩的页面")
            if not source.permissions & pdf.PDF_PERM_MODIFY:
                raise PermissionError("此 PDF 不允许压缩图片")
            if not 0 <= int(page_number) < source.page_count:
                raise ValueError("预览页码超出范围")
            source_page_count = source.page_count
            source_preview = source[int(page_number)].get_pixmap(
                matrix=pdf.Matrix(.4, .4), alpha=False).tobytes("png")
            with tempfile.TemporaryDirectory(prefix="pdf-studio-compress-preview-") as directory:
                before_path = Path(directory) / "before.pdf"
                candidate_path = Path(directory) / "candidate.pdf"
                saved_path = Path(directory) / "saved.pdf"
                save_options = {
                    "garbage": 4, "deflate": True,
                    "encryption": pdf.PDF_ENCRYPT_KEEP,
                }
                # Match the child save worker's on-disk serialization, rather
                # than measuring an in-memory tobytes() representation.
                source.save(before_path, **save_options)
                before_size = before_path.stat().st_size
                source.rewrite_images(dpi_threshold=int(dpi) + 1, dpi_target=int(dpi),
                                      quality=int(quality))
                source.save(candidate_path, **save_options)
                compressed = candidate_path.read_bytes()
                source.close()

                # apply_compressed_pdf() opens the staged bytes as a fresh
                # document before the normal save worker serializes them.
                applied = pdf.open(stream=compressed, filetype="pdf")
                try:
                    if applied.is_encrypted and not applied.authenticate(password):
                        raise ValueError("压缩结果无法使用当前密码重新打开")
                    if applied.page_count != source_page_count:
                        raise ValueError("压缩结果的页数发生变化")
                    compressed_preview = applied[int(page_number)].get_pixmap(
                        matrix=pdf.Matrix(.4, .4), alpha=False).tobytes("png")
                    applied.save(saved_path, **save_options)
                    after_size = saved_path.stat().st_size
                finally:
                    applied.close()
        finally:
            if not source.is_closed:
                source.close()
        return {
            "pdf": compressed, "before_size": before_size,
            "after_size": after_size, "before_preview": source_preview,
            "after_preview": compressed_preview, "page_count": source_page_count,
        }

    def apply_compressed_pdf(self, data):
        """Replace document state with a verified compressed copy as one edit."""
        if self.is_signed:
            raise PermissionError("数字签名文档为只读；压缩会使现有签名失效")
        if not self._document.permissions & pdf.PDF_PERM_MODIFY:
            raise PermissionError("此 PDF 不允许压缩")
        candidate = pdf.open(stream=bytes(data), filetype="pdf")
        try:
            if candidate.is_encrypted and not candidate.authenticate(self._password):
                raise ValueError("压缩结果无法使用当前密码打开")
            if candidate.page_count != self.page_count:
                raise ValueError("压缩结果的页数与当前文档不符")
            with self._edit():
                old = self._document
                self._document = candidate
                candidate = None
                old.close()
        finally:
            if candidate is not None:
                candidate.close()

    def annotation_list(self):
        items = []
        labels = {"Text": "便签", "FreeText": "文字批注", "Highlight": "高亮",
                  "Underline": "下划线", "StrikeOut": "删除线", "Square": "矩形",
                  "Circle": "椭圆", "Line": "直线", "Ink": "手绘", "Caret": "插入符"}
        for page_number, page in enumerate(self._document):
            for annot in page.annots() or ():
                info = annot.info or {}
                content = info.get("content") or ""
                author = (info.get("title") or "").strip()
                kind = annot.type[1]
                replacement = kind == "StrikeOut" and info.get("subject") == "替换文本"
                type_label = "替换符" if replacement else labels.get(kind, "批注")
                items.append({
                    "page": page_number,
                    "xref": annot.xref,
                    "kind": kind,
                    "filter_kind": "Replace" if replacement else kind,
                    "type_label": type_label,
                    "author": author,
                    "content": content,
                    "rect": pdf.Rect(annot.rect),
                    "label": f"第 {page_number + 1} 页 · {type_label}"
                             + f" · {author or '未署名'}"
                             + (f" · {content[:50]}" if content else ""),
                })
        return items

    def remove_annotations(self, items):
        items = list(items)
        if not items:
            return
        with self._edit(pdf.PDF_PERM_ANNOTATE):
            for item in items:
                page = self._page(item["page"])
                annot = page.load_annot(item["xref"])
                if annot is not None:
                    page.delete_annot(annot)

    def move_annotation(self, number, xref, rect):
        """Move a movable annotation while keeping its size and metadata."""
        target = pdf.Rect(rect)
        with self._edit(pdf.PDF_PERM_ANNOTATE):
            page = self._page(number)
            annotation = page.load_annot(int(xref))
            if annotation is None:
                raise ValueError("批注已不存在，请重新选择")
            old = pdf.Rect(annotation.rect)
            if target.width <= 0 or target.height <= 0:
                raise ValueError("批注位置无效")
            visible = page.rect * page.derotation_matrix
            if not visible.contains(target):
                raise ValueError("批注需完整位于页面内")
            if abs(target.width - old.width) > .01 or abs(target.height - old.height) > .01:
                raise ValueError("当前批注只支持移动，不能改变大小")
            if abs(target.x0 - old.x0) < .01 and abs(target.y0 - old.y0) < .01:
                return False
            if annotation.type[1] not in {
                    "Text", "FreeText", "Caret", "Square", "Circle", "Stamp", "Popup"}:
                raise ValueError("当前批注类型暂不支持移动")
            annotation.set_rect(target)
            annotation.update()
            return True

    def form_fields(self):
        fields = []
        for page_number in range(self.page_count):
            fields.extend(self.form_fields_for_page(page_number))
        return fields

    def form_fields_for_page(self, number):
        page = self._page(number)
        fields = []
        for widget in page.widgets() or ():
            fields.append({
                "page": number,
                "xref": widget.xref,
                "name": widget.field_name or "",
                "label": widget.field_label or widget.field_name or "未命名字段",
                "value": widget.field_value,
                "type": widget.field_type,
                "type_name": widget.field_type_string,
                "options": list(widget.choice_values or ()),
                "rect": pdf.Rect(widget.rect),
                "read_only": bool(widget.field_flags & pdf.PDF_FIELD_IS_READ_ONLY),
                "button_states": widget.button_states() if widget.field_type in (
                    pdf.PDF_WIDGET_TYPE_CHECKBOX, pdf.PDF_WIDGET_TYPE_RADIOBUTTON,
                    pdf.PDF_WIDGET_TYPE_BUTTON) else {},
            })
        return fields

    def embedded_files(self):
        return [{"name": name, "size": self._document.embfile_info(name).get("size", 0)}
                for name in self._document.embfile_names()]

    def add_embedded_file(self, path):
        path = Path(path)
        data = path.read_bytes()
        if path.name in self._document.embfile_names():
            raise ValueError("文档中已有同名附件，请先删除旧附件或重命名本地文件")
        with self._edit():
            self._document.embfile_add(path.name, data, filename=path.name, ufilename=path.name)

    def extract_embedded_file(self, name):
        if not self._document.permissions & pdf.PDF_PERM_COPY:
            raise PermissionError("此 PDF 不允许提取附件")
        return self._document.embfile_get(name)

    def delete_embedded_file(self, name):
        with self._edit():
            self._document.embfile_del(name)

    def set_form_value(self, field_name, value, field_xref=None):
        """Update every appearance of a logical field in one transaction."""
        fields = [item for item in self.form_fields() if item["name"] == field_name]
        target = next((item for item in fields
                       if field_xref is None or item["xref"] == field_xref), None)
        if target is None:
            raise ValueError("找不到此表单字段")
        if any(item["read_only"] for item in fields):
            raise PermissionError("此表单字段为只读")
        field_type = target["type"]
        if any(item["type"] != field_type for item in fields):
            raise ValueError("同名表单字段的类型不一致，无法安全填写")
        buttons = (pdf.PDF_WIDGET_TYPE_CHECKBOX, pdf.PDF_WIDGET_TYPE_RADIOBUTTON)
        if field_type not in (*buttons, pdf.PDF_WIDGET_TYPE_TEXT,
                              pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX):
            raise ValueError("此表单字段类型暂不支持填写")
        desired = {}
        if field_type in buttons:
            states = target["button_states"].get("normal", [])
            on_state = next((state for state in states if state != "Off"), "Yes")
            selected = on_state if value not in (None, False, "", "Off", 0) else "Off"
            if field_type == pdf.PDF_WIDGET_TYPE_RADIOBUTTON and isinstance(value, str) and value != "Off":
                available = {s for item in fields for s in item["button_states"].get("normal", [])}
                if value not in available:
                    raise ValueError("所选值不在单选组选项中")
                selected = value
            for item in fields:
                available = item["button_states"].get("normal", [])
                desired[item["xref"]] = selected if selected in available else "Off"
        else:
            for item in fields:
                if field_type in (pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX):
                    if item["options"] and value not in item["options"]:
                        raise ValueError("所选值不在表单选项中")
                desired[item["xref"]] = value
        if all(item["value"] == desired[item["xref"]] for item in fields):
            return False
        with self._edit(pdf.PDF_PERM_FORM):
            # Off appearances first: setting a radio option may reset siblings.
            ordered = sorted(fields, key=lambda item: desired[item["xref"]] != "Off")
            for item in ordered:
                page = self._page(item["page"])
                widget = page.load_widget(item["xref"])
                widget.field_value = desired[item["xref"]]
                widget.update()
        return True

    def save_protected(self, output, user_password, owner_password=None):
        if self.is_signed:
            raise PermissionError("数字签名文档不能直接加密重写；请先另存未签名副本")
        if not user_password:
            raise ValueError("用户密码不能为空")
        destination = Path(output).resolve()
        if destination == self.path:
            raise ValueError("为避免误覆盖原件，请把加密 PDF 保存为新文件")
        owner_password = owner_password or user_password
        self._atomic_write(
            self._document,
            destination,
            encryption=pdf.PDF_ENCRYPT_AES_256,
            user_pw=user_password,
            owner_pw=owner_password,
        )
        replacement = pdf.open(destination)
        if not replacement.authenticate(user_password):
            replacement.close()
            raise ValueError("保存的加密文档无法使用设定密码打开")
        self._document.close()
        self._document = replacement
        self._password = user_password
        self.path = destination
        self._saved_revision = self._revision
        self._undo.clear()
        self._redo.clear()
        return destination

    def save_without_password(self, output, current_password):
        """Save an unencrypted copy after verifying the PDF's current password."""
        if self.is_signed:
            raise PermissionError("数字签名文档不能移除密码重写，以免破坏签名")
        if not self.is_encrypted:
            raise ValueError("当前文档没有打开密码")
        if not current_password or not self._document.authenticate(current_password):
            raise ValueError("原密码不正确")
        destination = Path(output).resolve()
        if destination == self.path:
            raise ValueError("为避免误覆盖原件，请把未加密 PDF 保存为新文件")
        self._atomic_write(self._document, destination, encryption=pdf.PDF_ENCRYPT_NONE)
        check = pdf.open(destination)
        try:
            if check.is_encrypted or check.page_count != self.page_count:
                raise ValueError("保存后的 PDF 校验失败")
        finally:
            check.close()
        return destination

    @staticmethod
    def _atomic_write(document, destination, *, resolve_destination=True, **options):
        destination = Path(destination).expanduser()
        destination = (destination.resolve() if resolve_destination
                       else destination.absolute())
        fd, temporary = tempfile.mkstemp(prefix=".pdf-studio-", suffix=".pdf", dir=destination.parent)
        os.close(fd)
        try:
            document.save(temporary, garbage=4, deflate=True, **options)
            with open(temporary, "rb") as handle:
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def save(self, output=None):
        destination = Path(output).resolve() if output else self.path
        if self.is_signed:
            if self.dirty:
                raise PermissionError("数字签名文档为只读，无法保存编辑")
            if destination == self.path:
                return destination
            if self.path is None or not self.path.is_file():
                raise ValueError("找不到数字签名原文件，无法保留签名另存")
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=".pdf-studio-signed-", suffix=".pdf", dir=destination.parent)
            os.close(descriptor)
            try:
                shutil.copyfile(self.path, temporary)
                with open(temporary, "rb") as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, destination)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            self.path = destination
            return destination
        self._atomic_write(self._document, destination, encryption=pdf.PDF_ENCRYPT_KEEP)
        self.path = destination
        self._saved_revision = self._revision
        return destination

    def mark_saved(self, output, revision):
        """Mark an externally staged snapshot saved without clearing undo history."""
        if self.is_signed:
            raise PermissionError("签名文档不通过重写快照保存")
        if int(revision) != self._revision:
            raise RuntimeError("保存期间文档发生修改，请重新保存")
        self.path = Path(output).resolve()
        self._saved_revision = self._revision
        return self.path

    def save_snapshot(self, output):
        """Write a local recovery copy without changing the open document path."""
        if self.is_signed:
            raise PermissionError("签名文档保持只读，不创建可误认为已签名的恢复副本")
        destination = Path(output).expanduser()
        if destination.is_symlink():
            raise ValueError("本地恢复副本不能写入符号链接")
        if self.path:
            source = Path(self.path).resolve()
            if (destination.resolve() == source or
                    (destination.exists() and self.path.exists()
                     and destination.samefile(self.path))):
                raise ValueError("本地恢复副本不能覆盖原始文件")
        self._atomic_write(
            self._document, destination, resolve_destination=False,
            encryption=pdf.PDF_ENCRYPT_KEEP)
        return destination.resolve()

    def mark_recovered(self):
        self._revision = 1
        self._saved_revision = 0
        self._next_revision = 2

    def close(self):
        if not self._document.is_closed:
            self._document.close()


def parse_pages(text: str, page_count: int) -> list[int]:
    """Parse one-based ranges such as '1, 3-5' without silent omissions."""
    result = []
    for part in text.replace('，', ',').split(','):
        bounds = part.strip().split('-')
        if len(bounds) > 2 or any(not b.strip().isdigit() for b in bounds):
            raise ValueError("页码格式示例：1,3-5")
        start, end = int(bounds[0]), int(bounds[-1])
        if not 1 <= start <= end <= page_count:
            raise ValueError(f"页码必须在 1 到 {page_count} 之间，且范围须递增")
        result.extend(range(start - 1, end))
    return list(dict.fromkeys(result))
