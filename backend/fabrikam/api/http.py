import hashlib
import json
import re
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, Self

from fastapi import Request
from psycopg.types.json import Jsonb
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import (
    MultiPartException,
    MultiPartParser,
    parse_options_header,
)

from fabrikam.contracts.word import FieldChange
from fabrikam.database import Connection, fetch

LIMIT = 15 * 1024 * 1024
type HttpData = dict[str, object]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **fields: object) -> None:
        self.status = status
        self.body: HttpData = {"code": code, "message": message, **fields}
        super().__init__(code)


def not_found() -> ApiError:
    return ApiError(404, "not_found", "Resource not found.")


def invalid() -> ApiError:
    return ApiError(422, "invalid_request", "Check the request fields.")


def timestamp(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


def nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("Expected a nonblank string")
    return value


def trimmed(value: str) -> str:
    return nonblank(value.strip())


type OpaqueId = Annotated[str, AfterValidator(nonblank)]
type TrimmedText = Annotated[str, AfterValidator(trimmed)]


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class SignIn(Input):
    username: TrimmedText
    password: str = Field(min_length=1)


class PositionInput(Input):
    job_title: TrimmedText
    hiring_company: TrimmedText


class TemplateRevision(Input):
    expected_revision: int = Field(ge=0)


class ConfirmTemplate(TemplateRevision):
    pass


class MappingSelection(TemplateRevision):
    field_id: OpaqueId
    choice_id: OpaqueId


class FieldMutation(TemplateRevision):
    change: FieldChange


class CorrectionRequest(TemplateRevision):
    instruction: TrimmedText = Field(max_length=500)


class DocumentViewRequest(TemplateRevision):
    mode: Literal["original", "draft", "field", "location"]
    original: bool = False
    selected: OpaqueId | None = None
    change: FieldChange | None = None
    field_id: OpaqueId | None = None
    choice_id: OpaqueId | None = None

    @model_validator(mode="after")
    def check_mode(self) -> Self:
        if (
            (self.change is not None) != (self.mode == "field")
            or (self.field_id is not None) != (self.mode == "location")
            or (self.choice_id is not None) != (self.mode == "location")
        ):
            raise ValueError("Unexpected document view options")
        return self


class FieldOptionsRequest(TemplateRevision):
    field_id: OpaqueId | None = None


def unique_object(pairs: list[tuple[str, object]]) -> HttpData:
    result: HttpData = {}
    for key, value in pairs:
        if key in result:
            raise ApiError(
                422, "request_duplicate_property", "Send each JSON property only once."
            )
        result[key] = value
    return result


def invalid_constant(_: str) -> object:
    raise ApiError(400, "request_json_invalid", "Send a valid JSON value.")


def require_media(request: Request, expected: bytes) -> dict[bytes, bytes]:
    media_type, options = parse_options_header(request.headers.get("content-type"))
    if media_type != expected:
        raise ApiError(
            415, "unsupported_media_type", "Use the expected request media type."
        )
    return options


async def read_json[T: Input](
    request: Request, model: type[T], *, limit: int | None = None
) -> T:
    require_media(request, b"application/json")
    if limit is None:
        raw = await request.body()
    else:
        buffer = bytearray()
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > limit:
                raise ApiError(
                    413, "request_too_large", "The request exceeds the size limit."
                )
            buffer.extend(chunk)
        raw = bytes(buffer)
    try:
        data = json.loads(
            raw,
            object_pairs_hook=unique_object,
            parse_constant=invalid_constant,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise ApiError(
            400, "request_json_invalid", "The request body could not be read as JSON."
        ) from None
    try:
        return model.model_validate(data)
    except ValidationError as error:
        issue = error.errors(
            include_input=False, include_url=False, include_context=False
        )[0]
        location = issue["loc"]
        field = location[0] if location and location[0] in model.model_fields else None
        if issue["type"] == "missing" and field:
            raise ApiError(
                422, "request_field_missing", f"Supply the required field {field}."
            ) from None
        if issue["type"] == "extra_forbidden":
            raise ApiError(
                422,
                "request_extra_property",
                "The request contains an unexpected property.",
            ) from None
        raise ApiError(
            422,
            "request_field_invalid",
            f"Check the value of {field}."
            if field
            else "Check the combination of request fields.",
        ) from None


async def require_empty(request: Request) -> None:
    async for chunk in request.stream():
        if chunk:
            raise ApiError(
                422, "request_body_unexpected", "Send this request with an empty body."
            )


class UploadParser(MultiPartParser):
    spool_max_size = 256 * 1024
    ended = False

    def on_end(self) -> None:
        self.ended = True


@asynccontextmanager
async def read_uploads(
    request: Request, *, batch: bool, extension: str
) -> AsyncIterator[list["Upload"]]:
    options = require_media(request, b"multipart/form-data")
    if not options.get(b"boundary"):
        raise ApiError(
            400,
            "upload_boundary_missing",
            "The upload is missing its multipart boundary.",
        )
    parser = UploadParser(
        request.headers,
        request.stream(),
        max_files=float("inf"),
        max_fields=float("inf"),
    )
    try:
        form = await parser.parse()
    except (MultiPartException, MultipartParseError):
        raise ApiError(
            400, "upload_multipart_invalid", "The multipart upload could not be parsed."
        ) from None
    try:
        if not parser.ended:
            raise ApiError(
                400,
                "upload_incomplete",
                "The upload ended before the file transfer was complete.",
            )
        parts = form.multi_items()
        field = "files" if batch else "file"
        files = [
            value
            for name, value in parts
            if name == field and isinstance(value, UploadFile)
        ]
        if not files or len(parts) != len(files) or (not batch and len(files) != 1):
            raise ApiError(
                422,
                "upload_parts_invalid",
                f"Send the file upload under the {field} field.",
            )
        yield [await read_file(file, extension) for file in files]
    finally:
        await form.close()


@dataclass(frozen=True)
class Upload:
    filename: str
    digest: str
    file: UploadFile
    too_large: bool

    def fingerprint_parts(self) -> tuple[str, str]:
        return self.filename, self.digest


async def read_file(upload: UploadFile, extension: str) -> Upload:
    filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    filename = "".join(char for char in filename if unicodedata.category(char) != "Cc")
    filename = unicodedata.normalize("NFC", filename.strip()) or "upload." + extension
    digest = hashlib.sha256()
    size = 0
    while chunk := await upload.read(256 * 1024):
        digest.update(chunk)
        size += len(chunk)
    await upload.seek(0)
    return Upload(filename, digest.hexdigest(), upload, size > LIMIT)


def request_key(request: Request) -> str:
    headers = request.headers.getlist("idempotency-key")
    if len(headers) > 1:
        raise ApiError(
            400, "invalid_idempotency_key", "Send one valid Idempotency-Key header."
        )
    key = headers[0].strip(" \t") if headers else ""
    if not key:
        raise ApiError(
            400, "idempotency_key_required", "An Idempotency-Key header is required."
        )
    if not re.fullmatch(r"[!-~]{1,128}", key):
        raise ApiError(
            400, "invalid_idempotency_key", "Send one valid Idempotency-Key header."
        )
    return key


@dataclass(frozen=True)
class Submission:
    account_id: str
    operation: str
    target_id: str
    key: str
    fingerprint: str

    @classmethod
    def create(
        cls, account_id: str, operation: str, target_id: str, key: str, values: object
    ) -> "Submission":
        encoded = json.dumps(
            values, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        return cls(account_id, operation, target_id, key, fingerprint)

    @property
    def scope(self) -> tuple[str, str, str, str]:
        return self.account_id, self.operation, self.target_id, self.key

    async def replay(
        self, connection: Connection, now: datetime
    ) -> tuple[int, HttpData] | None:
        saved = await fetch(
            connection,
            """
            SELECT fingerprint, status, response FROM submissions
            WHERE account_id = %s AND operation = %s AND target_id = %s AND request_key = %s
              AND expires_at > %s
            """,
            (*self.scope, now),
        )
        if saved is None:
            return None
        if saved["response"] is None:
            raise not_found()
        if saved["fingerprint"] != self.fingerprint:
            raise ApiError(
                409,
                "idempotency_conflict",
                "This request key already saved different inputs.",
            )
        return saved["status"], saved["response"]

    async def remember(
        self,
        connection: Connection,
        now: datetime,
        status: int,
        body: HttpData,
        resources: list[str],
    ) -> tuple[int, HttpData]:
        await connection.execute(
            """
            INSERT INTO submissions (account_id, operation, target_id, request_key, expires_at,
                                     fingerprint, status, response, resources)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (account_id, operation, target_id, request_key) DO UPDATE SET
              expires_at = EXCLUDED.expires_at, fingerprint = EXCLUDED.fingerprint,
              status = EXCLUDED.status, response = EXCLUDED.response, resources = EXCLUDED.resources
            """,
            (
                *self.scope,
                now + timedelta(hours=24),
                self.fingerprint,
                status,
                Jsonb(body),
                resources,
            ),
        )
        return status, body


async def invalidate_submissions(connection: Connection, resources: list[str]) -> None:
    await connection.execute(
        """
        UPDATE submissions SET response = NULL, fingerprint = NULL, status = NULL, resources = '{}'
        WHERE resources && %s::text[]
        """,
        (resources,),
    )
