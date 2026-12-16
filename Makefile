# =============================================================================
# بيان — أوامر التطوير الشائعة
# =============================================================================
# الاستخدام: make <الأمر>   (أو make وحده لعرض هذه القائمة)
# القاعدة التجريبية الموحدة للجامعة (الموصى بها لكل الفريق): make dev-db

.DEFAULT_GOAL := help
.PHONY: help setup infra dev-db llm up down ps logs backend-dev frontend-dev test lint fmt onboarding index-docs admin

# مفسّر Python الذي يُتوقع وجود psycopg لديه:
# بيئة backend الافتراضية أولاً، ثم بيئة جذر المستودع، ثم python3 النظام
PY_RUN := $(shell if [ -x backend/.venv/bin/python ]; then echo backend/.venv/bin/python; elif [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)

help: ## عرض هذه القائمة
        @grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## تجهيز بيئة التطوير المحلية (venv + اعتماديات + env)
        bash scripts/dev_setup.sh

infra: ## تشغيل البنية التحتية فقط (db + redis — قاعدة واحدة لكل شيء: pgvector للفهرس والذاكرة)
        docker compose up -d db redis
        @echo "قاعدة البيانات (pgvector): localhost:5432 | Redis: localhost:6379"

# تجهيز القاعدة التجريبية الموحدة للجامعة بأمر واحد:
# تشغيل university-db + المخطط + البيانات الاصطناعية + المشاهد + دور القراءة + التحقق
dev-db: ## تجهيز القاعدة التجريبية الموحدة للجامعة (university-db على 5433)
        docker compose up -d university-db
        @echo "⏳ في انتظار جاهزية قاعدة الجامعة (university-db)..."
        @for i in $$(seq 1 60); do \
                docker compose exec -T university-db pg_isready -U odoo -d university >/dev/null 2>&1 && break; \
                sleep 1; \
        done
        @docker compose exec -T university-db pg_isready -U odoo -d university >/dev/null 2>&1 \
                || { echo "❌ لم تصبح قاعدة الجامعة جاهزة خلال 60 ثانية"; exit 1; }
        @echo "📐 تطبيق المخطط (01_schema.sql)..."
        docker compose exec -T university-db psql -X -v ON_ERROR_STOP=1 -U odoo -d university < database/university_demo/01_schema.sql
        @echo "🌱 تعبئة البيانات الاصطناعية العربية (02_seed.py)..."
        $(PY_RUN) database/university_demo/02_seed.py --dsn postgresql://odoo:odoo@localhost:5433/university
        @echo "👀 إنشاء المشاهد ودور القراءة فقط (03_views_and_reader.sql + 04_views.sql)..."
        docker compose exec -T university-db psql -X -v ON_ERROR_STOP=1 -U odoo -d university < database/university_demo/03_views_and_reader.sql
        docker compose exec -T university-db psql -X -v ON_ERROR_STOP=1 -U odoo -d university < database/university_demo/04_views.sql
        @echo "🔍 التحقق الشامل (verify.sh)..."
        bash database/university_demo/verify.sh
        @echo ""
        @echo "✅ القاعدة التجريبية الموحدة جاهزة: localhost:5433/university"
        @echo "   الاتصال بصلاحية القراءة فقط:"
        @echo "   PGPASSWORD=bayan_dev_reader psql -h localhost -p 5433 -U bayan_reader -d university"

llm: ## تشغيل Ollama المحلي + سحب النموذجين (qwen2.5:14b للمحادثة + bge-m3 للتضمين)
        docker compose --profile llm up -d ollama
        docker compose exec ollama ollama pull qwen2.5:14b
        docker compose exec ollama ollama pull bge-m3

up: ## تشغيل المكدس كاملاً (بناء الصور عند أول مرة)
        docker compose up -d --build

down: ## إيقاف كل الخدمات
        docker compose down

ps: ## حالة الخدمات
        docker compose ps

logs: ## متابعة سجلات كل الخدمات (Ctrl+C للخروج)
        docker compose logs -f

backend-dev: ## تشغيل backend محلياً مع إعادة تحميل (يتطلب make infra أولاً)
        cd backend && $(if $(wildcard .venv),.venv/bin/uvicorn,uvicorn) app.main:app --reload --port 8000

frontend-dev: ## تشغيل frontend محلياً مع إعادة تحميل
        cd frontend && npm run dev

test: ## تشغيل اختبارات backend
        cd backend && $(PY_RUN) -m pytest tests -q

lint: ## فحص جودة الكود (ruff)
        cd backend && $(PY_RUN) -m ruff check app tests

fmt: ## تنسيق الكود تلقائياً
        cd backend && $(PY_RUN) -m ruff format app tests && $(PY_RUN) -m ruff check --fix app tests

# =============================================================================
# التهيئة الدلالية الموحدة (Sprint 1 — Issue #7):
#   استبطان القاعدة المضبوطة <- وصف عربي حتمي <- تضمين <- حفظ pgvector <- تقرير
# =============================================================================
onboarding: ## تشغيل سلسلة التهيئة الدلالية الحتمية الموحدة (pgvector + Catalog v2)
        PYTHONPATH=backend $(if $(wildcard backend/.venv/Scripts/python.exe),backend/.venv/Scripts/python.exe,$(PY_RUN)) -m app.services.onboarding.cli --tenant $(or $(ONBOARDING_TENANT),university-demo) --source-id $(or $(ONBOARDING_SOURCE_ID),SRC-UNIVERSITY)

index-docs: ## فهرسة اللوائح التجريبية الخمس للمستأجر university-demo في pgvector
        PYTHONPATH=backend $(if $(wildcard backend/.venv/Scripts/python.exe),backend/.venv/Scripts/python.exe,$(PY_RUN)) -m app.services.ingestion.seed_demo

# =============================================================================
# زرع المشرف الافتتاحي (أعلام الإنتاج — ADR-009):
#   ينشئ أول حساب مدير فقط إن كان جدول bay_users فارغاً تماماً (بلا أي مساس
#   بحسابات قائمة). يتطلب ضبط ADMIN_EMAIL وADMIN_INITIAL_PASSWORD في backend/.env
#   — احذف كلمة المرور من المتغيرات بعد أول دخول ناجح وغيّرها من الواجهة.
# =============================================================================
admin: ## زرع حساب المشرف الافتتاحي (فقط إن لم يوجد مستخدمون)
        cd backend && $(PY_RUN) scripts/ensure_admin.py
