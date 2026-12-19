"""What drf-spectacular cannot work out by itself."""

from drf_spectacular.extensions import OpenApiAuthenticationExtension

PROBLEM = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message"],
            "properties": {
                "code": {"type": "string", "description": "For a program to act on. It does not change."},
                "message": {"type": "string", "description": "For a person to read."},
                "fields": {
                    "type": "object",
                    "description": "With `invalid`: what is wrong with each field.",
                    "additionalProperties": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
    },
}

REFUSALS = {
    "400": "Something sent is not right. `fields` says what.",
    "401": "No key or token, or it does not work any more.",
    "403": "It may not do this, or the hospital's account does not allow it now.",
    "404": "There is no such record at this hospital.",
    "409": "A rule of the hospital says no, such as a time that is full.",
    "429": "Too many calls. `Retry-After` says how many seconds to wait.",
}


class BearerScheme(OpenApiAuthenticationExtension):
    target_class = "apps.api.base.HospitalAuthentication"
    name = "bearer"

    def get_security_definition(self, auto_schema):
        return {"type": "http", "scheme": "bearer", "description": "An API key or an access token."}


def add_refusals(result, generator, request, public):
    """Every call can be refused, and always in the same shape."""
    result.setdefault("components", {}).setdefault("schemas", {})["Problem"] = PROBLEM
    content = {"application/json": {"schema": {"$ref": "#/components/schemas/Problem"}}}
    for path, calls in result["paths"].items():
        for method, call in calls.items():
            if method not in ("get", "post", "patch"):
                continue
            codes = ["400", "401", "403", "429"]
            codes += ["404"] if "{id}" in path else []
            codes += ["409"] if method != "get" and "/auth/" not in path else []
            for code in sorted(codes):
                call["responses"].setdefault(code, {"description": REFUSALS[code], "content": content})
    return result
