"""A read-only browser view of the saved Word source and its mapped paragraphs."""

from collections import defaultdict
from hashlib import sha256
from html import escape

from fabrikam.contracts.word import ElementPath, TemplateMapping

from .mapping import _fields
from .package import Element, Package, W, children, heading_level


def paragraph_anchor(path: ElementPath) -> str:
    return "p-" + sha256(path.model_dump_json().encode()).hexdigest()[:24]


_STYLE = """
*{box-sizing:border-box}html{background:#e8eeea;color:#243330;font:15px/1.45 Georgia,serif}
body{margin:0;padding:14px}main{margin:auto;max-width:52rem;min-height:82vh;padding:clamp(12px,6%,48px);background:white;border:1px solid #d4dfd8}
p,h1,h2,h3,h4,h5,h6{white-space:pre-wrap;overflow-wrap:anywhere;margin:.35em 0;min-height:1em}
h1,h2,h3,h4,h5,h6{font-family:system-ui,sans-serif;color:#173f38;line-height:1.25}h1{font-size:1.45em}h2{font-size:1.25em}
table{width:100%;table-layout:fixed;border-collapse:collapse;margin:.7em 0}td{vertical-align:top;border:1px solid #b9c8c0;padding:.3em .45em;overflow-wrap:anywhere}
header,footer{color:#566961;font-size:.85em}header{border-bottom:1px solid #d4dfd8}footer{border-top:1px solid #d4dfd8;margin-top:1em}
[data-active]{background:#fff0ae;outline:2px solid #896a12;outline-offset:1px;border-radius:2px}
"""


def document_html(source: bytes, mapping: TemplateMapping) -> str:
    package = Package(source)
    anchors: dict[str, list[str]] = defaultdict(list)
    for field, _ in _fields(mapping):
        target = field.target or field.required_target
        if target:
            anchors[paragraph_anchor(target.paragraph)].append(field.id)

    def render(node: Element, part: str, path: tuple[int, ...]) -> str:
        tag = node.tag
        if tag == W + "p":
            paragraph = package.paragraphs[part, path]
            anchor = paragraph_anchor(paragraph.path)
            level = heading_level(node)
            heading = f"h{min(level, 6)}" if level else "p"
            markers = "".join(
                f'<span id="field-{escape(field_id, quote=True)}"></span>'
                for field_id in anchors.get(anchor, ())
            )
            text = []
            for run in node.iter(W + "r"):
                if any(
                    p.tag in (W + "del", W + "moveFrom") for p in run.iterancestors()
                ):
                    continue
                content = "".join(
                    escape(child.text or "")
                    if child.tag == W + "t"
                    else {"tab": "&#9;", "br": "<br>", "cr": "<br>"}.get(
                        child.tag.removeprefix(W), ""
                    )
                    for child in children(run)
                )
                for prop, html in (("b", "strong"), ("i", "em"), ("u", "u")):
                    style = run.find(f"{W}rPr/{W}{prop}")
                    if style is not None and style.get(W + "val") not in {
                        "0",
                        "false",
                        "off",
                        "none",
                    }:
                        content = f"<{html}>{content}</{html}>"
                text.append(content)
            return f'<{heading} id="{anchor}">{markers}{"".join(text)}</{heading}>'
        if tag not in {
            W + name
            for name in (
                "document",
                "body",
                "hdr",
                "ftr",
                "tbl",
                "tr",
                "tc",
                "sdt",
                "sdtContent",
                "customXml",
                "ins",
                "moveTo",
            )
        }:
            return ""
        content = "".join(
            render(child, part, (*path, i)) for i, child in enumerate(children(node))
        )
        html = {
            "tbl": "table",
            "tr": "tr",
            "tc": "td",
            "hdr": "header",
            "ftr": "footer",
        }.get(tag.removeprefix(W))
        if not html:
            return content
        attrs = ""
        if html == "td" and (span := node.find(f"{W}tcPr/{W}gridSpan")) is not None:
            count = span.get(W + "val", "")
            if count.isascii() and count.isdigit() and len(count) <= 3:
                attrs = f' colspan="{int(count)}"'
        return f"<{html}{attrs}>{content}</{html}>"

    story_order = {W + "hdr": 0, W + "document": 1, W + "ftr": 2}
    content = "".join(
        render(node, part, ())
        for part, node in sorted(
            package.roots.items(), key=lambda story: story_order[story[1].tag]
        )
    )
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Saved Word template</title><style>{_STYLE}</style></head><body><main data-template-document>{content}</main></body></html>'
