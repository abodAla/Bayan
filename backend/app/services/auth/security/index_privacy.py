"""Reduce discovery metadata before it feeds embeddings, concepts or stored JSON."""

from __future__ import annotations

from dataclasses import replace

from app.services.onboarding.discovery.models import DescribedObject

from .classification import FieldKind, classify_field
from .masking import HIDDEN, redact_text
from .models import SecurityTier

# Preserve ADR-010 for low-risk categories only. Free-form samples are never needed.
_CATEGORIES = {"city", "country", "program_name", "batch_name", "status", "category"}


def prepare_object(obj: DescribedObject, level: str, override: dict):
    tier = SecurityTier.parse(level)
    if tier is SecurityTier.BLACKLIST:
        return None
    public = tier is SecurityTier.PUBLIC
    columns = []
    for col in obj.columns:
        field = classify_field(vars(col))
        if field.kind is FieldKind.SECRET:
            return None
        safe_values = ()
        kind = field.kind
        if any(HIDDEN in redact_text(v) for v in col.categorical_values):
            if kind is FieldKind.UNCLASSIFIED:
                kind = FieldKind.SENSITIVE
        if kind is FieldKind.UNCLASSIFIED and public:
            if col.name.lower() in _CATEGORIES:
                safe_values = col.categorical_values
            columns.append(replace(
                col, categorical_values=safe_values,
                label_ar=redact_text(col.label_ar), description_ar=redact_text(col.description_ar),
                semantic_type=redact_text(col.semantic_type),
            ))
        else:
            # Retain classification even when its only evidence was a removed sample.
            columns.append(replace(
                col, label_ar=col.name, description_ar=col.name, categorical_values=(),
                semantic_type=kind.value if kind is not FieldKind.UNCLASSIFIED else "unknown",
            ))

    def description(key):
        if not public:
            return obj.name
        return redact_text(str(override.get(key) or getattr(obj, key)))

    safe = replace(
        obj, label_ar=description("label_ar"), description_ar=description("description_ar"),
        columns=tuple(columns),
    )
    terms = {
        key: tuple(redact_text(str(item)) for item in override.get(key, ())) if public else ()
        for key in ("concepts", "synonyms")
    }
    return safe, terms
