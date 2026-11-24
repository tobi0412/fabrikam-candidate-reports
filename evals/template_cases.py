"""Synthetic Word templates with expected field locations and repeat structure."""

from dataclasses import dataclass
from io import BytesIO
from typing import Literal

from docx import Document
from docx.document import Document as WordDocument
from docx.shared import Inches, RGBColor, Twips
from fabrikam.contracts.word import PositionKey

type Layout = Literal["basic", "table-header", "nested-career", "blank-tab", "dense"]
type Scope = tuple[str, ...]

NOTICE = "For internal review only."
HEADER = "Example Search"
FOOTER = "Internal candidate report"
COMMENTS = "Add your assessment in Word."


@dataclass(frozen=True)
class ExpectedField:
    marker: str
    position_key: PositionKey | None = None
    scope: Scope = ()
    blank: bool = False


@dataclass(frozen=True)
class ExpectedGroup:
    scope: Scope
    first_marker: str
    last_marker: str


@dataclass(frozen=True)
class TemplateCase:
    case_id: Layout
    fields: tuple[ExpectedField, ...]
    groups: tuple[ExpectedGroup, ...] = ()


_CORE = (
    ExpectedField("[FULL NAME]"),
    ExpectedField("[ASSIGNMENT TITLE]", "job_title"),
    ExpectedField("[HIRING COMPANY]", "hiring_company"),
)
_CAREER = (
    ExpectedField("[EMPLOYER NAME]", scope=("employment",)),
    ExpectedField("[ROLE TITLE]", scope=("employment", "roles")),
    ExpectedField("[ROLE DATES]", scope=("employment", "roles")),
)
_GROUPS = (
    ExpectedGroup(("employment",), "Employer", "Role dates"),
    ExpectedGroup(("employment", "roles"), "Role title", "Role dates"),
)
# Realistic labels chosen in advance, with different fields in each section.
_DENSE_SECTIONS = {
    "Candidate profile": (
        "Current job title",
        "Current employer",
        "Location",
        "Languages",
        "Professional memberships",
        "Work authorization",
        "Notice period",
    ),
    "Qualifications": (
        "Highest degree",
        "Field of study",
        "University",
        "Graduation year",
        "Certifications",
        "Relevant training",
    ),
    "Technical background": (
        "Programming languages",
        "Cloud platforms",
        "Data platforms",
        "Delivery methods",
        "Security experience",
        "Team leadership",
    ),
    "Role preferences": (
        "Preferred role",
        "Preferred industry",
        "Travel availability",
        "Remote preference",
        "Relocation preference",
        "Compensation expectation",
    ),
}
DENSE_VALUES = {
    "[CURRENT JOB TITLE]": "Principal Engineer",
    "[CURRENT EMPLOYER]": "Northwind Systems",
    "[LOCATION]": "Bristol",
    "[LANGUAGES]": "English and Spanish",
    "[PROFESSIONAL MEMBERSHIPS]": "Engineering Guild",
    "[WORK AUTHORIZATION]": "United Kingdom",
    "[NOTICE PERIOD]": "Six weeks",
    "[HIGHEST DEGREE]": "MSc",
    "[FIELD OF STUDY]": "Computer Science",
    "[UNIVERSITY]": "Example University",
    "[GRADUATION YEAR]": "2015",
    "[CERTIFICATIONS]": "Cloud Architect",
    "[RELEVANT TRAINING]": "Accessible Design",
    "[PROGRAMMING LANGUAGES]": "Python and Rust",
    "[CLOUD PLATFORMS]": "Azure",
    "[DATA PLATFORMS]": "PostgreSQL",
    "[DELIVERY METHODS]": "Continuous delivery",
    "[SECURITY EXPERIENCE]": "Threat modeling",
    "[TEAM LEADERSHIP]": "Six engineers",
    "[PREFERRED ROLE]": "Staff Engineer",
    "[PREFERRED INDUSTRY]": "Public services",
    "[TRAVEL AVAILABILITY]": "Monthly",
    "[REMOTE PREFERENCE]": "Hybrid",
    "[RELOCATION PREFERENCE]": "Within the UK",
    "[COMPENSATION EXPECTATION]": "GBP 100,000",
}
CAREER_VALUES = (
    (
        "Northwind Systems",
        (("Principal Engineer", "2022–present"), ("Engineer", "2019–2022")),
    ),
    ("Contoso Labs", (("Developer", "2015–2019"),)),
)
_DENSE_FIELDS = tuple(
    ExpectedField(f"[{label.upper()}]")
    for labels in _DENSE_SECTIONS.values()
    for label in labels
)
CASES = (
    TemplateCase("basic", _CORE),
    TemplateCase(
        "table-header",
        (*_CORE, ExpectedField("[LOCATION]"), ExpectedField("[LANGUAGES]")),
    ),
    TemplateCase("nested-career", (*_CORE, *_CAREER), _GROUPS),
    TemplateCase("blank-tab", (ExpectedField("Candidate:", blank=True), *_CORE[1:])),
    TemplateCase("dense", (*_CORE, *_DENSE_FIELDS, *_CAREER), _GROUPS),
)


def expected_report_body(case: TemplateCase) -> list[str]:
    lines = ["Candidate Report Template", NOTICE]
    if case.case_id != "table-header":
        separator = "\t" if case.case_id == "blank-tab" else " "
        lines.extend(
            (f"Candidate:{separator}Alex Example", "Assignment: Platform Lead")
        )
    lines.append("Hiring company: Example Hiring")
    if case.case_id == "dense":
        for heading, labels in _DENSE_SECTIONS.items():
            lines.append(heading)
            lines.extend(
                f"{label}: {DENSE_VALUES[f'[{label.upper()}]']}" for label in labels
            )
    if case.groups:
        lines.append("Career History")
        for employer, roles in CAREER_VALUES:
            lines.append(f"Employer\t{employer}")
            for title, dates in roles:
                lines.extend((f"Role title\t{title}", f"Role dates\t{dates}"))
    return [*lines, "Comments", COMMENTS]


def _add_core(doc: WordDocument, layout: Layout) -> None:
    if layout == "table-header":
        doc.sections[0].header.add_paragraph("Assignment: [ASSIGNMENT TITLE]")
        table = doc.add_table(rows=0, cols=2)
        table.style = "Light Shading Accent 1"
        for label, value in (
            ("Candidate", "[FULL NAME]"),
            ("Location", "[LOCATION]"),
            ("Languages", "[LANGUAGES]"),
        ):
            left, right = table.add_row().cells
            left.text, right.text = label, value
    else:
        paragraph = doc.add_paragraph("Candidate: ")
        if layout == "blank-tab":
            paragraph.text = "Candidate:\t"
            paragraph.paragraph_format.tab_stops.add_tab_stop(Twips(1800))
        else:
            paragraph.add_run("[FULL").bold = True
            paragraph.add_run(" NAME]").bold = True
        doc.add_paragraph("Assignment: [ASSIGNMENT TITLE]")
    doc.add_paragraph("Hiring company: [HIRING COMPANY]")


def generate_template(case: TemplateCase) -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.header.paragraphs[0].text = HEADER
    section.footer.paragraphs[0].text = FOOTER
    doc.add_paragraph("Candidate Report Template", style="Title")
    doc.add_paragraph(NOTICE)
    _add_core(doc, case.case_id)
    if case.case_id == "dense":
        for heading, labels in _DENSE_SECTIONS.items():
            doc.add_heading(heading, level=1)
            for label in labels:
                doc.add_paragraph(f"{label}: [{label.upper()}]")
    if case.groups:
        doc.add_heading("Career History", level=1)
        for label, marker in (
            ("Employer", "[EMPLOYER NAME]"),
            ("Role title", "[ROLE TITLE]"),
            ("Role dates", "[ROLE DATES]"),
        ):
            paragraph = doc.add_paragraph(f"{label}\t{marker}")
            paragraph.paragraph_format.tab_stops.add_tab_stop(Twips(1800))
    doc.add_heading("Comments", level=1)
    prompt = doc.add_paragraph().add_run(COMMENTS)
    prompt.italic = True
    prompt.font.color.rgb = RGBColor.from_string("646464")
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()
