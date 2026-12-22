"""Page resizing helpers that preserve live PDF objects."""

from io import BytesIO
import base64
import json
import math
import re

import pikepdf


TEXT_MARKER = b"%PDFStudioText:"


def _inherited(obj, key, default):
    while obj is not None:
        if key in obj:
            return obj[key]
        obj = obj.get('/Parent')
    return default


def _numbers(values):
    result = [float(value) for value in values]
    if not all(math.isfinite(value) for value in result):
        raise ValueError('页面包含无效坐标，无法调整尺寸')
    return result


def _array(values):
    return pikepdf.Array(list(values))


def _matrix_command(matrix):
    return (' '.join(f'{value:.12g}' for value in matrix) + ' cm\n').encode('ascii')


def _transform_text_stream(owner, stream, source_box, target_box, matrix, unit,
                           prefix=b'', suffix=b''):
    data = stream.read_bytes()
    if not data.startswith(TEXT_MARKER):
        return stream
    header, body = data.split(b'\n', 1)
    values = json.loads(base64.b64decode(header[len(TEXT_MARKER):], validate=True))
    scale, _, _, _, dx, dy = matrix
    shift_x = unit * (scale * source_box[0] + dx - target_box[0])
    shift_y = unit * (target_box[3] - scale * source_box[3] - dy)
    x0, y0, x1, y1 = values['rect']
    values['rect'] = [x0 * scale + shift_x, y0 * scale + shift_y,
                      x1 * scale + shift_x, y1 * scale + shift_y]
    for key in ('fontsize', 'border_width'):
        if key in values:
            values[key] = float(values[key]) * scale
    encoded = base64.b64encode(json.dumps(values, ensure_ascii=False).encode())
    return owner.make_stream(TEXT_MARKER + encoded + b'\n' + prefix + body + suffix)


def _transform_contents(owner, page, crop, target, matrix, unit, fit):
    contents = page.obj.get('/Contents', pikepdf.Array())
    streams = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
    if not fit:
        return [_transform_text_stream(owner, stream, crop, target, matrix, unit)
                for stream in streams]
    clip = (f'{crop[0]:.12g} {crop[1]:.12g} '
            f'{crop[2]-crop[0]:.12g} {crop[3]-crop[1]:.12g} re W n\n').encode()
    prefix = b'q\n' + _matrix_command(matrix) + clip
    suffix = b'\nQ\n'
    has_managed = any(stream.read_bytes().startswith(TEXT_MARKER) for stream in streams)
    state_operators = {
        'cm', 'W', 'W*', 'gs', 'CS', 'cs', 'SC', 'SCN', 'sc', 'scn',
        'G', 'g', 'RG', 'rg', 'K', 'k', 'w', 'J', 'j', 'M', 'd', 'ri', 'i',
        'Tc', 'Tw', 'Tz', 'TL', 'Tf', 'Tr', 'Ts',
    }

    def check_balanced(data):
        depth = 0
        for instruction in pikepdf.parse_content_stream(owner.make_stream(data)):
            operation = str(instruction.operator)
            if has_managed and depth == 0 and operation in state_operators:
                raise ValueError(
                    '当前页面的文字对象共享外部绘制状态，暂不能按比例适配；'
                    '请使用原尺寸裁切或留白')
            depth += (operation == 'q') - (operation == 'Q')
            if depth < 0:
                raise ValueError('页面图形状态不平衡，无法按比例适配')
        if depth:
            raise ValueError('页面图形状态不平衡，无法按比例适配')

    output, group = [], []

    def flush():
        if group:
            check_balanced(b'\n'.join(stream.read_bytes() for stream in group))
            output.extend([owner.make_stream(prefix), *group, owner.make_stream(suffix)])
            group.clear()

    # Managed text gets its own complete transform. Replacing its body with
    # freshly laid-out text then uses the new page coordinates directly.
    # Ordinary streams stay grouped so graphics state can cross stream edges.
    for stream in streams:
        data = stream.read_bytes()
        if data.startswith(TEXT_MARKER):
            flush()
            check_balanced(data)
            output.append(_transform_text_stream(
                owner, stream, crop, target, matrix, unit, prefix, suffix))
        else:
            group.append(stream)
    flush()
    return output


def _scale_default_appearance(value, scale):
    pattern = r'(?P<font>/[^\s]+)\s+(?P<size>[+-]?(?:\d+(?:\.\d*)?|\.\d+))\s+Tf\b'
    return pikepdf.String(re.sub(
        pattern,
        lambda match: f"{match['font']} {float(match['size']) * scale:.10g} Tf",
        str(value)))


def _transform_annotation(annotation, matrix, default_appearance=None):
    scale, _, _, _, dx, dy = matrix

    def points(values):
        values = _numbers(values)
        if len(values) % 2:
            raise ValueError('页面批注的坐标数量无效')
        return _array(value * scale + (dx if index % 2 == 0 else dy)
                      for index, value in enumerate(values))

    for key in ('/Rect', '/QuadPoints', '/L', '/Vertices', '/CL'):
        if key in annotation:
            annotation[key] = points(annotation[key])
    if '/InkList' in annotation:
        annotation.InkList = _array(points(stroke) for stroke in annotation.InkList)
    if '/RD' in annotation:
        annotation.RD = _array(value * scale for value in _numbers(annotation.RD))
    for key in ('/LL', '/LLE', '/LLO'):
        if key in annotation:
            annotation[key] = float(annotation[key]) * scale
    if '/BS' in annotation:
        border = pikepdf.Dictionary(annotation.BS)
        if '/W' in border:
            border.W = float(border.W) * scale
        if '/D' in border:
            border.D = _array(value * scale for value in _numbers(border.D))
        annotation.BS = border
    if '/Border' in annotation:
        border = list(annotation.Border)
        border[:3] = [float(value) * scale for value in border[:3]]
        if len(border) > 3:
            border[3] = _array(float(value) * scale for value in border[3])
        annotation.Border = _array(border)
    appearance = _inherited(annotation, '/DA', default_appearance)
    if appearance is not None:
        annotation.DA = _scale_default_appearance(appearance, scale)


def _transform_destinations(owner, transforms):
    def destination(value):
        if not isinstance(value, pikepdf.Array) or len(value) < 2:
            return
        target = value[0]
        if not isinstance(target, pikepdf.Dictionary) or target.objgen not in transforms:
            return
        scale, _, _, _, dx, dy = transforms[target.objgen]
        kind = str(value[1])
        if kind == '/XYZ' and len(value) >= 5:
            if value[2] is not None:
                value[2] = float(value[2]) * scale + dx
            if value[3] is not None:
                value[3] = float(value[3]) * scale + dy
            if value[4] is not None and float(value[4]) > 0:
                value[4] = float(value[4]) / scale
        elif kind in ('/FitH', '/FitBH') and len(value) >= 3 and value[2] is not None:
            value[2] = float(value[2]) * scale + dy
        elif kind in ('/FitV', '/FitBV') and len(value) >= 3 and value[2] is not None:
            value[2] = float(value[2]) * scale + dx
        elif kind == '/FitR' and len(value) >= 6:
            for index in range(2, 6):
                value[index] = float(value[index]) * scale + (dx if index % 2 == 0 else dy)

    for root in list(owner.objects):
        pending = [root]
        while pending:
            item = pending.pop()
            if isinstance(item, pikepdf.Array):
                destination(item)
                children = list(item)
            elif isinstance(item, (pikepdf.Dictionary, pikepdf.Stream)):
                children = list(item.values())
            else:
                continue
            pending.extend(child for child in children
                           if isinstance(child, (pikepdf.Array, pikepdf.Dictionary))
                           and not child.is_indirect)


def _validate_widget_references(owner):
    acroform = owner.Root.get('/AcroForm', {})
    pending = list(acroform.get('/Fields', ()))
    reachable = set()
    while pending:
        field = pending.pop()
        if field.is_indirect:
            identity = field.objgen
            if identity in reachable:
                continue
            reachable.add(identity)
        pending.extend(field.get('/Kids', ()))
    orphaned = []
    for page_number, page in enumerate(owner.pages):
        for annotation in page.obj.get('/Annots', ()):
            if (str(annotation.get('/Subtype', '')) == '/Widget'
                    and annotation.objgen not in reachable):
                orphaned.append((page_number + 1, str(annotation.get('/T', ''))))
    if orphaned:
        raise ValueError(
            '当前 PDF 的表单字段与页面控件未正确关联；调整尺寸后可能丢失字段。'
            '请先在可修复表单结构的软件中另存后重试')


def resize_pages(data, password, numbers, width, height, alignment, content_mode,
                 progress_callback=None):
    """Return a modified isolated PDF snapshot; the caller commits it atomically."""
    with pikepdf.open(BytesIO(data), password=password) as owner:
        if content_mode == 'fit':
            _validate_widget_references(owner)
        if content_mode == 'fit' and '/XFA' in owner.Root.get('/AcroForm', {}):
            raise ValueError('动态 XFA 表单暂不支持按比例适配，请使用原尺寸裁切或留白')
        transforms = {}
        for ordinal, number in enumerate(numbers, 1):
            page = owner.pages[number]
            old = _numbers(page.mediabox)
            crop = _numbers(page.cropbox)
            crop = [max(old[0], crop[0]), max(old[1], crop[1]),
                    min(old[2], crop[2]), min(old[3], crop[3])]
            unit = float(page.obj.get('/UserUnit', 1))
            if (not math.isfinite(unit) or unit <= 0
                    or crop[2] <= crop[0] or crop[3] <= crop[1]):
                raise ValueError('当前页面的可见尺寸无效')
            if content_mode == 'fit' and abs(unit - 1) > 1e-9:
                raise ValueError('当前 PDF 使用特殊页面单位，暂不能按比例适配；请使用原尺寸裁切或留白')
            rotation = int(_inherited(page.obj, '/Rotate', 0)) % 360
            if rotation not in (0, 90, 180, 270):
                raise ValueError('页面旋转角度无效，无法调整页面尺寸')
            target_width, target_height = (
                (height / unit, width / unit) if rotation in (90, 270)
                else (width / unit, height / unit))
            if content_mode == 'fit':
                target = [old[0], old[1], old[0] + target_width, old[1] + target_height]
                scale = min(target_width / (crop[2] - crop[0]),
                            target_height / (crop[3] - crop[1]))
                left = ((target_width - scale * (crop[2] - crop[0])) / 2
                        if alignment == 'center' else 0)
                bottom = ((target_height - scale * (crop[3] - crop[1])) / 2
                          if alignment == 'center' else 0)
                matrix = [scale, 0, 0, scale,
                          target[0] + left - crop[0] * scale,
                          target[1] + bottom - crop[1] * scale]
                transforms[page.obj.objgen] = matrix
                for annotation in page.obj.get('/Annots', ()):
                    if str(annotation.get('/Subtype', '')) in (
                            '/3D', '/RichMedia', '/Screen', '/Movie'):
                        raise ValueError(
                            '当前页面包含动态媒体，暂不能按比例适配；请使用原尺寸裁切或留白')
                    if ('/Rect' in annotation
                            and str(annotation.get('/Subtype', '')) != '/Popup'
                            and not int(annotation.get('/F', 0)) & 3):
                        rect = _numbers(annotation.Rect)
                        if rect[2] > rect[0] and rect[3] > rect[1] and (
                                rect[0] < crop[0] - .001 or rect[1] < crop[1] - .001
                                or rect[2] > crop[2] + .001 or rect[3] > crop[3] + .001):
                            raise ValueError(
                                '批注、链接或表单跨越原裁剪边界，暂不能按比例适配；'
                                '请使用原尺寸裁切或留白')
                    default = owner.Root.get('/AcroForm', {}).get('/DA')
                    _transform_annotation(annotation, matrix, default)
            else:
                left = (old[0] + (old[2] - old[0] - target_width) / 2
                        if alignment == 'center' else old[0])
                bottom = (old[1] + (old[3] - old[1] - target_height) / 2
                          if alignment == 'center' else old[1])
                target = [left, bottom, left + target_width, bottom + target_height]
                matrix = [1, 0, 0, 1, 0, 0]
            streams = _transform_contents(
                owner, page, crop, target, matrix, unit, content_mode == 'fit')
            page.obj.Contents = _array(streams)
            page.obj.MediaBox = _array(target)
            page.obj.CropBox = _array(target)
            for key in ('/BleedBox', '/TrimBox', '/ArtBox'):
                if key in page.obj:
                    del page.obj[key]
            if progress_callback is not None and progress_callback(ordinal, len(numbers)) is False:
                raise InterruptedError('已取消页面尺寸调整')
        if transforms:
            _transform_destinations(owner, transforms)
        output = BytesIO()
        owner.save(output, encryption=True if owner.is_encrypted else False)
        return output.getvalue()
