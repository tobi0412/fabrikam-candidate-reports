"""The display convention approved for one report-date field in Word."""

from datetime import date
from typing import Annotated

from babel import Locale, UnknownLocaleError
from babel.dates import format_date, tokenize_pattern
from pydantic import Field, field_validator

from .base import ContractModel


class ReportDateStyle(ContractModel):
    pattern: Annotated[str, Field(min_length=1, max_length=64)] = "yyyy-MM-dd"
    locale: Annotated[str, Field(min_length=2, max_length=32)] = "en"

    @field_validator("pattern")
    @classmethod
    def date_tokens(cls, pattern: str) -> str:
        fields = [v for kind, v in tokenize_pattern(pattern) if kind == "field"]
        limits = {"y": 4, "M": 4, "L": 4, "d": 2, "E": 4}
        if (
            pattern.count("'") % 2
            or not any(token in {"y", "M", "L", "d"} for token, _ in fields)
            or any(n > limits.get(token, 0) for token, n in fields)
            or any(not char.isprintable() for char in pattern)
        ):
            raise ValueError("Use a calendar date pattern with quoted literal words.")
        return pattern

    @field_validator("locale")
    @classmethod
    def known_locale(cls, value: str) -> str:
        try:
            return str(Locale.parse(value.replace("-", "_")))
        except (UnknownLocaleError, ValueError):
            raise ValueError("Use a recognized date locale.") from None

    def display(self, value: date) -> str:
        return format_date(value, self.pattern, locale=self.locale)
