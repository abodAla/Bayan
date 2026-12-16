"""إعدادات بيان المركزية — تُقرأ من متغيرات البيئة (راجع .env.example)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# المزوّدون المعتمدون لمسار الذكاء الموحّد (ADR-008): مزوّد واحد يخدم
# النموذج اللغوي والتضمين معاً — لا مزوّد مستقل لكل وظيفة.
#   mock   — تطوير وCI: ردود ومتجهات حتمية بلا أي اتصال
#   ollama — محلي داخل الجامعة: qwen2.5 + bge-m3 بلا مفاتيح
#   openai — سحابي (أو OpenRouter عبر OPENAI_BASE_URL): REST مباشر
#   gemini — السحابي الرسمي للنشر: REST مباشر بلا SDK
# ملاحظة: anthropic غير معتمد في المسار الموحّد لأنه لا يقدم API للتضمين.
SUPPORTED_AI_PROVIDERS = frozenset({"mock", "ollama", "openai", "gemini"})

# نموذج التضمين الافتراضي لكل مزوّد حين لا يحدد المشغل قيمة صريحة.
# الأبعاد الافتراضية الموحدة 1024 متوافقة مع كل المزوّدين (outputDimensionality).
PROVIDER_EMBEDDING_DEFAULTS: dict[str, str] = {
    "mock": "bayan-mock",
    "ollama": "bge-m3",
    "openai": "text-embedding-3-small",
    "gemini": "gemini-embedding-001",
}


class Settings(BaseSettings):
    """كل إعدادات المنصة في مكان واحد — مصدر الحقيقة الوحيد."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---------- التطبيق ----------
    app_name: str = "بيان — Bayan API"
    version: str = "2.3.0"
    api_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:3000"

    # ---------- قاعدة بيانات المنصة (محادثات + ذاكرة + فهرس متجهات + تدقيق) ----------
    # PostgreSQL وحيد مع امتداد pgvector (ADR-008): الحالة المرجعية للمستندات
    # ومتجهاتها وكتالوج التهيئة الذكية كلها في القاعدة نفسها.
    database_url: str = "postgresql://bayan:bayan@localhost:5432/bayan"

    # ---------- بنية تحتية مساندة ----------
    redis_url: str = "redis://localhost:6379/0"

    # ---------- مزوّد الذكاء الموحّد (ADR-008) ----------
    # مزوّد واحد يخدم المحادثة والتضمين معاً؛ القيم القابلة للتعديل وقت
    # التشغيل تُدار من بوابة /api/v1/ai/settings وتُحفظ في bayan_ai_settings.
    llm_provider: str = "mock"
    llm_model: str = "qwen2.5:14b"
    # سقف توكنات الإخراج لكل نداء محادثة: مزوّدات مثل OpenRouter ترفض الطلب
    # (402) حين يتضمن النداء سقفاً افتراضياً ضخماً (65536) يتجاوز الرصيد —
    # والسقف الصريح يحمي أيضاً من التكلفة والهدر أياً كان المزوّد.
    llm_max_tokens: int = 2048
    # فارغ = الافتراضي الرسمي للمزوّد (PROVIDER_EMBEDDING_DEFAULTS)
    embedding_model: str = ""
    embedding_dimensions: int = 1024
    ollama_base_url: str = "http://localhost:11434"
    # فارغ = نقطة OpenAI الرسمية (أو أي مزوّد متوافق مثل OpenRouter)
    openai_base_url: str = ""
    # عتبة تشابه RAG لاعتماد المقطع (قابلة للتحرير وقت التشغيل — ADR-008)
    rag_score_threshold: float = 0.35

    # ---------- وكيل SQL — Issue #6 (Waleed) ----------
    # سقف صفوف الاستعلام: مستقل عن حد عرض الواجهة (50 في schemas/chat.py)
    # يُضبط عبر متغير البيئة SQL_MAX_ROWS في .env
    sql_max_rows: int = 1000

    # ---------- كتالوج وكيل SQL — Issue #7 (Abdulkarim) + إغلاق النفق (ADR-009) ----------
    # مصدر الكتالوج خلف العقد المجمد get_catalog() — التبديل إعداد لا كود:
    #   auto (الافتراضي) = لكل مستأجر كتالوجه الدلالي v2 إن فعّل تهيئته،
    #                      وإلا المشاهد الثابتة static_v1 — لا تدخل مسؤول نشر
    #   static_v1   = القائمة الثابتة المجمدة في app/agents/sql_catalog.py حصرًا
    #   semantic_v2 = مشاهد Catalog v2 من فهرس pgvector الذي تولّده التهيئة الذكية
    #                 (make onboarding) — وأي فشل اتصال يرتد آمنًا إلى static_v1
    catalog_source: str = "auto"
    # المستأجر المعتمد الذي يُقرأ منه فهرس الكتالوج الدلالي (مطابق لـ ONBOARDING_TENANT
    # في هدف make onboarding — راجع ADR-006)
    catalog_tenant_id: str = "university-demo"

    # ---------- المصادقة الحقيقية (جلسات قابلة للإبطال — bay_sessions) ----------
    # عمر جلسة الدخول بالدقائق (12 ساعة افتراضاً) — راجع app/services/auth/
    session_ttl_minutes: int = 720
    # ---------- حد معدل الطلبات (توصية الفصل الثامن — ratelimit.py) ----------
    # نافذة منزلقة لكل مستخدم عبر Redis إن توفر وإلا ذاكرة العملية
    chat_rate_limit_per_minute: int = 20
    login_rate_limit_per_minute: int = 10
    # بذر حساب المشرف الافتتاحي وقت البناء (scripts/ensure_admin.py) —
    # يُنشأ فقط إذا كان جدول bay_users فارغاً؛ يُنصح بحذف المتغير بعد أول دخول
    admin_email: str = ""
    admin_initial_password: str = ""
    admin_tenant_id: str = "university-demo"

    # ---------- أدوات التطوير ----------
    # واجهة الاختبار الموحدة (/dev/playground) — تعطَّل في بيئة الإنتاج لاحقاً
    enable_playground: bool = True

    # ---------- بيئة الاختبار: قاعدة بيانات الجامعة (قراءة فقط) ----------
    # القاعدة التجريبية الموحدة تُجهَّز بأمر واحد: make dev-db  (راجع database/university_demo/)
    odoo_db_dsn: str = ""  # تجاوز كامل للرابط إن ضُبط (مفيد لقواعد socket في الاختبارات)
    odoo_db_host: str = "localhost"
    odoo_db_port: int = 5433
    odoo_db_name: str = "university"
    odoo_db_user: str = "bayan_reader"
    odoo_db_password: str = ""

    @property
    def effective_embedding_model(self) -> str:
        """نموذج التضمين الفعلي: القيمة الصريحة أو افتراض المزوّد الموحّد."""
        explicit = self.embedding_model.strip()
        if explicit:
            return explicit
        provider = self.llm_provider.strip().lower()
        default = PROVIDER_EMBEDDING_DEFAULTS.get(provider)
        if default is None:
            raise ValueError(
                f"مزوّد غير معتمد: {provider!r} (المعتمد: {sorted(SUPPORTED_AI_PROVIDERS)})"
            )
        return default

    @property
    def odoo_database_url(self) -> str:
        """رابط اتصال للقراءة فقط بقاعدة الجامعة (التجريبية أو الحقيقية)."""
        if self.odoo_db_dsn:
            return self.odoo_db_dsn
        return (
            f"postgresql://{self.odoo_db_user}:{self.odoo_db_password}"
            f"@{self.odoo_db_host}:{self.odoo_db_port}/{self.odoo_db_name}"
        )

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """نسخة واحدة مشتركة من الإعدادات (تُخزَّن مؤقتاً)."""
    return Settings()
