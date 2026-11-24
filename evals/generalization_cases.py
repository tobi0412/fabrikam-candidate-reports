"""Frozen synthetic Word layouts and position-specific report expectations."""

from dataclasses import dataclass
from io import BytesIO
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.shared import Inches, RGBColor, Twips
from docx.text.paragraph import Paragraph

type Fact = Literal[
    "candidate", "referee", "city", "school", "employer", "role", "unknown"
]
type Split = Literal["development", "holdout"]

CANDIDATE = "Avery Sample"
REFEREE = "Morgan Example"
COUNTS = (0, 1, 3)
FOOTER = "Confidential search materials"
COMMENTS = "Write the consultant assessment here."


@dataclass(frozen=True)
class Line:
    text: str
    marker: str = ""
    fact: Fact | None = None
    style: str = "Normal"
    sample: bool = False

    def value(self, record: tuple[int, ...]) -> str:
        match self.fact:
            case "candidate":
                return CANDIDATE
            case "referee":
                return REFEREE
            case "city":
                return "Cedar Bay"
            case "school":
                return f"Institute {record[0] + 1}"
            case "employer":
                return f"Studio {record[0] + 1}"
            case "role":
                return f"Role {record[0] + 1}.{record[1] + 1}"
            case _:
                raise ValueError("No render oracle for this line")


@dataclass(frozen=True)
class Repeat:
    label: str
    body: tuple["Node", ...]
    nested: bool = False


@dataclass(frozen=True)
class Table:
    rows: tuple[tuple[Line, ...] | Repeat, ...]


type Node = Line | Repeat | Table | tuple[Line, ...]


@dataclass(frozen=True)
class Case:
    case_id: str
    split: Split
    body: tuple[Node, ...]
    header: tuple[Line, ...] = ()
    singleton: tuple[str, str, str] | None = None
    ambiguous: bool = False
    live: bool = False


def heading(text: str, level: int = 1) -> Line:
    return Line(text, style=f"Heading {level}")


def value(text: str, marker: str, fact: Fact, *, sample: bool = False) -> Line:
    return Line(text, marker, fact, sample=sample)


DEVELOPMENT = (
    Case(
        "renamed-profile",
        "development",
        (
            Line("Search brief", style="Title"),
            value("Candidate dossier · ", "[COVER VALUE]", "candidate"),
            heading("The person under consideration"),
            value("Name: ", "[PROFILE VALUE]", "candidate"),
            value("Home city:\t", "[CITY]", "city"),
            heading("Professional referee"),
            value("Name: ", "[REFEREE VALUE]", "referee"),
            heading("Academic credentials"),
            Repeat(
                "Qualifications", (value("Institution:\t", "[INSTITUTE]", "school"),)
            ),
        ),
        (value("Candidate: ", "[RUNNING VALUE]", "candidate"),),
        singleton=("The person under consideration", "[PROFILE VALUE]", "[CITY]"),
        live=True,
    ),
    Case(
        "unattributed-name",
        "development",
        (
            Line("Candidate dossier", style="Title"),
            value("Candidate: ", "[KNOWN]", "candidate"),
            Line("Name fields from earlier correspondence follow.", style="Subtitle"),
            value("Name: ", "[UNATTRIBUTED]", "unknown"),
        ),
        ambiguous=True,
    ),
)

# Keep holdouts as whole document families. Do not use their results to revise the mapper.
HOLDOUT = (
    Case(
        "heading-free-tables",
        "holdout",
        (
            Line("Selection packet", style="Title"),
            Table(
                (
                    (Line("Person applying"), Line("Profile")),
                    (Line("Name"), value("", "[CELL ONE]", "candidate")),
                    (Line("Base"), value("", "[CELL TWO]", "city")),
                )
            ),
            Table(
                (
                    (Line("Person providing the reference"), Line("Contact record")),
                    (Line("Name"), value("", "[CELL THREE]", "referee")),
                )
            ),
            Table(
                (
                    (Line("School"), Line("Credentials")),
                    Repeat(
                        "Studies",
                        ((Line("Institute"), value("", "[CELL FOUR]", "school")),),
                    ),
                )
            ),
        ),
        (value("Applicant: ", "[HEADER VALUE]", "candidate"),),
        singleton=("Bio", "[CELL ONE]", "[CELL TWO]"),
    ),
    Case(
        "multilingual-career-ledger",
        "holdout",
        (
            value("Dossier de candidature · ", "[PAGE VALUE]", "candidate"),
            heading("Parcours par entreprise"),
            Repeat(
                "Mandats",
                (
                    value("Entreprise:\t", "[COMPANY RECORD]", "employer"),
                    Repeat(
                        "Fonctions",
                        (value("Fonction:\t", "[ROLE RECORD]", "role"),),
                        nested=True,
                    ),
                ),
            ),
            heading("Identité du candidat"),
            value("Nom: ", "[PERSON RECORD]", "candidate"),
            heading("Personne de référence", 2),
            value("Nom: ", "[CONTACT RECORD]", "referee"),
        ),
    ),
    Case(
        "mixed-sample-packet",
        "holdout",
        (
            Line("Individual search summary", style="Title"),
            value("Applicant: ", "Casey Prototype", "candidate", sample=True),
            heading("Who is being considered"),
            Table(
                (
                    (Line("Name"), value("", "[BIO CELL]", "candidate")),
                    (Line("Residence"), value("", "Oak Inlet", "city", sample=True)),
                )
            ),
            heading("Who supplied the reference"),
            value("Name: ", "Parker Prototype", "referee", sample=True),
            heading("Engagements"),
            Repeat(
                "Employers",
                (
                    value(
                        "Organisation:\t", "Sample Workshop", "employer", sample=True
                    ),
                    Repeat(
                        "Roles",
                        (value("Post:\t", "[POST]", "role"),),
                        nested=True,
                    ),
                ),
            ),
        ),
        (value("Applicant in review: ", "[RUNNING APPLICANT]", "candidate"),),
        singleton=("Who is being considered", "[BIO CELL]", "Oak Inlet"),
        live=True,
    ),
    Case(
        "unattributed-table-name",
        "holdout",
        (
            value("Applicant: ", "[APPLICANT]", "candidate"),
            Table(((Line("Name"), value("", "[LOOSE CONTACT]", "unknown")),)),
        ),
        ambiguous=True,
    ),
)


def lines(nodes: tuple[Node, ...]) -> tuple[Line, ...]:
    result = []
    for node in nodes:
        match node:
            case Line():
                result.append(node)
            case Repeat():
                result.extend(lines(node.body))
            case Table(rows=rows):
                result.extend(lines(rows))
            case tuple():
                result.extend(node)
    return tuple(result)


def groups(nodes: tuple[Node, ...]) -> tuple[Repeat, ...]:
    result = []
    for node in nodes:
        if isinstance(node, Repeat):
            result.append(node)
        elif isinstance(node, Table):
            result.extend(groups(node.rows))
    return tuple(result)


def record_range(count: int, repeat: Repeat, parent: tuple[int, ...]) -> range:
    # Include employers with zero nested roles as well as multiple nested roles.
    return range((0, 2, 3)[parent[0]] if repeat.nested else count)


def generate(case: Case) -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)

    def write(paragraph: Paragraph, line: Line) -> None:
        paragraph.style = line.style
        paragraph.add_run(line.text)
        if line.marker:
            run = paragraph.add_run(line.marker)
            run.bold = True
            run.font.color.rgb = RGBColor.from_string("305080")
        if "\t" in line.text:
            paragraph.paragraph_format.tab_stops.add_tab_stop(Twips(1800))

    def body(nodes: tuple[Node, ...]) -> None:
        for node in nodes:
            if isinstance(node, Line):
                write(doc.add_paragraph(), node)
            elif isinstance(node, Repeat):
                body(node.body)
            elif isinstance(node, Table):
                table = doc.add_table(rows=0, cols=2)
                table.style = "Light Shading Accent 1"
                for row in node.rows:
                    if isinstance(row, Repeat):
                        (row,) = row.body
                    assert isinstance(row, tuple)
                    for cell, line in zip(table.add_row().cells, row, strict=True):
                        write(cell.paragraphs[0], line)

    section.header.paragraphs[0].text = "Example Search"
    for line in case.header:
        write(section.header.add_paragraph(), line)
    section.footer.paragraphs[0].text = FOOTER
    body(case.body)
    doc.add_heading("Comments", level=1)
    paragraph = doc.add_paragraph()
    paragraph.add_run(COMMENTS).italic = True

    buffer = BytesIO()
    doc.save(buffer)
    normalized = BytesIO()
    with ZipFile(buffer) as source, ZipFile(normalized, "w", ZIP_DEFLATED) as output:
        for name in sorted(source.namelist()):
            output.writestr(
                ZipInfo(name, (2026, 1, 1, 0, 0, 0)), source.read(name), ZIP_DEFLATED
            )
    return normalized.getvalue()
