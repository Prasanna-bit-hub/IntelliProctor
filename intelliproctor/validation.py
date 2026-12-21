"""Checks on what admins type into the drive, track and question forms, and the error they
get back, shared by exams.py, tracks.py and the importers; and email addresses."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation


class ExamError(ValueError):
    """A request the admin can fix; ``field`` names the input at fault, if any."""

    def __init__(self, message: str, field: str | None = None, status: int = 400,
                 code: str = "invalid_field", **extra):
        super().__init__(message)
        self.message, self.field, self.status, self.code = message, field, status, code
        self.extra = extra

    def to_dict(self) -> dict:
        body = {"error": self.code, "message": self.message, **self.extra}
        if self.field:
            body["field"] = self.field
        return body


def text_field(data: dict, key: str, max_len: int, label: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ExamError(f"{label} is required.", key)
    value = value.strip()
    if len(value) > max_len:
        raise ExamError(f"{label} can be at most {max_len} characters.", key)
    return value


def int_field(data: dict, key: str, lo: int, hi: int) -> int:
    value = data.get(key)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ExamError(f"Enter a whole number from {lo} to {hi}.", key)
    return value


def optional_int(data: dict, key: str, lo: int, hi: int) -> int | None:
    """Like int_field, but empty (None or "") means "not set"."""
    if data.get(key) in (None, ""):
        return None
    return int_field(data, key, lo, hi)


def bool_field(data: dict, key: str) -> bool:
    if not isinstance(data.get(key), bool):
        raise ExamError("Must be true or false.", key)
    return data[key]


def marks_field(data: dict, key: str, lo: Decimal, hi: Decimal, label: str) -> Decimal:
    value = data.get(key)
    try:
        if isinstance(value, bool) or value is None or value == "":
            raise InvalidOperation
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ExamError(f"{label} must be a number.", key) from None
    if not number.is_finite() or number.as_tuple().exponent < -2:
        raise ExamError(f"{label} can have at most two decimal places.", key)
    if not lo <= number <= hi:
        raise ExamError(f"{label} must be from {lo} to {hi}.", key)
    return number


# A practical check, not RFC 5322: one @, a dot in the domain, no spaces or control
# characters. Whether the address works is only known when an email reaches it.
_PART = r"[^@\s\x00-\x1f\x7f<>]"
EMAIL_RE = re.compile(rf"^{_PART}{{1,64}}@{_PART}{{1,251}}\.[^@\s.\x00-\x1f\x7f<>]{{2,63}}$")


def clean_email(value) -> str | None:
    """The address in its stored form (trimmed, domain lowercased), or None if it isn't
    one."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) > 254 or not EMAIL_RE.match(value) or ".." in value.split("@")[1]:
        return None
    local, domain = value.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


def mask_email(email: str) -> str:
    """p.sharma@gmail.com -> p•••••@gmail.com: enough to recognise, not to read."""
    local, _, domain = (email or "").partition("@")
    return f"{local[:1]}•••••@{domain}" if local and domain else ""
