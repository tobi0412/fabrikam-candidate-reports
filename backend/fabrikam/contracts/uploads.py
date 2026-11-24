from typing import Literal

PDF_PAGE_LIMIT = 10

type UploadFormatCode = Literal[
    "invalid_pdf",
    "invalid_docx",
    "docx_package_unsupported",
    "pdf_password_required",
    "pdf_empty",
    "pdf_page_limit_exceeded",
]


class UploadFormatError(ValueError):
    def __init__(self, code: UploadFormatCode) -> None:
        super().__init__(code)
        self.code = code
