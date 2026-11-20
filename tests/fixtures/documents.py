"""Synthetic source documents, generated in memory for each test."""

from io import BytesIO
from typing import Literal

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor, Twips


def template_bytes(
    variant: Literal["v1", "v1-table", "v2", "v2-ambiguous", "v2-unsupported"] = "v1",
) -> bytes:
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Fabrikam Search"
    doc.sections[0].footer.paragraphs[0].text = "Confidential"
    title = doc.add_paragraph("Candidate report")
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for key, value in {"val": "single", "sz": "8", "color": "18365D"}.items():
        bottom.set(qn("w:" + key), value)
    borders.append(bottom)
    title._p.get_or_add_pPr().append(borders)
    for line in [
        "Candidate: [NAME]",
        "Assignment: [TITLE]",
        "Confidential for [COMPANY].",
        "Career",
    ]:
        doc.add_paragraph(line)
    rows = [("Employer", "[EMPLOYER]"), ("Role", "[ROLE] — [DATES]")]
    if variant == "v1-table":
        table = doc.add_table(rows=0, cols=2)
        for label, value in rows:
            left, right = table.add_row().cells
            left.text, right.text = label, value
    else:
        for label, value in rows:
            para = doc.add_paragraph(label + "\t" + value)
            for offset in (720, 1440):
                para.paragraph_format.tab_stops.add_tab_stop(Twips(offset))
    if variant.startswith("v2"):
        if variant == "v2-ambiguous":
            doc.add_paragraph("Qualifications")
        para = doc.add_paragraph("Membership: ")
        if variant == "v2-unsupported":
            from docx.oxml import parse_xml

            para.add_run()._r.append(
                parse_xml(
                    '<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>[MEMBERSHIP]</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict>'
                )
            )
        else:
            first, last = para.add_run("[MEMBER"), para.add_run("SHIP]")
            first.bold = last.italic = True
            first.font.name = last.font.name = "Calibri"
        doc.add_paragraph("Location: [LOCATION]")
        if variant == "v2-ambiguous":
            doc.add_paragraph("Career summary")
            doc.add_paragraph("Membership: [MEMBERSHIP]")
    doc.add_paragraph("Comments")
    comments = doc.add_paragraph()
    if variant.startswith("v2"):
        run = comments.add_run("[Add your assessment in Word]")
        run.italic = True
        run.font.color.rgb = RGBColor.from_string("808080")
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


type CvVariant = Literal[
    "cv",
    "revised",
    "letter",
    "scan",
    "columns",
    "missing",
    "sparse",
    "combined",
    "combined-scan",
    "invoice",
    "unverified",
]

_LETTER = (
    "Application letter\nI am applying for the Platform Lead position.\n"
    "Regards,\nAlex Example"
)
_CV_HEADER = "Alex Example\nExample Systems\nEngineer, 2021–Present"
_MEMBERSHIP = "Member of the Synthetic Engineering Guild"
_SPARSE_CV = "Curriculum Vitae\nAlex Example\nEducation\nExample Technical School"


def _text_page(document: pymupdf.Document, text: str) -> pymupdf.Page:
    page = document.new_page()
    page.insert_font(fontname="Synthetic", fontbuffer=pymupdf.Font("helv").buffer)
    page.insert_text((40, 70), text, fontname="Synthetic")
    return page


def _scan_page(document: pymupdf.Document, text: str) -> None:
    with pymupdf.open() as source:
        scanned = _text_page(source, text)
        scan = scanned.get_pixmap(clip=pymupdf.Rect(34, 38, 272, 119))
        document.new_page().insert_image(
            pymupdf.Rect(30, 44, 268, 125), stream=scan.tobytes("png")
        )


def pdf_bytes(variant: CvVariant = "cv") -> bytes:
    with pymupdf.open() as doc:
        if variant == "letter":
            _text_page(doc, _LETTER)
        elif variant == "invoice":
            _text_page(doc, "Invoice 1001\nConsulting services\nTotal: 200")
        elif variant == "unverified":
            _text_page(doc, "Alex Example")
        elif variant == "sparse":
            _text_page(doc, _SPARSE_CV)
        elif variant == "combined-scan":
            _text_page(doc, _LETTER)
            _scan_page(doc, _SPARSE_CV)
        else:
            if variant == "combined":
                _text_page(
                    doc,
                    "Application letter\nI am applying from London.\nRegards,\nAlex Example",
                )
            page = _text_page(doc, _CV_HEADER)
            if variant == "columns":
                page.insert_text(
                    (320, 70),
                    "Member of the Synthetic Engi\u00ad\nneering Guild",
                    fontname="Synthetic",
                )
            else:
                if variant != "missing":
                    page.insert_text((40, 140), _MEMBERSHIP, fontname="Synthetic")
                role = (
                    "Principal" if variant == "revised" else "Lead"
                ) + " Engineer, Mar 2023–Present"
                if variant == "scan":
                    _scan_page(doc, role)
                else:
                    _text_page(doc, role)
        return doc.tobytes()


def pdf_at_size(size: int) -> bytes:
    source = pdf_bytes()
    offset = source.rindex(b"startxref")
    padding = b"%" + b" " * (size - len(source) - 2) + b"\n"
    return source[:offset] + padding + source[offset:]


def template_at_size(size: int) -> bytes:
    from zipfile import ZIP_STORED, ZipFile

    from lxml import etree

    def build(padding: int) -> bytes:
        stream = BytesIO()
        with ZipFile(BytesIO(source)) as reader, ZipFile(stream, "w") as writer:
            for entry in reader.infolist():
                content = reader.read(entry)
                if entry.filename == "[Content_Types].xml":
                    root = etree.fromstring(content)
                    etree.SubElement(
                        root,
                        "{*}Override".replace("*", root.nsmap[None]),
                        PartName="/padding.xml",
                        ContentType="application/xml",
                    )
                    content = etree.tostring(root)
                writer.writestr(entry, content)
            writer.writestr(
                "padding.xml",
                b"<pad>" + b" " * padding + b"</pad>",
                compress_type=ZIP_STORED,
            )
        return stream.getvalue()

    source = template_bytes()
    return build(size - len(build(0)))
