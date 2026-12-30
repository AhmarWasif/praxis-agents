"""Small documents made in memory, so that no binary files are committed."""

import zipfile
from collections.abc import Callable
from io import BytesIO

import docx
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

W = nsdecls("w")


def pdf(*pages: list[str], extra: str = "", root: str = "") -> bytes:
    """A PDF with the given lines on each page. ``extra`` goes into every
    page's dictionary and ``root`` into the document's.
    """
    objects = ["", ""]
    kids = []
    for lines in pages:
        shown = "".join(f"({line}) Tj T* " for line in lines)
        stream = f"BT /F1 12 Tf 14 TL 50 750 Td {shown}ET"
        objects.append(f"<< /Length {len(stream)} >>stream\n{stream}\nendstream")
        # A page may bring its own resources in ``extra``.
        fonts = "" if "/Resources" in extra else f"/Resources << {FONT} >>"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] {fonts} "
            f"/Contents {len(objects)} 0 R {extra} >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[0] = f"<< /Type /Catalog /Pages 2 0 R {root} >>"
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    return out + (
        f"xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer << /Size {size} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF"
    ).encode()


FONT = "/Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >>"
IMAGE = (
    f"/Resources << {FONT} /XObject << /I1 << /Type /XObject /Subtype /Image "
    "/Width 1 /Height 1 >> >> >>"
)


def word(fill: Callable) -> bytes:
    """A Word file, filled in by a function that receives the document."""
    document = docx.Document()
    fill(document)
    out = BytesIO()
    document.save(out)
    return out.getvalue()


def word_xml(*body: str) -> bytes:
    """A Word file with raw XML at the start of its body."""

    def fill(document) -> None:
        document.add_paragraph("Ordinary text.")
        for position, xml in enumerate(body):
            document.element.body.insert(position, parse_xml(xml))

    return word(fill)


def repack(data: bytes, change: Callable[[dict[str, bytes]], None]) -> bytes:
    """The same archive after ``change`` edited its entries."""
    with zipfile.ZipFile(BytesIO(data)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    change(entries)
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return out.getvalue()
