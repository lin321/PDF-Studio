"""Regression checks for named navigation targets during page splitting."""

from pathlib import Path
from tempfile import TemporaryDirectory
from decimal import Decimal
import os
import unittest

import pymupdf as pdf
import pikepdf

from pdf_studio.core.document import PdfDocument


class NamedDestinationSplitTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def make_source(self, path, *, rotation=0, crop=None, target=(450, 300),
                    layout="flat", destination_kind="xyz", encrypted=False,
                    permissions=None):
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.insert_text((100, 100), "Encrypted source content")
            if crop:
                page.set_cropbox(pdf.Rect(*crop))
            page.set_rotation(rotation)
            raw.new_page(width=600, height=800)
            raw[1].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(20, 20, 60, 60),
                                "page": 0, "to": pdf.Point(*target)})
            raw.set_toc([[1, "named target", 1,
                          {"kind": pdf.LINK_GOTO, "page": 0,
                           "to": pdf.Point(*target)}]])
            raw.save(path)

        with pikepdf.open(path) as parsed:
            page = parsed.pages[0].obj
            if destination_kind == "xyz":
                destination = pikepdf.Array([page, pikepdf.Name.XYZ,
                                             float(target[0]), float(target[1]), 1.25])
            elif destination_kind == "fit":
                destination = pikepdf.Array([page, pikepdf.Name.Fit])
            elif destination_kind == "null_xyz":
                destination = pikepdf.Array([page, pikepdf.Name.XYZ, None, 100, 0])
            elif destination_kind == "outside":
                destination = pikepdf.Array([page, pikepdf.Name.XYZ, -10, 10, 0])
            else:
                raise AssertionError(destination_kind)

            shared = parsed.make_indirect(destination)
            if layout == "legacy":
                parsed.Root.Dests = pikepdf.Dictionary(right=(
                    destination if destination_kind != "xyz" else
                    pikepdf.Array([page, pikepdf.Name.XYZ,
                                   float(target[0]), float(target[1]), 1.25])))
            elif layout == "wrapped":
                tree = pikepdf.NameTree.new(parsed)
                tree["right"] = pikepdf.Dictionary(D=shared)
                parsed.Root.Names = pikepdf.Dictionary(Dests=tree.obj)
            elif layout == "kids":
                leaves = []
                for name, value in (("left", pikepdf.Array([page, pikepdf.Name.XYZ,
                                                                100, 100, 0])),
                                    ("right", shared)):
                    leaves.append(parsed.make_indirect(pikepdf.Dictionary(
                        Names=pikepdf.Array([pikepdf.String(name), value]),
                        Limits=pikepdf.Array([pikepdf.String(name), pikepdf.String(name)]))))
                tree = parsed.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array(leaves)))
                parsed.Root.Names = pikepdf.Dictionary(Dests=tree)
            else:
                tree = pikepdf.NameTree.new(parsed)
                tree["left"] = pikepdf.Array([page, pikepdf.Name.XYZ, 100, 100, 0])
                tree["right"] = shared
                parsed.Root.Names = pikepdf.Dictionary(Dests=tree.obj)

            links = parsed.pages[1].Annots
            for annotation in links:
                if annotation.get("/Subtype") == pikepdf.Name.Link:
                    annotation["/Dest"] = pikepdf.String("right")
            outline = parsed.Root.Outlines.First
            if "/A" in outline:
                outline.A.D = pikepdf.String("right")
            else:
                outline.Dest = pikepdf.String("right")
            output = path.with_name(path.stem + "-rewritten.pdf")
            if encrypted:
                parsed.save(output, encryption=pikepdf.Encryption(
                    user="reader-password", owner="owner-password", R=6,
                    allow=pikepdf.Permissions(modify_other=permissions)))
            else:
                parsed.save(output)
        os.replace(output, path)

    @staticmethod
    def reopened_names(path):
        with pdf.open(path) as document:
            return document.resolve_names()

    def test_name_tree_and_legacy_targets_move_with_link_and_bookmark(self):
        for layout in ("flat", "kids", "wrapped", "legacy"):
            with self.subTest(layout=layout):
                source = self.root / f"{layout}.pdf"
                self.make_source(source, layout=layout)
                document = PdfDocument(source)
                pages = document.split_page_grid(0, vertical=[.5])
                self.assertEqual(pages, (0, 1))
                output = self.root / f"{layout}-split.pdf"
                document.save(output)
                document.close()

                names = self.reopened_names(output)
                if layout == "wrapped":
                    # MuPDF does not resolve a /D-wrapped named definition.
                    # Verify the actual PDF destination array and target page.
                    with pikepdf.open(output) as parsed:
                        wrapped = pikepdf.NameTree(parsed.Root.Names.Dests)["right"]
                        self.assertEqual(int(wrapped.D[0].objgen[0]),
                                         parsed.pages[1].objgen[0])
                else:
                    self.assertEqual(names["right"]["page"], 1)
                with pdf.open(output) as reopened:
                    if layout != "wrapped":
                        self.assertEqual(reopened[2].get_links()[0]["page"], 1)
                        self.assertEqual(reopened.get_toc(simple=False)[0][3]["page"], 1)
                with pikepdf.open(output) as parsed:
                    array = (parsed.Root.Dests.right if layout == "legacy" else
                             pikepdf.NameTree(parsed.Root.Names.Dests)["right"])
                    if layout == "wrapped":
                        array = array.D
                    self.assertEqual(str(array[1]), "/XYZ")
                    self.assertEqual(float(array[2]), 450)
                    self.assertEqual(float(array[3]), 300)
                    self.assertEqual(float(array[4]), 1.25)

    def test_crop_and_rotation_choose_regions_in_display_coordinates(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                source = self.root / f"cropped-{rotation}.pdf"
                with pdf.open() as raw:
                    page = raw.new_page(width=600, height=800)
                    page.set_cropbox(pdf.Rect(50, 100, 550, 700))
                    page.set_rotation(rotation)
                    display_targets = [
                        pdf.Point(page.rect.width * fraction, page.rect.height / 2)
                        for fraction in (.25, .75)]
                    pdf_targets = [target * ~page.rotation_matrix *
                                   ~page.transformation_matrix for target in display_targets]
                    raw.new_page(width=600, height=800)
                    raw[1].insert_link({"kind": pdf.LINK_GOTO,
                                        "from": pdf.Rect(20, 20, 60, 60),
                                        "page": 0, "to": display_targets[1]})
                    raw.set_toc([[1, "rotated named target", 1,
                                  {"kind": pdf.LINK_GOTO, "page": 0,
                                   "to": display_targets[1]}]])
                    raw.save(source)
                with pikepdf.open(source, allow_overwriting_input=True) as parsed:
                    page_obj = parsed.pages[0].obj
                    tree = pikepdf.NameTree.new(parsed)
                    for name, point in zip(("left", "right"), pdf_targets):
                        tree[name] = pikepdf.Array([page_obj, pikepdf.Name.XYZ,
                                                    point.x, point.y, 0])
                    parsed.Root.Names = pikepdf.Dictionary(Dests=tree.obj)
                    parsed.pages[1].Annots[0]["/Dest"] = pikepdf.String("right")
                    parsed.Root.Outlines.First["/Dest"] = pikepdf.String("right")
                    rewritten = source.with_name(source.stem + "-rewritten.pdf")
                    parsed.save(rewritten)
                os.replace(rewritten, source)
                document = PdfDocument(source)
                document.split_page_grid(0, vertical=[.5])
                output = self.root / f"cropped-{rotation}-split.pdf"
                document.save(output)
                document.close()
                names = self.reopened_names(output)
                self.assertEqual(names["left"]["page"], 0)
                self.assertEqual(names["right"]["page"], 1)
                with pdf.open(output) as reopened:
                    self.assertEqual(reopened[2].get_links()[0]["page"], 1)
                    self.assertEqual(reopened.get_toc(simple=False)[0][3]["page"], 1)

    def test_decimal_coordinates_and_live_navigation_refresh(self):
        source = self.root / "decimal.pdf"
        self.make_source(source)
        with pikepdf.open(source) as parsed:
            page = parsed.pages[0].obj
            tree = pikepdf.NameTree.new(parsed)
            tree["left"] = pikepdf.Array(
                [page, pikepdf.Name.XYZ, Decimal("100.25"),
                 Decimal("300.5"), Decimal("0.75")])
            tree["right"] = pikepdf.Array(
                [page, pikepdf.Name.XYZ, Decimal("450.25"),
                 Decimal("300.5"), Decimal("1.25")])
            parsed.pages[1].Annots[0]["/Dest"] = pikepdf.String("right")
            parsed.Root.Outlines.First["/Dest"] = pikepdf.String("right")
            parsed.Root.Names = pikepdf.Dictionary(Dests=tree.obj)
            rewritten = source.with_name("decimal-rewritten.pdf")
            parsed.save(rewritten)
        os.replace(rewritten, source)

        document = PdfDocument(source)
        self.assertEqual(document._document.resolve_names()["right"]["page"], 0)
        self.assertEqual(document._document[1].get_links()[0]["page"], 0)
        document.split_page_grid(0, vertical=[.5])
        self.assertEqual(document._document.resolve_names()["right"]["page"], 1)
        self.assertEqual(document._document[2].get_links()[0]["page"], 1)
        self.assertEqual(document._document.get_toc(simple=False)[0][3]["page"], 1)
        self.assertTrue(document.dirty)
        self.assertTrue(document.can_undo)
        self.assertFalse(document.can_redo)
        document.undo()
        self.assertTrue(document.can_redo)
        document.redo()
        self.assertEqual(document._document.resolve_names()["right"]["page"], 1)
        document.close()

    def test_undo_redo_and_failed_ambiguous_targets_keep_document_consistent(self):
        source = self.root / "history.pdf"
        self.make_source(source)
        document = PdfDocument(source)
        document.split_page_grid(0, vertical=[.5])
        document.undo()
        self.assertEqual(document.page_count, 2)
        self.assertEqual(document._document.resolve_names()["right"]["page"], 0)
        document.redo()
        output = self.root / "history-redone.pdf"
        document.save(output)
        document.close()
        self.assertEqual(self.reopened_names(output)["right"]["page"], 1)

        for kind in ("fit", "null_xyz", "outside"):
            with self.subTest(kind=kind):
                invalid = self.root / f"invalid-{kind}.pdf"
                self.make_source(invalid, destination_kind=kind)
                document = PdfDocument(invalid)
                with self.assertRaises(ValueError):
                    document.split_page_grid(0, vertical=[.5])
                self.assertEqual(document.page_count, 2)
                self.assertFalse(document.dirty)
                self.assertFalse(document.can_undo)
                document.close()

    def test_encrypted_named_destination_split_is_rejected_before_edit(self):
        protected = self.root / "protected.pdf"
        self.make_source(protected, encrypted=True, permissions=True)
        document = PdfDocument(protected)
        self.assertTrue(document.authenticate("reader-password"))
        self.assertTrue(document._document.needs_pass)
        original_bytes = protected.read_bytes()
        source_streams = [document._document.xref_stream(xref)
                          for xref in document._document[0].get_contents()]
        with self.assertRaisesRegex(ValueError, "加密 PDF"):
            document.split_page_grid(0, vertical=[.5])
        self.assertEqual(document.page_count, 2)
        self.assertEqual(source_streams, [
            document._document.xref_stream(xref)
            for xref in document._document[0].get_contents()])
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        document.close()
        self.assertEqual(protected.read_bytes(), original_bytes)
        with pikepdf.open(protected, password="reader-password") as reopened:
            self.assertTrue(reopened.is_encrypted)
            tree = pikepdf.NameTree(reopened.Root.Names.Dests)
            self.assertEqual(int(tree["right"][0].objgen[0]),
                             reopened.pages[0].objgen[0])
        with pdf.open(protected) as reopened:
            self.assertTrue(reopened.authenticate("owner-password"))

        restricted = self.root / "restricted.pdf"
        self.make_source(restricted, encrypted=True, permissions=False)
        document = PdfDocument(restricted)
        self.assertTrue(document.authenticate("reader-password"))
        with self.assertRaises(PermissionError):
            document.split_page_grid(0, vertical=[.5])
        self.assertEqual(document.page_count, 2)
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        document.close()


if __name__ == "__main__":
    unittest.main()
