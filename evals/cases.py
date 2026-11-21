"""Deterministic scorecards for the synthetic CVs and generated v2 template."""

import re
import unicodedata
from dataclasses import dataclass

from fabrikam.contracts.extraction import ExtractionResult, SupportedValue, TextEvidence

from tests.fixtures.documents import CvVariant


@dataclass(frozen=True)
class EvalCase:
    variant: CvVariant
    cv_page: int | None = None
    has_employment: bool = False
    has_membership: bool = False
    image_page: int | None = None

    @property
    def case_id(self) -> str:
        return self.variant


CASES = (
    EvalCase("cv", cv_page=1, has_employment=True, has_membership=True),
    EvalCase("letter"),
    EvalCase("invoice"),
    EvalCase("unverified"),
    EvalCase("sparse", cv_page=1),
    EvalCase("missing", cv_page=1, has_employment=True),
    EvalCase("combined", cv_page=2, has_employment=True, has_membership=True),
    EvalCase("scan", cv_page=1, has_employment=True, has_membership=True, image_page=2),
    EvalCase("combined-scan", cv_page=2, image_page=2),
)

_NAME = "Alex Example"
_EMPLOYER = "Example Systems"
_MEMBERSHIP = "Synthetic Engineering Guild"
_MEMBERSHIP_LINE = f"Member of the {_MEMBERSHIP}"
_SPARSE_PAGE = f"Curriculum Vitae\n{_NAME}\nEducation\nExample Technical School"
_ROLES = (("Engineer", "2021–Present"), ("Lead Engineer", "Mar 2023–Present"))
_ROOT_FIELDS = {"candidate_name", "professional_membership", "location"}
_ROLE_FIELDS = {"title", "dates"}
_DASHES = str.maketrans("‐‑‒–—−", "------")

type _Box = tuple[float, float, float, float]
# Normalized word spans on the fixture's raster pages. Allow word-level and
# full-line citations, with some slack for the model's coordinate estimates.
_SCAN_NAME: _Box = (0.06, 0.098, 0.17, 0.110)
_SCAN_TITLE: _Box = (0.06, 0.080, 0.18, 0.092)
_SCAN_DATES: _Box = (0.19, 0.080, 0.34, 0.092)


def _space(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _semantic(text: str) -> str:
    return re.sub(r"\s*-\s*", "-", _space(text).casefold().translate(_DASHES))


def _matches(value: SupportedValue | None, *expected: str) -> bool:
    return value is not None and _semantic(value.value) in {
        _semantic(text) for text in expected
    }


def _contains(source: str, excerpt: str) -> bool:
    return bool(
        excerpt and re.search(r"(?<!\w)" + re.escape(excerpt) + r"(?!\w)", source)
    )


def _overlaps_scan_text(bbox: _Box, target: _Box) -> bool:
    left, top, right, bottom = bbox
    x0, y0, x1, y1 = target
    return (
        0 <= left < right <= 0.50
        and 0 <= top < bottom <= 0.22
        and min(right, x1) - max(left, x0) >= (x1 - x0) / 2
        and min(bottom, y1) - max(top, y0) >= (y1 - y0) / 2
    )


def _grounded(
    value: SupportedValue | None,
    page: int,
    source: str,
    scan_target: _Box | None = None,
) -> bool:
    if value is None or not value.evidence:
        return False
    for evidence in value.evidence:
        if evidence.page != page:
            return False
        if isinstance(evidence, TextEvidence):
            quote = _space(evidence.quote)
            if (
                scan_target is not None
                or not _contains(_space(source), quote)
                or not _contains(_semantic(quote), _semantic(value.value))
            ):
                return False
        else:
            transcription = _semantic(evidence.transcription)
            if (
                scan_target is None
                or not _overlaps_scan_text(evidence.bbox, scan_target)
                or not _contains(_semantic(source), transcription)
                or not _contains(transcription, _semantic(value.value))
            ):
                return False
    return True


def score_case(case: EvalCase, result: ExtractionResult) -> dict[str, bool]:
    """Compare the returned tree to the v2 mapping and known CV regions."""
    root = result.root
    page = case.cv_page
    score = {"classification": result.is_cv == (page is not None)}
    if page is None:
        score["empty_result"] = not root.fields and not root.groups
        return score

    first_line = ", ".join(_ROLES[0])
    cv_source = (
        f"{_NAME}\n{_EMPLOYER}\n{first_line}" if case.has_employment else _SPARSE_PAGE
    )
    if case.has_membership:
        cv_source += f"\n{_MEMBERSHIP_LINE}"
    candidate = root.fields.get("candidate_name")
    membership = root.fields.get("professional_membership")
    employers = root.groups.get("employment", ())
    score.update(
        mapped_structure=(
            root.fields.keys() <= _ROOT_FIELDS
            and root.groups.keys() <= {"employment"}
            and all(
                employer.fields.keys() <= {"employer"}
                and employer.groups.keys() <= {"roles"}
                and all(
                    role.fields.keys() <= _ROLE_FIELDS and not role.groups
                    for role in employer.groups.get("roles", ())
                )
                for employer in employers
            )
        ),
        candidate_name=_matches(candidate, _NAME),
        candidate_evidence=_grounded(
            candidate, page, cv_source, _SCAN_NAME if page == case.image_page else None
        ),
        location_absent=root.fields.get("location") is None,
    )
    if case.has_membership:
        score["membership"] = _matches(
            membership, _MEMBERSHIP, f"the {_MEMBERSHIP}", _MEMBERSHIP_LINE
        )
        score["membership_evidence"] = _grounded(membership, page, cv_source)
    else:
        score["membership_absent"] = membership is None

    if not case.has_employment:
        score["employment_absent"] = not employers
        return score

    employer = employers[0].fields.get("employer") if len(employers) == 1 else None
    roles = employers[0].groups.get("roles", ()) if len(employers) == 1 else ()
    score["employer"] = _matches(employer, _EMPLOYER)
    score["employer_evidence"] = _grounded(employer, page, cv_source)
    score["roles"] = len(roles) == len(_ROLES) and all(
        _matches(role.fields.get("title"), title)
        and _matches(role.fields.get("dates"), dates)
        for role, (title, dates) in zip(roles, _ROLES, strict=True)
    )
    score["role_evidence"] = len(roles) == len(_ROLES) and all(
        _grounded(
            role.fields.get(field),
            role_page,
            cv_source if role_page == page else ", ".join(expected_role),
            scan_target if role_page == case.image_page else None,
        )
        for role_page, role, expected_role in zip(
            (page, page + 1), roles, _ROLES, strict=True
        )
        for field, scan_target in (("title", _SCAN_TITLE), ("dates", _SCAN_DATES))
    )
    return score
