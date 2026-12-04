"""Generate rich multi-page demo PDFs with editable elements and every watermark type."""

from __future__ import annotations

import io
import os

import pikepdf
import pymupdf
from PIL import Image, ImageDraw, ImageFont


def _make_logo_png(width: int = 180, height: int = 90) -> bytes:
    img = Image.new("RGB", (width, height), (240, 245, 255))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, width - 2, height - 2], radius=10, fill=(37, 99, 235))
    d.ellipse([16, 20, 64, 68], fill=(250, 204, 21))
    d.text((76, 34), "ACME CORP", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_watermark_png(width: int = 260, height: int = 100) -> bytes:
    img = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([6, 6, width - 6, height - 6], radius=10, outline=(220, 38, 38, 120), width=4)
    d.text((52, 42), "DO NOT COPY - IMAGE WM", fill=(220, 38, 38, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_demo_pdf(out_path: str) -> str:
    """Create a 2-page PDF containing normal editable content plus 5 distinct watermark layers."""
    tmp_base = out_path + ".base.pdf"
    doc = pymupdf.open()

    logo_bytes = _make_logo_png()
    wm_img_bytes = _make_watermark_png()

    # Create an OCG layer for Layer Watermark
    ocg_xref = doc.add_ocg("Watermark_Draft_Layer", on=True)

    for pno in range(2):
        page = doc.new_page(width=595, height=842)
        # Header banner vector
        sh = page.new_shape()
        sh.draw_rect(pymupdf.Rect(40, 36, 555, 96))
        sh.finish(color=(0.15, 0.39, 0.92), fill=(0.94, 0.96, 1.0), width=1.5)
        sh.commit()

        # Logo image
        page.insert_image(pymupdf.Rect(52, 46, 152, 86), stream=logo_bytes)

        # Editable headings & body text
        page.insert_text((170, 62), f"Quarterly Engineering Report - Page {pno + 1}", fontsize=16, fontname="hebo", color=(0.07, 0.09, 0.15))
        page.insert_text((170, 82), "Editable Document Title, Table, Graphics, Forms & Annotations", fontsize=10, fontname="helv", color=(0.3, 0.35, 0.45))

        page.insert_text((45, 130), "1. Executive Summary", fontsize=13, fontname="hebo", color=(0.1, 0.1, 0.15))
        body = (
            "This document demonstrates OmniPDF Studio's full-element editing and structural "
            "watermark removal. Double-click any text block to modify words, font, size, or color."
        )
        page.insert_textbox(pymupdf.Rect(45, 145, 550, 210), body, fontsize=11, fontname="helv", color=(0.12, 0.14, 0.18))

        # Vector chart/table box
        table_sh = page.new_shape()
        table_sh.draw_rect(pymupdf.Rect(45, 225, 550, 325))
        table_sh.draw_line(pymupdf.Point(45, 255), pymupdf.Point(550, 255))
        table_sh.draw_line(pymupdf.Point(240, 225), pymupdf.Point(240, 325))
        table_sh.finish(color=(0.25, 0.32, 0.45), fill=(0.98, 0.98, 0.99), width=1.0)
        table_sh.commit()

        page.insert_text((58, 244), "Metric", fontsize=11, fontname="hebo", color=(0.1, 0.15, 0.25))
        page.insert_text((255, 244), "Q4 Value", fontsize=11, fontname="hebo", color=(0.1, 0.15, 0.25))
        page.insert_text((58, 278), "Latency Reduction", fontsize=10.5, fontname="helv", color=(0.15, 0.15, 0.2))
        page.insert_text((255, 278), "42.5%", fontsize=10.5, fontname="helv", color=(0.05, 0.5, 0.2))
        page.insert_text((58, 304), "Throughput Gain", fontsize=10.5, fontname="helv", color=(0.15, 0.15, 0.2))
        page.insert_text((255, 304), "3.2x", fontsize=10.5, fontname="helv", color=(0.05, 0.5, 0.2))

        if pno == 0:
            # Interactive Form Widgets
            page.insert_text((45, 365), "Reviewer Name:", fontsize=11, fontname="helv", color=(0.1, 0.1, 0.15))
            w_txt = pymupdf.Widget()
            w_txt.field_name = "reviewer_name"
            w_txt.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            w_txt.rect = pymupdf.Rect(145, 348, 360, 372)
            w_txt.field_value = "Alice Morgan"
            w_txt.text_fontsize = 11
            page.add_widget(w_txt)

            page.insert_text((390, 365), "Approved:", fontsize=11, fontname="helv", color=(0.1, 0.1, 0.15))
            w_chk = pymupdf.Widget()
            w_chk.field_name = "approved_flag"
            w_chk.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
            w_chk.rect = pymupdf.Rect(455, 350, 473, 368)
            w_chk.field_value = True
            page.add_widget(w_chk)

            # Sticky Note Annotation
            note = page.add_text_annot(pymupdf.Point(515, 355), "Verify Q4 numbers before final export.")
            note.set_info(title="Editor Note", content="Verify Q4 numbers before final export.")
            note.update()

        # Watermark 1: OCG Layer diagonal text
        page.insert_text(
            (110, 620),
            "DRAFT COPY - LAYER WATERMARK",
            fontsize=24,
            fontname="hebo",
            color=(0.75, 0.78, 0.85),
            morph=(pymupdf.Point(110, 620), pymupdf.Matrix(30)),
            oc=ocg_xref,
        )

        # Watermark 2: Inline semi-transparent diagonal text
        page.insert_text(
            (150, 480),
            "CONFIDENTIAL",
            fontsize=46,
            fontname="hebo",
            color=(0.82, 0.25, 0.25),
            fill_opacity=0.28,
            morph=(pymupdf.Point(150, 480), pymupdf.Matrix(42)),
        )

        # Watermark 3: Repeated Embedded Image Watermark
        page.insert_image(pymupdf.Rect(330, 680, 545, 765), stream=wm_img_bytes)

        # Watermark 4: Stamp Annotation
        stamp = page.add_stamp_annot(pymupdf.Rect(45, 690, 215, 740), stamp=0)
        stamp.set_info(title="Watermark", content="INTERNAL WATERMARK")
        stamp.set_opacity(0.65)
        stamp.update()

    doc.save(tmp_base, deflate=True)
    doc.close()

    # Watermark 5: Add a shared Form XObject watermark across all pages via pikepdf
    with pikepdf.open(tmp_base) as pdf:
        wm_stream = pdf.make_stream(
            b"q 0.88 0.88 0.88 rg /FWM 34 Tf BT 0.707 0.707 -0.707 0.707 130 220 Tm (SAMPLE XOBJECT) Tj ET Q"
        )
        wm_stream[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
        wm_stream[pikepdf.Name("/Subtype")] = pikepdf.Name("/Form")
        wm_stream[pikepdf.Name("/BBox")] = pikepdf.Array([0, 0, 595, 842])
        wm_font = pikepdf.Dictionary(
            {
                "/Type": pikepdf.Name("/Font"),
                "/Subtype": pikepdf.Name("/Type1"),
                "/BaseFont": pikepdf.Name("/Helvetica-Bold"),
            }
        )
        wm_stream[pikepdf.Name("/Resources")] = pikepdf.Dictionary({"/Font": pikepdf.Dictionary({"/FWM": wm_font})})
        wm_ref = pdf.make_indirect(wm_stream)

        for page in pdf.pages:
            if "/Resources" not in page:
                page["/Resources"] = pikepdf.Dictionary()
            res = page["/Resources"]
            if "/XObject" not in res:
                res["/XObject"] = pikepdf.Dictionary()
            xobjs = res["/XObject"]
            xobjs[pikepdf.Name("/WMForm")] = wm_ref
            insts = pikepdf.parse_content_stream(page)
            insts.append(pikepdf.ContentStreamInstruction([pikepdf.Name("/WMForm")], pikepdf.Operator("Do")))
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(insts))

        pdf.docinfo["/Title"] = "OmniPDF Studio Demo Document"
        pdf.docinfo["/Author"] = "OmniPDF Studio"
        pdf.save(out_path)

    if os.path.exists(tmp_base):
        os.remove(tmp_base)
    return out_path


def _find_ttf_font(candidates: list[str]) -> str | None:
    """Locate a TTF font across Windows, Linux, and macOS system font directories."""
    dirs = [
        os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts"),
        "/usr/share/fonts/truetype/dejavu",
        "/usr/share/fonts/truetype/liberation",
        "/usr/share/fonts/truetype/freefont",
        "/usr/share/fonts/truetype",
        "/System/Library/Fonts",
        "/Library/Fonts",
    ]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for fname in candidates:
            fpath = os.path.join(d, fname)
            if os.path.isfile(fpath):
                return fpath
    return None


def generate_scanned_demo_pdf(out_path: str) -> str:
    """Create a rasterized scanned PDF with a baked-in semi-transparent red watermark."""
    w, h = 1190, 1684
    base = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(base)

    # Load clean sans-serif font cross-platform
    font_lg = font_md = None
    bold_ttf = _find_ttf_font(["arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "DejaVuSans.ttf"])
    reg_ttf = _find_ttf_font(["arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"]) or bold_ttf
    if bold_ttf:
        font_lg = ImageFont.truetype(bold_ttf, 44)
    if reg_ttf:
        font_md = ImageFont.truetype(reg_ttf, 28)

    draw.text((90, 120), "SCANNED CONTRACT AGREEMENT", fill=(18, 22, 28, 255), font=font_lg)
    lines = [
        "1. Scope of Services: All deliverables shall be verified prior to release.",
        "2. Confidentiality: Proprietary design documents remain client property.",
        "3. Inspection & OCR: Use OmniPDF Tint Remover and OCR to clean and edit.",
        "4. Authorized Signatory: _____________________________________________",
    ]
    y = 240
    for ln in lines:
        draw.text((90, y), ln, fill=(22, 26, 32, 255), font=font_md)
        y += 85

    # Semi-transparent red watermark overlay baked directly into pixels
    overlay = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    od = ImageDraw.Draw(overlay)
    wm_font = ImageFont.truetype(bold_ttf, 110) if bold_ttf else font_lg
    od.text((160, 520), "WATERMARK", fill=(220, 45, 45, 95), font=wm_font)
    od.rectangle([130, 480, 1020, 680], outline=(220, 45, 45, 95), width=10)

    composed = Image.alpha_composite(base, overlay).convert("RGB")
    buf = io.BytesIO()
    composed.save(buf, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=buf.getvalue())
    doc.save(out_path, deflate=True)
    doc.close()
    return out_path
