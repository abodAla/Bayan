"""Server-side release of typed fields and defensive filtering of unstructured text."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from app.services.onboarding.governance.identity import AuthorizationError

from .classification import FieldKind

HIDDEN = "***"
_PRIVATE = re.compile(
    r"(?i)(?:postgres(?:ql)?|mysql|mongodb|redis)://\S+"
    r"|(?:\b(?:password|passwd|pwd|token|secret|api[ _-]?key|authorization|bearer)"
    r"|كلمة المرور|كلمة السر|رمز الدخول|مفتاح خاص)\s*(?:[:=]\s*|\s+)[^\n؛,،]+"
    r"|\b(?:sk-|ghp_|AIza)[\w-]{10,}"
    r"|[\w.+%-]{1,128}@[^\s@,،;؛]+"
    r"|\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b"
    r"|\b(?:EMP|YU|STU|NID)[-_]?\d[\d-]{3,}\b"
    r"|(?:\+?\d[ ().-]?){6,}\d"
    r"|(?:رقم (?:القيد|الهوية|الموظف|الطالب)|الرقم الوطني|اسم (?:الموظف|الطالب|العميل)"
    r"|الاسم الكامل|full[ _]name|employee[ _]id|student[ _]id)\s*[:=]\s*[^\n؛,،]+"
)


def redact_text(text: str) -> str:
    """Best effort for prose. Structured fields always use their source classification."""
    if not isinstance(text, str):
        raise TypeError("Expected text")
    normalized = unicodedata.normalize("NFKC", text)
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    return _PRIVATE.sub(HIDDEN, normalized)


def denied() -> AuthorizationError:
    return AuthorizationError("data_access_denied", "تعذر التحقق من صلاحية البيانات.")


@dataclass(frozen=True)
class OutputField:
    name: str
    kind: FieldKind


class DataMaskingEngine:
    """Use a fixed mask for derived or malformed values. Never stringify arbitrary objects."""

    @staticmethod
    def mask(value: object, kind: FieldKind) -> object:
        if not isinstance(kind, FieldKind) or kind is FieldKind.SECRET:
            raise denied()
        if value is None:
            return None
        if kind is FieldKind.UNCLASSIFIED:
            if type(value) is str:
                return redact_text(value)
            if type(value) in (int, bool, date, datetime, time):
                return value
            if type(value) in (Decimal, float) and math.isfinite(value):
                return value
            if type(value) is UUID:
                return HIDDEN
            raise denied()
        if type(value) not in (str, int, UUID):
            return HIDDEN
        text = str(value).strip()
        if kind is FieldKind.EMAIL and re.fullmatch(r"[^\s@]{2,}@[^\s@]+\.[^\s@.]+", text):
            return text[0] + "***@***"
        if kind is FieldKind.PHONE and re.fullmatch(r"\+?[\d ()-]+", text):
            digits = "".join(c for c in text if c.isdecimal())
            if 8 <= len(digits) <= 15:
                return "*******" + digits[-2:]
        if kind is FieldKind.PERSONAL_IDENTIFIER and re.fullmatch(r"[\w-]{9,}", text):
            return "********" + text[-4:]
        if kind is FieldKind.PERSON_NAME:
            names = text.split()
            if 1 <= len(names) <= 6 and all(n.isalpha() and len(n) > 1 for n in names):
                return " ".join(n[0] + "***" for n in names)
        return HIDDEN

    @classmethod
    def release(cls, fields: tuple[OutputField, ...], names: tuple[str, ...], rows: list):
        """Check the actual cursor description before building any dictionaries."""
        if (
            not fields or names != tuple(f.name for f in fields)
            or len({n.casefold() for n in names}) != len(names)
        ):
            raise denied()
        safe = []
        for row in rows:
            if not isinstance(row, (tuple, list)) or len(row) != len(fields):
                raise denied()
            safe.append({
                f.name: cls.mask(value, f.kind) for f, value in zip(fields, row, strict=True)
            })
        return safe
