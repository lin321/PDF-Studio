from __future__ import annotations

from pathlib import Path
from dataclasses import replace
import os
import tempfile
import math

import pymupdf as pdf
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import fields, signers
from pyhanko.sign.signers.constants import DEFAULT_SIGNING_STAMP_STYLE
from pyhanko.sign.validation import validate_pdf_signature
from pyhanko_certvalidator import ValidationContext


def sign_pdf(input_path, output_path, certificate_path, password, page=0,
             box=(50, 50, 260, 115), reason="", signer_name="",
             field_name="", appearance=None, overwrite=False, display_box=None):
    """Create a visible CMS/PAdES signature using a local PKCS#12 keypair."""
    source = Path(input_path).resolve()
    destination = Path(output_path).resolve()
    certificate = Path(certificate_path).resolve()
    if source == destination:
        raise ValueError("数字签名必须另存为新文件，原文件不会被覆盖")
    if destination.exists() and not overwrite:
        raise FileExistsError("签名输出文件已存在")
    if not certificate.is_file():
        raise ValueError("找不到证书文件")
    name = field_name.strip() or signer_name.strip() or "Signature1"
    try:
        signer = signers.SimpleSigner.load_pkcs12(
            pfx_file=str(certificate), passphrase=password.encode("utf-8") if password else None
        )
    except Exception as exc:
        raise ValueError("无法读取证书。请检查是否为 PKCS#12/PFX 格式及其密码。") from exc
    if signer is None:
        raise ValueError("证书文件未包含可用的私钥")
    if not 0 <= page:
        raise ValueError("签名页码无效")
    with pdf.open(source) as document:
        if document.is_encrypted:
            raise ValueError("暂不支持对加密 PDF 直接签名，请先另存为未加密副本")
        if page >= document.page_count:
            raise ValueError("签名页码超出范围")
        if display_box is not None:
            try:
                values = tuple(float(value) for value in display_box)
                if len(values) != 4 or not all(math.isfinite(value) for value in values):
                    raise ValueError
                displayed = pdf.Rect(values)
            except (TypeError, ValueError) as exc:
                raise ValueError("签名框范围无效") from exc
            target = document[page]
            if displayed.is_empty or not target.rect.contains(displayed):
                raise ValueError("签名框需完整位于当前页面内")
            unrotated = displayed * target.derotation_matrix
            # This is an isolated file handle, never the editor's live document.
            # MuPDF omits the crop offset from its transformation matrix for
            # rotated pages. Querying at zero rotation retains that offset.
            target.set_rotation(0)
            box = tuple(unrotated * ~target.transformation_matrix)
    try:
        box = tuple(float(value) for value in box)
    except (TypeError, ValueError) as exc:
        raise ValueError("签名框范围无效") from exc
    if (len(box) != 4 or not all(math.isfinite(value) for value in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise ValueError("签名框范围无效")
    stamp_style = None
    appearance_text_params = None
    if appearance is not None:
        appearance = _normalise_signature_appearance(appearance)
        stamp_text = "Digitally signed by %(signer)s"
        if reason.strip():
            stamp_text += "\nReason: %(reason)s"
        stamp_text += "\nTimestamp: %(ts)s"
        stamp_style = replace(
            DEFAULT_SIGNING_STAMP_STYLE,
            border_width=appearance["border_width"],
            border_color=tuple(appearance["border_color"]),
            background_opacity=appearance["background_opacity"],
            text_box_style=replace(
                DEFAULT_SIGNING_STAMP_STYLE.text_box_style,
                font_size=appearance["font_size"],
                text_color=tuple(appearance["text_color"]),
            ),
            stamp_text=stamp_text,
        )
        appearance_text_params = {"reason": reason.strip()} if reason.strip() else {}
    signature = signers.PdfSigner(
        signers.PdfSignatureMetadata(
            field_name=name,
            reason=reason or None,
            name=signer_name or None,
            md_algorithm="sha256",
        ),
        signer=signer,
        stamp_style=stamp_style,
        new_field_spec=fields.SigFieldSpec(
            sig_field_name=name,
            on_page=page,
            box=box,
            readable_field_name="数字签名",
        ),
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".pdf-studio-sign-", suffix=".pdf", dir=destination.parent
    )
    os.close(descriptor)
    try:
        with source.open("rb") as original, open(temporary, "wb") as output:
            writer = IncrementalPdfFileWriter(original)
            signature.sign_pdf(
                writer, output=output, appearance_text_params=appearance_text_params
            )
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    except Exception:
        raise
    finally:
        Path(temporary).unlink(missing_ok=True)
    return destination


def _normalise_signature_appearance(appearance):
    if not isinstance(appearance, dict):
        raise ValueError("数字签名外观设置无效")
    try:
        font_size = int(appearance.get("font_size", 10))
        border_width = int(appearance.get("border_width", 2))
        background_opacity = float(appearance.get("background_opacity", 0.25))
        text_color = [float(value) for value in appearance.get("text_color", [0.14, 0.21, 0.29])]
        border_color = [float(value) for value in appearance.get("border_color", [0.38, 0.46, 0.55])]
    except (TypeError, ValueError) as exc:
        raise ValueError("数字签名外观设置无效") from exc
    if not 7 <= font_size <= 18:
        raise ValueError("签名文字字号需在 7 到 18 pt 之间")
    if not 0 <= border_width <= 8:
        raise ValueError("签名边框宽度需在 0 到 8 pt 之间")
    if not 0 <= background_opacity <= 1:
        raise ValueError("签名背景不透明度需在 0 到 1 之间")
    if any(len(color) != 3 or any(not 0 <= component <= 1 for component in color)
           for color in (text_color, border_color)):
        raise ValueError("签名颜色分量需在 0 到 1 之间")
    return {
        "font_size": font_size,
        "border_width": border_width,
        "background_opacity": background_opacity,
        "text_color": text_color,
        "border_color": border_color,
    }


def verify_signatures(path):
    """Report local cryptographic validity; never access the network."""
    from pyhanko.pdf_utils.reader import PdfFileReader

    results = []
    # Explicitly use an empty trust store so validation stays offline and does
    # not depend on platform-specific system trust-store APIs.
    context = ValidationContext(trust_roots=[], allow_fetching=False)
    with Path(path).open("rb") as source:
        reader = PdfFileReader(source)
        for embedded in reader.embedded_signatures:
            status = validate_pdf_signature(
                embedded,
                signer_validation_context=context,
                skip_diff=False,
            )
            certificate = embedded.signer_cert
            results.append({
                "field": embedded.field_name,
                "signer": certificate.subject.human_friendly if certificate else "未知签名者",
                "intact": bool(status.intact),
                "valid": bool(status.valid),
                "trusted": bool(status.trusted),
                "summary": status.summary(),
            })
    return results
