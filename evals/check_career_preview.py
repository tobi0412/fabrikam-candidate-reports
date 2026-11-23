"""Check employer rows in a Word report rendered from the synthetic two-job CV."""

import argparse
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from docx import Document

JOBS = (("2019–2022", "Example Ltd"), ("2023–2025", "Pilot Research"))


def _word_text(value: str) -> str:
    return re.sub(r"\s*[-–—]\s*", "-", " ".join(value.split())).casefold()


def matches_two_jobs(paragraphs: Iterable[str]) -> bool:
    expected = [(_word_text(dates), _word_text(employer)) for dates, employer in JOBS]
    employers = {employer for _, employer in expected}
    observed: list[tuple[str, str]] = []
    for text in paragraphs:
        dates, tab, name = text.partition("\t")
        dates, name = _word_text(dates), _word_text(name)
        if tab and re.fullmatch(r"\d{4}-\d{4}", dates) and name in employers:
            observed.append((dates, name))
    return Counter(observed) == Counter(expected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, nargs="+")
    failed = False
    for path in parser.parse_args().report:
        passed = matches_two_jobs(p.text for p in Document(path).paragraphs)
        print(f"{path.name}  {'PASS' if passed else 'FAIL'}")
        failed |= not passed
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
