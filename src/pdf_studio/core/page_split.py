"""Display-oriented page divisions and PDF object placement."""

import base64
import json
import math
import re
from decimal import Decimal
from io import BytesIO

import pymupdf as pdf
import pikepdf


def split_regions(width, height, vertical, horizontal):
    def boundaries(length, positions):
        if not math.isfinite(length) or length < 1:
            raise ValueError("当前页面尺寸无效")
        cuts = sorted(float(value) for value in positions)
        if cuts and length < 40:
            raise ValueError("页面在此方向的尺寸太小，无法分割")
        if any(not 0 < value < 1 for value in cuts):
            raise ValueError("分割线必须在页面范围内")
        edges = [0, *(length * value for value in cuts), length]
        if any(end - start < 1 - 1e-6 for start, end in zip(edges, edges[1:])):
            raise ValueError("分割线过近或重合，每个分区的宽高至少为 1 磅")
        return edges

    columns = boundaries(width, vertical)
    rows = boundaries(height, horizontal)
    if len(columns) == len(rows) == 2:
        raise ValueError("请至少添加一条分割线")
    return [pdf.Rect(left, top, right, bottom)
            for top, bottom in zip(rows, rows[1:])
            for left, right in zip(columns, columns[1:])]


def copy_region_streams(document, page_xref, streams, text_objects, box, original):
    output = []
    for xref in streams:
        if xref in text_objects:
            values = dict(text_objects[xref])
            visible = values["rect"] & box
            if visible.is_empty:
                continue
            values["rect"] = list(visible - (box.x0, box.y0, box.x0, box.y0))
            header = base64.b64encode(json.dumps(values, ensure_ascii=False).encode())
            body = document.xref_stream(xref).split(b"\n", 1)[1]
            target = document.get_new_xref()
            document.update_object(target, "<<>>")
            document.update_stream(target, b"%PDFStudioText:" + header + b"\n" + body)
        elif original:
            target = xref
        else:
            target = document.get_new_xref()
            document.update_object(target, "<<>>")
            document.xref_copy(xref, target)
        output.append(f"{target} 0 R")
    if output:
        document.xref_set_key(page_xref, "Contents", f"[{' '.join(output)}]")


def annotation_groups(page, regions):
    document = page.parent
    groups = [[] for region in regions]
    bounds = {annot.xref: annot.rect * page.rotation_matrix for annot in page.annots()}
    bounds.update({widget.xref: widget.rect * page.rotation_matrix for widget in page.widgets()})
    bounds.update({link["xref"]: link["from"] for link in page.get_links() if link.get("xref")})
    references = page.annot_xrefs()
    owners = {}
    parents = {}
    for xref, kind, _name in references:
        if not xref:
            raise ValueError("页面包含无法定位的批注，请先检查页面")
        key = "Parent" if kind == pdf.PDF_ANNOT_POPUP else "IRT"
        value_type, value = document.xref_get_key(xref, key)
        if value_type == "xref":
            parents[xref] = int(value.split()[0])
        if xref in bounds:
            owners[xref] = max(range(len(regions)),
                               key=lambda index: (regions[index] & bounds[xref]).get_area())
    for xref, *_args in references:
        parent = xref
        visited = set()
        while parent in parents and parent not in visited:
            visited.add(parent)
            parent = parents[parent]
        groups[owners.get(parent, owners.get(xref, 0))].append(xref)
    return groups


def split_destinations(document, number, regions):
    """Keep the PDF-space XYZ coordinates and change only the page reference."""
    source_xref = document.page_xref(number)
    source_page = document[number]
    result = []

    def collect(item, outline=False):
        point = item.get("to")
        if (item.get("kind") != pdf.LINK_GOTO or item.get("page") != number
                or not item.get("xref") or not isinstance(point, pdf.Point)):
            return
        if outline:
            point = point * source_page.rotation_matrix
        target = next((index for index, region in enumerate(regions) if point in region), 0)
        if not target:
            return
        for key in ("Dest", "A/D"):
            value_type, value = document.xref_get_key(item["xref"], key)
            if value_type != "array":
                continue
            match = re.match(rf"\[\s*{source_xref}\s+\d+\s+R(\s*/XYZ.*)", value)
            if match:
                result.append((item["xref"], key, target, match.group(1)))
                return

    for entry in document.get_toc(simple=False):
        collect(entry[3], outline=True)
    for page in document:
        if page.first_link:
            for link in page.get_links():
                collect(link)
    return result


def _named_destination_definitions(root):
    definitions = {}

    def invalid():
        raise ValueError("命名目的地结构无效，无法安全分割页面")

    def identity(value):
        return value.objgen if value.is_indirect else None

    def owner_for(value, owner):
        return value if value.is_indirect else owner

    def add(name, value, owner):
        name = str(name)
        if name in definitions:
            invalid()
        definitions[name] = (value, owner_for(value, owner))

    def read_tree(node, owner, ancestors):
        if not isinstance(node, pikepdf.Dictionary):
            invalid()
        owner = owner_for(node, owner)
        key = identity(node)
        if key and key in ancestors:
            invalid()
        ancestors = ancestors | {key} if key else ancestors
        names, children = node.get("/Names", None), node.get("/Kids", None)
        if names is not None:
            if not isinstance(names, pikepdf.Array) or len(names) % 2:
                invalid()
            names_owner = owner_for(names, owner)
            for index in range(0, len(names), 2):
                if not isinstance(names[index], pikepdf.String):
                    invalid()
                add(names[index], names[index + 1], names_owner)
        if children is not None:
            if not isinstance(children, pikepdf.Array):
                invalid()
            for child in children:
                read_tree(child, owner_for(children, owner), ancestors)

    legacy = root.get("/Dests", None)
    if legacy is not None:
        if not isinstance(legacy, pikepdf.Dictionary):
            invalid()
        for name, value in legacy.items():
            add(str(name)[1:], value, owner_for(legacy, root))
    names = root.get("/Names", None)
    if names is not None and "/Dests" in names:
        read_tree(names["/Dests"], owner_for(names, root), set())
    return definitions


def _resolve_named_destination(value, owner, definitions, aliases=None):
    """Return a destination array and its indirect owner, following aliases."""
    aliases = set() if aliases is None else aliases

    def identity(item):
        return item.objgen if item.is_indirect else None

    if value.is_indirect:
        owner = value
    if isinstance(value, pikepdf.Dictionary):
        if "/D" not in value:
            raise ValueError("命名目的地结构无效，无法安全分割页面")
        key = identity(value)
        if key and key in aliases:
            raise ValueError("命名目的地包含循环引用，无法安全分割页面")
        return _resolve_named_destination(value["/D"], owner, definitions,
                                          aliases | {key} if key else aliases)
    if isinstance(value, (pikepdf.Name, pikepdf.String)):
        name = str(value)
        if isinstance(value, pikepdf.Name):
            name = name[1:]
        if name in aliases or name not in definitions:
            raise ValueError("命名目的地引用了不存在或循环的目标")
        destination, destination_owner = definitions[name]
        return _resolve_named_destination(destination, destination_owner, definitions,
                                          aliases | {name})
    if not isinstance(value, pikepdf.Array) or not value:
        raise ValueError("命名目的地结构无效，无法安全分割页面")
    return value, owner


def _named_destination_region(array, source, regions):
    def invalid():
        raise ValueError("命名目的地无法安全定位到分割后的页面；仅支持坐标明确的 XYZ 目标")

    if len(array) != 5 or str(array[1]) != "/XYZ":
        invalid()
    coordinates = []
    for value in array[2:4]:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            invalid()
        value = float(value)
        if not math.isfinite(value):
            invalid()
        coordinates.append(value)
    zoom = array[4]
    if zoom is not None:
        if isinstance(zoom, bool) or not isinstance(zoom, (int, float, Decimal)):
            invalid()
        if not math.isfinite(float(zoom)):
            invalid()
    point = pdf.Point(*coordinates) * source.transformation_matrix * source.rotation_matrix
    width, height = source.rect.width, source.rect.height
    if not (-1e-5 <= point.x <= width + 1e-5
            and -1e-5 <= point.y <= height + 1e-5):
        invalid()
    point.x = max(0, min(point.x, width - 1e-6))
    point.y = max(0, min(point.y, height - 1e-6))
    candidates = [index for index, region in enumerate(regions) if point in region]
    if len(candidates) != 1:
        invalid()
    return candidates[0]


def split_named_destinations(document, number, regions, password=""):
    """Preflight named destinations without editing the live document.

    Only coordinate-specific XYZ destinations on the source page can be mapped
    reliably to a split region. Other destinations remain unchanged; ambiguous
    source-page destinations fail before the edit transaction starts.
    """
    catalog = document.pdf_catalog()
    if all(document.xref_get_key(catalog, key)[0] == "null"
           for key in ("Dests", "Names/Dests")):
        return {}
    if document.is_encrypted or document.needs_pass:
        # Do not parse or round-trip encrypted name trees here. The encrypted
        # strings may fail decoding before pikepdf can update them safely.
        raise ValueError(
            "当前不支持分割含命名目的地结构的加密 PDF；文档未修改")
    source = document[number]
    source_xref = source.xref
    plans = {}
    seen_arrays = set()
    try:
        # Keep the source encryption on serialization; asking MuPDF to emit an
        # unencrypted copy changes later KEEP saves on this live document.
        data = document.tobytes(encryption=pdf.PDF_ENCRYPT_KEEP)
        with pikepdf.open(BytesIO(data), password=password) as parsed:
            definitions = _named_destination_definitions(parsed.Root)
            for name, (value, owner) in definitions.items():
                array, _owner = _resolve_named_destination(value, owner, definitions)
                page = array[0]
                if not isinstance(page, pikepdf.Dictionary) or page.objgen[0] != source_xref:
                    continue
                key = array.objgen if array.is_indirect else id(array)
                if key in seen_arrays:
                    continue
                seen_arrays.add(key)
                plans[name] = _named_destination_region(array, source, regions)
            return plans
    except (pikepdf.PdfError, TypeError, KeyError, AttributeError, IndexError) as error:
        raise ValueError("命名目的地结构无效，无法安全分割页面") from error


def apply_named_destinations(document, plans, pages, password=""):
    if not plans:
        return
    replacements = {}
    try:
        # Reparse after page insertion so a Catalog owner always reflects the
        # current document and cannot overwrite page-tree changes from the split.
        data = document.tobytes(encryption=pdf.PDF_ENCRYPT_KEEP)
        with pikepdf.open(BytesIO(data), password=password) as parsed:
            definitions = _named_destination_definitions(parsed.Root)
            seen_arrays = set()
            for name, destination in plans.items():
                value, owner = definitions[name]
                array, owner = _resolve_named_destination(value, owner, definitions)
                if destination == 0:
                    continue
                key = array.objgen if array.is_indirect else id(array)
                if key in seen_arrays:
                    continue
                seen_arrays.add(key)
                array[0] = parsed.pages[pages[destination]].obj
                if not owner.is_indirect:
                    raise ValueError("命名目的地缺少可安全更新的间接对象")
                replacements[owner.objgen[0]] = owner
            edits = [(xref, owner.copy().unparse().decode("ascii"))
                     for xref, owner in replacements.items()]
        for xref, value in edits:
            document.update_object(xref, value)
    except (pikepdf.PdfError, TypeError, KeyError, AttributeError, IndexError) as error:
        raise ValueError("命名目的地结构无效，无法安全分割页面") from error
