"""Private process entry point for isolated PDF compression."""
import json
from pathlib import Path
import sys

from pdf_studio.core.document import PdfDocument


def main():
    directory = Path(sys.argv[1])
    try:
        # Passwords travel over stdin, not process arguments or disk settings.
        request = json.loads(sys.stdin.buffer.read())
        result = PdfDocument.build_compressed_preview(
            (directory / "source.pdf").read_bytes(), request["dpi"],
            request["quality"], request.get("password", ""), request["page_number"])
        for key, name in (("pdf", "result.pdf"), ("before_preview", "before.png"),
                          ("after_preview", "after.png")):
            (directory / name).write_bytes(result.pop(key))
        (directory / "report.json").write_text(json.dumps(result), encoding="utf-8")
        return 0
    except Exception as error:
        (directory / "report.json").write_text(
            json.dumps({"error": str(error)}, ensure_ascii=False), encoding="utf-8")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
