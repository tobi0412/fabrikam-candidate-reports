"""Shared instructions for model decisions about Word date fields."""

REPORT_DATE_GUIDANCE = """
Find every fillable report issue/preparation date from its surrounding Word content,
including covers, running headers, footers and tables. A date can be a standalone
placeholder, a date mask, or a typeset example. Select only the replaceable value.
For example, in "Published · September 2024", select only "September 2024".
For report_date set date_style to the displayed calendar pattern and locale:
"September 2024" -> {"pattern":"MMMM yyyy","locale":"en"}, "DD/MM/YYYY" -> {"pattern":"dd/MM/yyyy","locale":"en_GB"}.
Use y/year, M/month, d/day, E/weekday and quoted literal words. A bare editable
"Date" with no format evidence can omit date_style. Job periods and birth dates
are candidate facts; a copyright year or a permanent date column heading stays fixed.
"""
