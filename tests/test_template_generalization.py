"""Negative controls for the independent Word report scorecard."""

from dataclasses import replace

import pytest
from fabrikam.contracts.word import TemplateMapping
from fabrikam.engines import default_word

from evals.generalization_cases import DEVELOPMENT, generate
from evals.run_generalization import (
    POSITION,
    ScriptedExecutor,
    extraction,
    fixtures,
    score_report,
)


async def test_scorecard_rejects_unsafe_but_approved_word_mappings() -> None:
    case = replace(DEVELOPMENT[0], singleton=None)
    word = default_word()
    source = generate(case)
    review = await word.analyze_template(source, executor=ScriptedExecutor(case))
    mapping = review.mapping
    referee_target = next(
        target for target, line in fixtures(case, source) if line.fact == "referee"
    )
    referee = next(field for field in mapping.fields if field.target == referee_target)
    primary = next(
        field for field in mapping.fields if field.id == mapping.candidate_name_field_id
    )

    def render(candidate: TemplateMapping, count: int) -> bytes:
        word.validate_approved_mapping(source, candidate)
        return word.render_report(
            source, candidate, POSITION, extraction(case, source, candidate, count)
        ).docx_bytes

    correct = render(mapping, 3)
    assert all(score_report(case, 3, correct).values())
    assert not score_report(case, 1, correct)["body_positions_values_counts_format"]

    # This is physically valid and passes approval, but writes the candidate's
    # name into the referee's field.
    linked = mapping.model_copy(
        update={
            "fields": tuple(
                field.model_copy(update={"candidate_name_copy": True})
                if field == referee
                else field
                for field in mapping.fields
            )
        }
    )
    assert not score_report(case, 3, render(linked, 3))[
        "body_positions_values_counts_format"
    ]

    # Interchanging valid locations must fail even though the file still opens.
    swapped = mapping.model_copy(
        update={
            "fields": tuple(
                field.model_copy(update={"target": referee.target})
                if field == primary
                else field.model_copy(update={"target": primary.target})
                if field == referee
                else field
                for field in mapping.fields
            )
        }
    )
    assert not score_report(case, 3, render(swapped, 3))[
        "body_positions_values_counts_format"
    ]


@pytest.mark.parametrize("count", (0, 1, 3))
async def test_scorecard_accepts_exact_report_at_each_record_count(count: int) -> None:
    case = replace(DEVELOPMENT[0], singleton=None)
    word = default_word()
    source = generate(case)
    mapping = (
        await word.analyze_template(source, executor=ScriptedExecutor(case))
    ).mapping
    report = word.render_report(
        source, mapping, POSITION, extraction(case, source, mapping, count)
    )
    assert all(score_report(case, count, report.docx_bytes).values())
