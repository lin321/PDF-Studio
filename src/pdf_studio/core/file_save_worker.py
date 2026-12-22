"""Private child-process entry point for staging an atomic PDF save."""
import json
import os
from pathlib import Path
import sys
import tempfile

import pymupdf as pdf


def main():
    directory = Path(sys.argv[1])
    try:
        request = json.loads(sys.stdin.buffer.read())
        source = pdf.open(directory / "source.pdf")
        try:
            password = request.get("password", "")
            if source.is_encrypted and not source.authenticate(password):
                raise PermissionError("无法使用当前密码保存 PDF 副本")
            if source.page_count < 1:
                raise ValueError("PDF 没有可保存的页面")
            fd, temporary = tempfile.mkstemp(
                prefix=".pdf-studio-save-", suffix=".pdf", dir=directory)
            os.close(fd)
            try:
                source.save(temporary, garbage=4, deflate=True,
                            encryption=pdf.PDF_ENCRYPT_KEEP)
                with open(temporary, "rb") as handle:
                    os.fsync(handle.fileno())
                stage = directory / "result.pdf"
                os.replace(temporary, stage)
                report = {"page_count": source.page_count,
                          "size": stage.stat().st_size, "stage_file": stage.name}
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        finally:
            source.close()
        (directory / "report.json").write_text(json.dumps(report), encoding="utf-8")
        return 0
    except Exception as error:
        (directory / "report.json").write_text(
            json.dumps({"error": str(error)}, ensure_ascii=False), encoding="utf-8")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
