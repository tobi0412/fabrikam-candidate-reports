"""Render review pages inside preview-sandbox. The input is a disposable DOCX."""

import json
from base64 import b64encode
from pathlib import Path
from subprocess import run

import pymupdf


def main() -> None:
    profile = Path.cwd() / "profile"
    user = profile / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Filter/PDF/Export">
    <prop oor:name="ExportBookmarksToPDFDestination" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
</oor:items>""",
        encoding="utf-8",
    )
    run(["/usr/local/bin/preview-convert", profile.as_uri()], check=True)
    pages: list[dict[str, str | float]] = []
    locations = {}
    with pymupdf.open("template.pdf") as pdf:
        if not 0 < len(pdf) <= 24:
            raise ValueError("Page count outside viewer limits")
        for name, dest in pdf.resolve_names().items():
            if dest["page"] >= 0 and name.startswith("FabrikamP") and "to" in dest:
                page = pdf[dest["page"]]
                point = (
                    pymupdf.Point(*dest["to"])
                    * page.transformation_matrix
                    * page.rotation_matrix
                )
                locations["p-" + name.removeprefix("FabrikamP")] = {
                    "page": dest["page"],
                    "top": max(0, min(1, point.y / page.rect.height)),
                }
        for page in pdf:
            bounds = page.rect
            if min(bounds.width, bounds.height) < 36:
                raise ValueError("Page size outside viewer limits")
            scale = min(2, 1500 / max(bounds.width, bounds.height))
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), annots=False)
            pages.append(
                {
                    "width": bounds.width,
                    "height": bounds.height,
                    "image": b64encode(pixmap.tobytes("jpeg", jpg_quality=90)).decode(
                        "ascii"
                    ),
                    "text": page.get_text(sort=True)[:25_000],
                }
            )
    result = json.dumps({"pages": pages, "locations": locations}, ensure_ascii=True)
    if len(result) > 24 * 1024 * 1024:
        raise ValueError("Page output exceeds viewer limits")
    Path("pages.json").write_text(result, encoding="ascii")


if __name__ == "__main__":
    main()
