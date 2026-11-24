"""Word template review and deterministic report rendering."""

from .analysis import analyze_template
from .field_editor import change_mapping_field, field_editor_options
from .mapping import (
    describe_mapping,
    editable_targets,
    select_mapping_target,
    validate_approved_mapping,
)
from .package import validate_docx_upload
from .preview import render_mapping_preview
from .render import build_extraction_request, render_report

__all__ = [
    "analyze_template",
    "build_extraction_request",
    "change_mapping_field",
    "describe_mapping",
    "editable_targets",
    "field_editor_options",
    "render_mapping_preview",
    "render_report",
    "select_mapping_target",
    "validate_approved_mapping",
    "validate_docx_upload",
]
