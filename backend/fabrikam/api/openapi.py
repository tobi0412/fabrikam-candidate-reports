"""OpenAPI for the portal's explicit transport validation and route models."""

import json
from typing import Literal

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

from fabrikam.api.dependencies import COOKIE, both, manager
from fabrikam.api.http import HttpData, Input


def transport(
    body: type[Input] | Literal["batch", "file"] | None = None, *, keyed: bool = False
) -> HttpData:
    metadata: HttpData = {}
    if keyed:
        metadata["parameters"] = [
            {
                "in": "header",
                "name": "Idempotency-Key",
                "required": True,
                "schema": {"type": "string", "minLength": 1, "maxLength": 128},
            }
        ]
    if body is None:
        return metadata
    if isinstance(body, str):
        media = "multipart/form-data"
        file_schema = {"type": "string", "format": "binary"}
        properties = (
            {"files": {"type": "array", "items": file_schema, "minItems": 1}}
            if body == "batch"
            else {"file": file_schema}
        )
        schema = {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }
    else:
        media = "application/json"
        schema = body.model_json_schema(ref_template="#/components/schemas/{model}")
    metadata["requestBody"] = {"required": True, "content": {media: {"schema": schema}}}
    return metadata


def generate(application: FastAPI, portal_routes: list[APIRoute]) -> dict[str, object]:
    document = get_openapi(
        title=application.title,
        version=application.version,
        routes=application.routes,
        servers=[{"url": "/api/v1"}],
    )
    paths = document["paths"]
    components = document["components"]
    for route in portal_routes:
        methods = paths["/api/v1" + route.path]
        calls = {dep.call for dep in route.dependant.dependencies}
        access = (
            "Manager"
            if manager in calls
            else "Both"
            if both in calls
            else "Credentials"
        )
        for method in route.methods:
            operation = methods[method.lower()]
            schema = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            components["schemas"].update(schema.pop("$defs", {}))
            operation["x-access"] = access
            operation["security"] = [] if access == "Credentials" else [{"session": []}]
            if method in {"POST", "PATCH", "DELETE"}:
                operation.setdefault("parameters", []).append(
                    {
                        "in": "header",
                        "name": "Origin",
                        "required": True,
                        "schema": {"type": "string"},
                    }
                )
            responses = operation["responses"]
            responses.pop("422", None)
            responses["default"] = {
                "description": "Workflow error",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/Error"}
                    }
                },
            }
    document["paths"] = {
        path.removeprefix("/api/v1"): value for path, value in paths.items()
    }
    components["securitySchemes"] = {
        "session": {"type": "apiKey", "in": "cookie", "name": COOKIE}
    }
    for framework_schema in ("HTTPValidationError", "ValidationError"):
        components["schemas"].pop(framework_schema, None)
    components["schemas"]["Error"] = {
        "type": "object",
        "required": ["code", "message"],
        "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
    }
    return document


if __name__ == "__main__":
    from fabrikam.api.app import app

    print(json.dumps(app.openapi(), indent=2))
