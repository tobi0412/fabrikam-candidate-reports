"""Claims supplied by Container Apps authentication on the portal's private API path."""

import base64
import binascii
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError

from fabrikam.api.http import ApiError

MS_IDENTITY = "http://schemas.microsoft.com/identity/claims/"
MS_ROLE = "http://schemas.microsoft.com/ws/2008/06/identity/claims/role"


class Claim(BaseModel):
    typ: str
    val: str


class Principal(BaseModel):
    auth_typ: Literal["aad"]
    claims: list[Claim]


@dataclass(frozen=True)
class EntraUser:
    account_id: str
    username: str
    role: Literal["Consultant", "Manager"]


def principal_user(headers: list[str], tenant: UUID) -> EntraUser:
    invalid = ApiError(
        401, "authentication_required", "Sign in with Microsoft to continue."
    )
    if len(headers) != 1:
        raise invalid
    try:
        principal = Principal.model_validate_json(
            base64.b64decode(headers[0], validate=True)
        )
        tenants = {
            UUID(c.val)
            for c in principal.claims
            if c.typ in {"tid", MS_IDENTITY + "tenantid"}
        }
        objects = {
            UUID(c.val)
            for c in principal.claims
            if c.typ in {"oid", MS_IDENTITY + "objectidentifier"}
        }
    except (ValueError, binascii.Error, ValidationError):
        raise invalid from None
    if tenants != {tenant} or len(objects) != 1:
        raise invalid
    roles = {c.val for c in principal.claims if c.typ in {"roles", MS_ROLE}}
    username = next(
        (
            c.val
            for key in (
                "preferred_username",
                "upn",
                "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn",
                "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
            )
            for c in principal.claims
            if c.typ == key and c.val.strip()
        ),
        None,
    )
    if (
        not username
        or any(c.typ == "idtyp" and c.val == "app" for c in principal.claims)
        or not roles.intersection({"Consultant", "Manager"})
    ):
        raise ApiError(
            403, "forbidden", "Ask your administrator to assign a Fabrikam portal role."
        )
    return EntraUser(
        f"entra:{tenant}:{objects.pop()}",
        username,
        "Manager" if "Manager" in roles else "Consultant",
    )
