"""Public job failure codes safe to persist and return to portal clients."""

from enum import StrEnum


class ModelFailure(StrEnum):
    REQUEST_INVALID = "model_request_invalid"
    ACCESS_DENIED = "model_access_denied"
    DEPLOYMENT_MISSING = "model_deployment_missing"
    REQUEST_REJECTED = "model_request_rejected"
    UNAVAILABLE = "model_unavailable"
    CONNECTION_FAILED = "model_connection_failed"
    TIMED_OUT = "model_timed_out"
    TRANSPORT_FAILED = "model_transport_failed"
    RESPONSE_INVALID = "model_response_invalid"
    RESPONSE_EMPTY = "model_response_empty"
    OUTPUT_TRUNCATED = "model_output_truncated"
    CONTENT_FILTERED = "model_content_filtered"


class TemplateFailure(StrEnum):
    WORD_UNREADABLE = "template_word_unreadable"
    SCHEMA_EXTRA = "template_schema_extra"
    SCHEMA_MISSING = "template_schema_missing"
    SCHEMA_INVALID_JSON = "template_schema_invalid_json"
    SCHEMA_INVALID_VALUE = "template_schema_invalid_value"
    LOCATION_UNKNOWN = "template_location_unknown"
    REPEAT_INVALID = "template_repeat_invalid"
    ALTERNATE_LAYOUT_INVALID = "template_alternate_layout_invalid"
    OMISSION_CONFLICT = "template_omission_conflict"
    NAME_INVALID = "template_name_invalid"
    METADATA_INVALID = "template_metadata_invalid"
    SOURCE_MISMATCH = "template_source_mismatch"
    REFLECTION_INVALID = "template_reflection_invalid"
    REFLECTION_LOCATION_INVALID = "template_reflection_location_invalid"
    MAPPING_INVALID = "template_mapping_invalid"
    MAPPING_FAILED = "template_mapping_failed"
    SUMMARY_FAILED = "template_summary_failed"
    TARGETS_FAILED = "template_targets_failed"


class ExtractionFailure(StrEnum):
    RESULT_SCHEMA = "cv_result_schema"
    SELECTION_SCHEMA = "cv_selection_schema"
    SELECTION_INCONSISTENT = "cv_selection_inconsistent"
    REGION_INVALID = "cv_region_invalid"
    UNKNOWN_FIELD = "cv_unknown_field"
    TEXT_CONFLICT = "cv_text_conflict"
    SAVED_SELECTION_INVALID = "cv_saved_selection_invalid"


class ReportFailure(StrEnum):
    FIELD_SCOPE = "report_field_scope"
    EVIDENCE_MISSING = "report_evidence_missing"
    EMPTY_RECORD = "report_empty_record"
    MAPPING_INVALID = "report_mapping_invalid"
    WORD_UNREADABLE = "report_word_unreadable"
    WRITE_FAILED = "report_write_failed"
