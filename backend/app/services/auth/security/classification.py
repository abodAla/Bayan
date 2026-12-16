"""Conservative, deterministic sensitive-column discovery.

Uses the existing semantic index columns metadata (names, Arabic labels,
semantic types, key flags and bounded sample patterns). No LLM, external
service, or new database sampling. Results contain no sample values or raw
descriptions. Unknown is a review obligation, not proof that a column is safe.
The masking and catalog sanitization stages consume these findings later.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from app.services.auth.tenant_scope import _valid_identifier
from app.services.onboarding.indexing.models import SemanticEntry

from .models import ResourcePolicy


class FieldKind(str, Enum):
    SECRET = "secret"
    EMAIL = "email"
    PHONE = "phone"
    PERSONAL_IDENTIFIER = "personal_identifier"
    PERSON_NAME = "person_name"
    SENSITIVE = "sensitive"
    UNCLASSIFIED = "unclassified"


class FieldHandling(str, Enum):
    BLOCK = "block"
    PROTECT = "protect"
    REVIEW = "review"


class FieldEvidence(str, Enum):
    TECHNICAL_NAME = "technical_name"
    SEMANTIC_METADATA = "semantic_metadata"
    KEY_METADATA = "key_metadata"
    TYPE_METADATA = "type_metadata"
    SAMPLE_PATTERN = "sample_pattern"
    NO_EVIDENCE = "no_evidence"


@dataclass(frozen=True)
class FieldAssessment:
    column: str
    kind: FieldKind
    evidence: FieldEvidence

    @property
    def handling(self) -> FieldHandling:
        if self.kind is FieldKind.SECRET:
            return FieldHandling.BLOCK
        if self.kind is FieldKind.UNCLASSIFIED:
            return FieldHandling.REVIEW
        return FieldHandling.PROTECT


_ARABIC_TRANSLATION = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه",
})


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    # Recognize emailAddress, APIKey, employeeID, and separated SQL names.
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    text = re.sub(r"[\u0640\u064b-\u065f\u0670]", "", text)
    text = text.translate(_ARABIC_TRANSLATION).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


# Highest-risk evidence is evaluated first, including Arabic field labels.
_RULES = (
    (FieldKind.SECRET, (
        "password", "passwd", "pwd", "secret", "credential", "credentials",
        "api key", "apikey", "access token", "refresh token", "session token",
        "auth token", "token", "private key", "dsn", "conninfo", "connection string",
        "otp", "pin code", "كلمة المرور", "كلمات المرور", "كلمة السر",
        "مفتاح خاص", "رمز الدخول", "رمز التحقق",
    )),
    (FieldKind.EMAIL, (
        "email", "e mail", "emailaddress", "mail address", "البريد الإلكتروني",
        "بريد إلكتروني", "البريد الالكتروني",
    )),
    (FieldKind.PHONE, (
        "phone", "telephone", "mobile", "cellphone", "cell phone", "msisdn",
        "fax", "contact number", "هاتف", "الهاتف", "جوال", "الجوال", "رقم التواصل",
    )),
    (FieldKind.PERSONAL_IDENTIFIER, (
        "id", "uuid", "identifier", "foreign key", "national id", "passport",
        "ssn", "social security", "roll number", "registration number",
        "student number", "employee number", "employee code", "customer number",
        "personal number", "رقم الهوية", "الرقم الوطني", "رقم القيد",
        "رقم الطالب", "الرقم الوظيفي", "رقم جواز السفر", "معرف", "المعرف",
    )),
    (FieldKind.PERSON_NAME, (
        "full name", "first name", "last name", "given name", "surname",
        "student name", "employee name", "customer name", "person name",
        "patient name", "partner name", "user name", "الاسم الكامل",
        "اسم الطالب", "اسم الموظف", "اسم العميل", "اسم المريض", "اسم المستخدم",
    )),
    (FieldKind.SENSITIVE, (
        "sensitive", "birth date", "date of birth", "dob", "address", "home address",
        "salary", "wage", "diagnosis", "medical", "health", "religion",
        "gender", "bank account", "account number", "iban", "credit card",
        "card number", "latitude", "longitude", "تاريخ الميلاد", "عنوان السكن",
        "الراتب", "راتب", "التشخيص", "الديانة", "الجنس", "الحساب البنكي",
        "رقم البطاقة",
    )),
)
_NORMALIZED_RULES = tuple(
    (kind, tuple(_normalize(term) for term in terms)) for kind, terms in _RULES
)
_EMAIL_PATTERN = re.compile(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+")
_PHONE_PATTERN = re.compile(r"\+[0-9][0-9 ()-]{6,24}[0-9]")
_SECRET_PATTERN = re.compile(
    r"(?:postgres(?:ql)?://|password\s*=|api[_ -]?key\s*=|bearer\s+[^\s]+)",
    re.IGNORECASE,
)
_PRIORITY = {kind: rank for rank, (kind, _) in enumerate(_RULES)}


def _metadata_text(column: Mapping, key: str) -> str:
    value = column.get(key, "")
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("Invalid column metadata")
    return _normalize(value)


def _contains(text: str, term: str) -> bool:
    return f" {term} " in f" {text} "


def classify_field(column: Mapping) -> FieldAssessment:
    """Return an evidence category, not a permission or a data-tier downgrade."""
    if not isinstance(column, Mapping):
        raise ValueError("Invalid column metadata")
    name = column.get("name")
    if not _valid_identifier(name) or len(name) > 255:
        raise ValueError("Invalid column name")
    technical = _normalize(name)
    if not technical:
        raise ValueError("Invalid column name")
    metadata = " ".join(
        _metadata_text(column, key)
        for key in ("semantic_type", "label_ar", "description_ar")
    )
    data_type = _metadata_text(column, "data_type")
    for key in ("primary_key", "foreign_key"):
        if key in column and type(column[key]) is not bool:
            raise ValueError("Invalid key metadata")

    samples = column.get("categorical_values", ())
    if (
        not isinstance(samples, (list, tuple))
        or len(samples) > 200
        or any(not isinstance(v, str) or len(v) > 512 for v in samples)
    ):
        raise ValueError("Invalid categorical metadata")

    findings: list[tuple[FieldKind, FieldEvidence]] = []
    if technical in {"name", "الاسم", "اسم", "username", "fullname"}:
        findings.append((FieldKind.PERSON_NAME, FieldEvidence.TECHNICAL_NAME))
    for kind, terms in _NORMALIZED_RULES:
        if any(_contains(technical, term) for term in terms):
            findings.append((kind, FieldEvidence.TECHNICAL_NAME))
        if any(_contains(metadata, term) for term in terms):
            findings.append((kind, FieldEvidence.SEMANTIC_METADATA))
    if column.get("primary_key") or column.get("foreign_key"):
        findings.append((FieldKind.PERSONAL_IDENTIFIER, FieldEvidence.KEY_METADATA))
    if data_type in {"uuid", "uniqueidentifier"}:
        findings.append((FieldKind.PERSONAL_IDENTIFIER, FieldEvidence.TYPE_METADATA))
    if data_type in {"inet", "cidr", "macaddr", "macaddr8"}:
        findings.append((FieldKind.SENSITIVE, FieldEvidence.TYPE_METADATA))

    # Only high-confidence sample patterns; arbitrary numbers are not phones.
    # Never store the matching sample or repeat it in an exception.
    for sample in samples:
        value = unicodedata.normalize("NFKC", sample).strip()
        if _SECRET_PATTERN.search(value):
            findings.append((FieldKind.SECRET, FieldEvidence.SAMPLE_PATTERN))
        elif _EMAIL_PATTERN.fullmatch(value):
            findings.append((FieldKind.EMAIL, FieldEvidence.SAMPLE_PATTERN))
        elif _PHONE_PATTERN.fullmatch(value) and 8 <= sum(c.isdigit() for c in value) <= 15:
            findings.append((FieldKind.PHONE, FieldEvidence.SAMPLE_PATTERN))

    if not findings:
        return FieldAssessment(name, FieldKind.UNCLASSIFIED, FieldEvidence.NO_EVIDENCE)
    kind, evidence = min(findings, key=lambda item: _PRIORITY[item[0]])
    return FieldAssessment(name, kind, evidence)


def classify_entry_fields(entry: SemanticEntry) -> tuple[FieldAssessment, ...]:
    """Inspect the actual active view/table metadata without changing the index.

    Reject missing, oversized or ambiguous metadata instead of silently
    dropping columns. A field finding never authorizes access to its resource.
    """
    ResourcePolicy.from_entry(entry)
    payload = entry.metadata_payload
    if not isinstance(payload, Mapping):
        raise ValueError("Invalid resource metadata")
    columns = payload.get("columns")
    if not isinstance(columns, (list, tuple)) or not 1 <= len(columns) <= 512:
        raise ValueError("Missing or invalid resource columns")
    results = tuple(classify_field(column) for column in columns)
    names = [_normalize(result.column) for result in results]
    if len(names) != len(set(names)):
        raise ValueError("Ambiguous resource columns")
    return results
