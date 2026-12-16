"""نقاط نهاية التقارير التحليلية والتصدير — /api/v1/reports (سقالة Sprint 3 — UC-03 / FR-24).

مُوصَّلة مسبقاً في router.py لمنع تعارض الفروع المتوازية على الملفات المشتركة (ADR-004 / ADR-011).
يُستكمل تنفيذها في مهمة وكيل التقارير ومحرك التصدير (Sprint 3):
  - POST /api/v1/reports/export   تصدير التقرير المنسق بصيغ PDF / Excel / CSV ضمن صلاحيات RBAC
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/reports", tags=["التقارير والتصدير"])
