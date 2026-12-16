"""اختبارات فهرس القيم الفئوية (توصية الفصل السادس — أعلى مضاعف دقة).

تغطية السلسلة كاملة:
  1. حتمية التنظيف والفرز والحدود والأمان (بلا اتصال).
  2. أخذ العيّنة عبر مؤشر مزيف: نجاح/تخطي الفشل/تخطي النص الحر/تخطي الجداول الضخمة.
  3. تدفق القيم: الاستبطان ← الوصف (DescribedColumn) ← مدخل الفهرس (searchable + metadata).
  4. الضم إلى برومبت وكيل SQL: وصف العمود يحمل القيم + مفاهيم المشهد تضمها.
"""

from __future__ import annotations

from typing import Any

from app.agents.sql_catalog import get_catalog
from app.llm.prompts.sql_generation import _build_catalog_schema
from app.services.onboarding.catalog.builder import semantic_entry_to_catalog_entry
from app.services.onboarding.discovery.categorical import (
    CATEGORICAL_DISTINCT_LIMIT,
    CATEGORICAL_PROMPT_VALUES,
    categorical_probe_sql,
    clean_categorical_values,
    is_categorical_candidate,
    sample_objects_categorical_values,
)
from app.services.onboarding.discovery.descriptions import DeterministicArabicDescriber
from app.services.onboarding.discovery.models import DescribedObject
from app.services.onboarding.indexing.builder import SemanticEntryBuilder
from app.services.onboarding.indexing.models import SemanticEntry

# ---------------------------------------------------------------------------
# 1) التنظيف والأهلية — حتمية بلا اتصال
# ---------------------------------------------------------------------------

def test_clean_values_sorted_deduped_and_capped():
    values = ["صنعاء", "تعز", "تعز", "", None, "عدن", "x" * 300]
    cleaned = clean_categorical_values(values, limit=3)
    # الفرز البنيوي على نقاط يونيكود: ت < ص < ع
    assert cleaned == ["تعز", "صنعاء", "عدن"]


def test_clean_values_drop_sql_like_and_secretish_values():
    values = ["طالب", "select x from t", "كلمة password", "postgresql://h:p@db", "عادي"]
    cleaned = clean_categorical_values(values)
    assert cleaned == ["طالب", "عادي"]  # الفرز البنيوي: ط < ع


def test_eligibility_rules_by_type():
    assert is_categorical_candidate(data_type="character varying(40)")
    assert is_categorical_candidate(data_type="text")
    assert is_categorical_candidate(data_type="USER-DEFINED")  # أنواع تعداد غالباً
    assert not is_categorical_candidate(data_type="integer")
    assert not is_categorical_candidate(data_type="timestamp with time zone")
    assert not is_categorical_candidate(data_type="jsonb")
    assert not is_categorical_candidate(data_type="uuid")
    assert not is_categorical_candidate(data_type="")


def test_probe_sql_quotes_identifiers_and_bounds_limit():
    sql, params = categorical_probe_sql(
        schema_name='pu"blic', table_name="op_student", column_name="ci'ty"
    )
    assert params == ()
    assert 'SELECT DISTINCT "ci' in sql or 'SELECT DISTINCT "ci''ty"' in sql
    assert f"LIMIT {CATEGORICAL_DISTINCT_LIMIT + 1}" in sql
    # الاقتباس يمنع كسر المعرفات ذات الأقواس المزدوجة
    assert '"pu""blic"' in sql


# ---------------------------------------------------------------------------
# 2) أخذ العيّنة — مؤشر مزيف
# ---------------------------------------------------------------------------

class FakeProbeCursor:
    """مؤشر يجيب عن استعلامات العيّنة فقط بقيم معدّة مسبقاً."""

    def __init__(self, values_by_key: dict[tuple[str, str, str], list[Any]]):
        self.values_by_key = values_by_key
        self.queries: list[str] = []

    def execute(self, query: str, params: tuple = ()) -> None:
        self.queries.append(query)
        key = self._key_of(query)
        self._rows = self.values_by_key.get(key, [])
        if key is None:
            raise RuntimeError("استعلام غير معروف")

    def fetchall(self):
        return list(self._rows)

    @staticmethod
    def _key_of(query: str) -> tuple[str, str, str] | None:
        # «SELECT DISTINCT "col" FROM "schema"."table" WHERE ...»
        if not query.startswith("SELECT DISTINCT"):
            return None
        parts = [p for p in query.split('"') if p.strip()]
        column = parts[1]
        schema = parts[3]
        table = parts[5]
        return schema, table, column


def _objects() -> list[dict[str, Any]]:
    return [
        {
            "schema": "public",
            "name": "op_student",
            "object_type": "table",
            "approximate_row_count": 500,
            "columns": [
                {"name": "id", "data_type": "integer"},
                {"name": "city", "data_type": "character varying(40)"},
                {"name": "program_name", "data_type": "character varying(80)"},
                {"name": "notes", "data_type": "text"},
                {
                    "name": "huge",
                    "data_type": "text",
                },
            ],
        },
        {
            "schema": "public",
            "name": "op_huge_table",
            "object_type": "table",
            "approximate_row_count": 10_000_000,
            "columns": [{"name": "kind", "data_type": "text"}],
        },
    ]


def test_sampler_enriches_only_eligible_bounded_columns():
    values = {
        ("public", "op_student", "city"): [("تعز",), ("صنعاء",), ("صنعاء",)],
        ("public", "op_student", "program_name"): [("علوم الحاسوب",), ("الهندسة المدنية",)],
        # نص حر: تمايز أعلى من الحد ← ليس فئوياً ← يُتخطى
        ("public", "op_student", "notes"): [(f"ملاحظة رقم {i}",) for i in range(250)],
        ("public", "op_student", "huge"): [("v",)] * (CATEGORICAL_DISTINCT_LIMIT + 2),
    }
    cursor = FakeProbeCursor(values)
    objects = _objects()
    enriched = sample_objects_categorical_values(cursor, objects)
    student = objects[0]
    by_name = {col["name"]: col for col in student["columns"]}
    assert by_name["city"]["categorical_values"] == ["تعز", "صنعاء"]  # مفروز حتمياً (ت < ص)
    assert by_name["program_name"]["categorical_values"] == ["الهندسة المدنية", "علوم الحاسوب"]
    # أعمدة تخطّت حد التمايز أو النص الحر لا تُخزَّن قيمها
    assert "categorical_values" not in by_name["notes"]
    assert "categorical_values" not in by_name["huge"]
    assert "categorical_values" not in by_name["id"]
    # الجدول الضخم لم يُعيّن إطلاقاً (خارج حدود عدد الصفوف)
    assert all(
        'FROM "public"."op_huge_table"' not in q for q in cursor.queries
    )
    assert enriched == 2


def test_sampler_skips_failing_columns_silently():
    class ExplodingCursor(FakeProbeCursor):
        def execute(self, query, params=()):
            raise RuntimeError("صلاحية مرفوضة")

    objects = _objects()
    enriched = sample_objects_categorical_values(ExplodingCursor({}), objects)
    assert enriched == 0  # لا انفجار ولا قيم — الاستبطان يستمر
    assert all("categorical_values" not in col for obj in objects for col in obj["columns"])


def test_sampler_respects_global_deadline():
    import time

    values = {("public", "op_student", "city"): [("تعز",)]}
    cursor = FakeProbeCursor(values)
    objects = _objects()
    enriched = sample_objects_categorical_values(
        cursor, objects, deadline=time.monotonic() - 1
    )
    assert enriched == 0
    assert cursor.queries == []


# ---------------------------------------------------------------------------
# 3) التدفق عبر الوصف والفهرسة
# ---------------------------------------------------------------------------

def _described_object_with_values() -> DescribedObject:
    describer = DeterministicArabicDescriber()
    raw = {
        "object_ref": "SRC::public::v_student_profile",
        "schema": "public",
        "name": "v_student_profile",
        "schema_qualified_name": "public.v_student_profile",
        "object_type": "view",
        "comment": "ملف الطالب",
        "approximate_row_count": 500,
        "columns": [
            {
                "name": "city",
                "data_type": "character varying(40)",
                "nullable": True,
                "ordinal_position": 1,
                "comment": "المدينة",
                "categorical_values": ["تعز", "صنعاء"],
            },
            {
                "name": "student_name",
                "data_type": "character varying(120)",
                "nullable": True,
                "ordinal_position": 2,
                "comment": "الاسم",
            },
        ],
        "primary_keys": [],
        "foreign_keys": [],
        "unique_constraints": [],
        "indexes": [],
    }
    described = describer.describe_object(raw)
    return described


def test_describe_column_carries_categorical_values():
    described = _described_object_with_values()
    by_name = {col.name: col for col in described.columns}
    assert by_name["city"].categorical_values == ("تعز", "صنعاء")
    assert by_name["student_name"].categorical_values == ()


def test_indexing_builder_embeds_values_in_column_entry():
    described = _described_object_with_values()
    builder = SemanticEntryBuilder()
    entries = _SemanticEntryBuilder_build(builder, described)
    col_entry = next(
        e for e in entries if e.entry_type == "column" and e.technical_name.endswith("city")
    )
    assert "قيم معروفة" in col_entry.searchable_text
    assert "تعز" in col_entry.searchable_text and "صنعاء" in col_entry.searchable_text
    assert col_entry.metadata_payload["categorical_values"] == ["تعز", "صنعاء"]
    view_entry = next(e for e in entries if e.entry_type == "view")
    assert "تعز" in view_entry.searchable_text  # قيم الأعمدة في نص المشهد أيضاً
    assert view_entry.metadata_payload["columns"][0]["categorical_values"] == ["تعز", "صنعاء"]


# ---------------------------------------------------------------------------
# 4) الضم إلى كتالوج SQL وبرومبت التوليد
# ---------------------------------------------------------------------------

def _view_entry_with_values() -> SemanticEntry:
    return SemanticEntry(
        entry_id="ent-view",
        tenant_id="t",
        source_id="SRC",
        schema_name="public",
        schema_qualified_name="public.v_student_profile",
        object_ref="SRC::public::v_student_profile",
        entry_type="view",
        technical_name="v_student_profile",
        label_ar="ملف الطالب",
        description_ar="بيان: الملف الشخصي للطالب",
        description_source="database_comment",
        classification="public",
        concepts=("طالب", "ملف"),
        synonyms=(),
        searchable_text="مشهد: ...",
        metadata_payload={
            "columns": [
                {
                    "name": "city",
                    "data_type": "character varying(40)",
                    "ar_type": "نص",
                    "label_ar": "المدينة",
                    "description_ar": "المدينة",
                    "categorical_values": ["تعز", "صنعاء", "عدن"],
                },
                {
                    "name": "student_name",
                    "data_type": "character varying(120)",
                    "ar_type": "نص",
                    "label_ar": "الاسم",
                    "description_ar": "الاسم",
                },
            ]
        },
        metadata_fingerprint="fp",
        content_hash="ch",
        embedding_config_id="mock",
        catalog_version="v2",
        rules_version="r1",
    )


def test_catalog_entry_carries_values_in_description_and_concepts():
    entry = semantic_entry_to_catalog_entry(_view_entry_with_values())
    city_col = next(c for c in entry.columns if c.name == "city")
    assert "قيم معروفة" in city_col.description
    assert "تعز" in city_col.description
    # المفاهيم تضم القيم — ترشيح «طلاب تعز» يطابق المشهد
    assert "تعز" in entry.concepts and "عدن" in entry.concepts
    # عمود بلا قيم يبقى بلا لواحق
    name_col = next(c for c in entry.columns if c.name == "student_name")
    assert "قيم معروفة" not in name_col.description


def test_sql_prompt_contains_known_values():
    entry = semantic_entry_to_catalog_entry(_view_entry_with_values())
    schema_text = _build_catalog_schema([entry])
    assert "قيم معروفة: تعز، صنعاء، عدن" in schema_text


def test_prompt_values_bounded_for_wide_columns():
    payload = _view_entry_with_values().metadata_payload
    payload["columns"][0]["categorical_values"] = [f"قيمة{i}" for i in range(50)]
    entry = semantic_entry_to_catalog_entry(_view_entry_with_values())
    city_col = next(c for c in entry.columns if c.name == "city")
    shown = city_col.description.count("قيمة")
    assert shown <= CATEGORICAL_PROMPT_VALUES


def test_static_v1_catalog_untouched_by_categorical_index():
    """العقد المجمد فوق v1 لا يتأثر — القيم تظهر فقط من الفهرس الدلالي v2."""
    entries = get_catalog()
    for entry in entries:
        for col in entry.columns:
            assert "قيم معروفة" not in col.description
        assert entry.source == "static_v1"


# ---------------------------------------------------------------------------
# مساعد البناء من كائنات موصوفة (يحاكي مسار التقرير الحقيقي)
# ---------------------------------------------------------------------------

def _report_from_described(described: DescribedObject):
    from app.services.onboarding.discovery.models import (
        CatalogCounts,
        DiscoveryReport,
    )

    return DiscoveryReport(
        rules_version="test-rules",
        catalog_fingerprint="fp",
        structural_fingerprint="sfp",
        source_summary={},
        schemas=("public",),
        counts=CatalogCounts(
            tables=0, views=1, total_objects=1, columns=len(described.columns),
            primary_keys=0, foreign_keys=0, unique_constraints=0, indexes=0, schemas=1,
        ),
        objects=(described,),
        relationships=(),
    )


def _SemanticEntryBuilder_build(self, described):
    return self.build_from_report(
        _report_from_described(described),
        tenant_id="t",
        source_id="SRC",
        embedding_config_id="mock",
    )


def test_semantic_entry_builder_build_method_includes_values():
    """المسار الرسمي build_from_report يمرر القيم كما يمررها الوكيل الفرعي أعلاه."""
    described = _described_object_with_values()
    builder = SemanticEntryBuilder()
    entries = _SemanticEntryBuilder_build(builder, described)
    view_entry = next(e for e in entries if e.entry_type == "view")
    assert view_entry.metadata_payload["columns"][0]["categorical_values"] == ["تعز", "صنعاء"]
