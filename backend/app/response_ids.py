"""Encode PostgreSQL identifiers as decimal strings at the HTTP boundary."""

from contextvars import ContextVar

from fastapi.responses import JSONResponse

numeric_ids = ContextVar("numeric_ids", default=False)
FORMAT_HEADER = "X-Clinic-ID-Format"
ACTOR_FIELDS = frozenset({
    "assigned_to", "approved_by", "confirmed_by", "handed_over_by", "opened_by", "ordered_by",
    "recorded_by", "resolved_by", "triggered_by", "uploaded_by",
})


def encode_ids(value, field=""):
    if isinstance(value, dict):
        return {name: encode_ids(item, name) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        singular = field[:-1] if field.endswith("_ids") else ""
        return [encode_ids(item, singular) for item in value]
    if type(value) is int and (field == "id" or field.endswith("_id") or field in ACTOR_FIELDS):
        return str(value)
    return value


class IdentifierJSONResponse(JSONResponse):
    def render(self, content):
        return super().render(content if numeric_ids.get() else encode_ids(content))
