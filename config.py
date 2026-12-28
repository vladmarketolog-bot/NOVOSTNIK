import os
from pathlib import Path
from dotenv import load_dotenv

# Находим путь к .env файлу в корне проекта
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

# Загружаем переменные окружения
if ENV_PATH.exists():
    load_dotenv(dotenv_path=ENV_PATH)
else:
    load_dotenv()  # fallback на системные переменные окружения

# Telegram конфигурация
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")
# Опционально: ID личного чата с автором (уведомления и Voice-to-Post)
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

# --- Polza.ai: главный шлюз профессиональной редакции (400+ моделей, оплата в рублях) ---
POLZA_AI_API_KEY = os.getenv("POLZA_AI_API_KEY") or os.getenv("POLZA_API_KEY")
POLZA_BASE_URL = os.getenv("POLZA_BASE_URL", "https://polza.ai/api/v1").rstrip("/")

# Ролевая маршрутизация моделей (точные ID проверены по живому каталогу polza.ai/api/v1/models):
# 1) Scout / Triage / Извлечение фактов — gpt-6-luna (100% соблюдает JSON-схему и в 2x дешевле DeepSeek!)
POLZA_SCOUT_MODEL = os.getenv("POLZA_SCOUT_MODEL", "openai/gpt-6-luna")
POLZA_SCOUT_FALLBACKS = [
    os.getenv("POLZA_SCOUT_FALLBACK", "deepseek/deepseek-v4.1-flash-1214"),
    "google/gemini-3.8-flash",
]

# 2) Живой веб-ресёрч и фактчекинг (Perplexity Sonar)
POLZA_RESEARCH_MODEL = os.getenv("POLZA_RESEARCH_MODEL", "perplexity/sonar")
POLZA_DEEP_RESEARCH_MODEL = os.getenv("POLZA_DEEP_RESEARCH_MODEL", "perplexity/sonar-pro-search")
ENABLE_WEB_RESEARCH = os.getenv("ENABLE_WEB_RESEARCH", "true").strip().lower() in ("1", "true", "yes")

# 3) Писатель (лучший живой русский язык без «плохого ИИ»)
POLZA_WRITER_MODEL = os.getenv("POLZA_WRITER_MODEL", "anthropic/claude-sonnet-5.6")
POLZA_WRITER_FALLBACKS = [
    os.getenv("POLZA_WRITER_FALLBACK", "openai/gpt-6.2-sol-pro"),
    "google/gemini-4-hydrogen",
]

# 4) Red-Team Критик и LLM-судья (ДРУГОЕ семейство моделей, чтобы ловить слепые зоны Писателя!)
POLZA_CRITIC_MODEL = os.getenv("POLZA_CRITIC_MODEL", "openai/gpt-6.2-sol-pro")
POLZA_CRITIC_FALLBACKS = [
    os.getenv("POLZA_CRITIC_FALLBACK", "anthropic/claude-opus-5.6"),
    "google/gemini-4-neon",
    "deepseek/deepseek-v4.1-flash-1214",
]

# 5) Транскрибация голосовых (Voice-to-Post)
POLZA_STT_MODEL = os.getenv("POLZA_STT_MODEL", "openai/whisper-large-v3")
POLZA_STT_FALLBACK = os.getenv("POLZA_STT_FALLBACK", "ai-sage/gigaam-v3")

# --- Пороги редакции и контроля качества ---
# Порог отбора исходных материалов (0-100): ниже порога статьи отсекаются
MIN_RELEVANCE_SCORE = int(os.getenv("MIN_RELEVANCE_SCORE", "75"))
# Порог прохождения гейта «Главреда» (Критик + автопроверки)
EDITORIAL_QUALITY_THRESHOLD = int(os.getenv("EDITORIAL_QUALITY_THRESHOLD", "80"))
# Сколько раз возвращать черновик Писателю на хирургическую доработку
MAX_REWRITE_ROUNDS = int(os.getenv("MAX_REWRITE_ROUNDS", "1"))
# Файл «Конституции вкуса» (редактируемые правила + примеры Было → Стало)
VOICE_BIBLE_PATH = BASE_DIR / "voice_bible.md"

# --- Резервный прямой Gemini API (работает, если POLZA_AI_API_KEY ещё не добавлен) ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")
GEMINI_LITE_MODEL = os.getenv("GEMINI_LITE_MODEL", "gemini-3.5-flash-lite")

# Настройки базы данных
DATABASE_PATH = os.getenv("DATABASE_PATH", str(BASE_DIR / "bot_database.db"))

# Целевые поисковые запросы в Google News — глубоко в LTV, Retention, Churn, Cohorts, Subscription & CRM
SEARCH_KEYWORDS = [
    '"customer retention" ("case study" OR "benchmark" OR "cohort" OR "%") -mortgage -employee -teacher -staff',
    '"lifetime value" OR "LTV" ("CAC" OR "payback" OR "retention" OR "subscription" OR "ecommerce") -mortgage -loan -rv',
    '"churn rate" OR "net revenue retention" OR "NRR" ("case study" OR "benchmark" OR "data") -employee',
    '"repeat purchase" OR "cancel flow" OR "involuntary churn" OR "winback" (marketing OR DTC OR SaaS)',
    '"paywall" OR "subscription pricing" ("LTV" OR "retention" OR "trial conversion") app OR SaaS',
    '(CRM OR lifecycle OR onboarding) ("retention" OR "repeat customers" OR "LTV") ("AI" OR "automation")',
]

# Запросы для глубокого живого веб-поиска через Perplexity Sonar (ТОЛЬКО истории конкретных брендов — не сводные PDF-отчёты!)
DEEP_RESEARCH_QUERIES = [
    "Find 4 recent (last 30 days) stories about ONE specific well-known or growing consumer, DTC, ecommerce, or app brand (like Ritual, Duolingo, Sephora, Starbucks, Netflix, etc.) launching a product line, loyalty program, campaign, or retention strategy to grow LTV or keep customers longer. Skip 'State of' reports and generic benchmark lists. Include direct article URLs.",
    "Find 4 recent (last 30 days) concrete marketing case studies from Marketing Brew, Modern Retail, Retail Dive, Harvard Business Review, Bain, or brand blogs explaining how a single company reduced churn or increased repeat purchases with a clear human story. Include direct article URLs.",
]

# Проверенные живые профильные RSS-источники (HTTP 200 проверен 2026-12-28):
# 1) Истории конкретных брендов (как кейс Ritual!) + 2) Глубокие SaaS/подписочные/DTC блоги
RSS_FEEDS = [
    "https://www.modernretail.co/feed",              # DTC и ритейл бренды: живые истории, повторные покупки, LTV
    "https://www.marketingdive.com/feeds/news/",     # Маркетинг-стратегии и кампании крупных брендов
    "https://www.glossy.co/feed/",                   # Fashion/Beauty бренды, скидки, лояльность, удержание
    "https://www.retaildive.com/feeds/news/",        # Ритейл, программы лояльности, отток покупателей
    "https://www.revenuecat.com/blog/rss.xml",       # Подписки, кейсы мобильных приложений, LTV
    "https://churnkey.co/blog/rss.xml",              # Отток, cancel flow, удержание подписок
    "https://chartmogul.com/blog/feed.xml",          # SaaS retention, NRR, кейсы роста базы
    "https://adapty.io/blog/feed/",                  # Монетизация подписок и кейсы приложений
    "https://commonthreadco.com/blogs/coachs-corner.atom",  # Ecommerce DTC LTV/CAC, повторные заказы
    "https://www.lennysnewsletter.com/feed",         # Продуктовый рост и удержание
    "https://www.growthunhinged.com/feed",           # Kyle Poyar: кейсы прайсинга и роста компаний
    "https://www.elenaverna.com/feed",               # PLG, retention loops, монетизация
    "https://clevertap.com/blog/feed/",              # CRM и мобильное удержание
    "https://useinsider.com/blog/feed/",             # Customer engagement, lifecycle, CRM
    "https://www.onesignal.com/blog/rss/",           # Email/push lifecycle и возврат клиентов
    "https://www.gorgias.com/blog/rss.xml",          # Ecommerce CX и повторные продажи
    "https://newsletter.mkt1.co/feed",               # B2B SaaS GTM и экономика роста
    "https://www.saastr.com/feed/",                  # SaaS NRR, churn, выручка с базы
    "https://www.caseyaccidental.com/feed",          # Продуктовое удержание и growth loops
]


def validate_config():
    """Проверяет наличие обязательных параметров конфигурации (нужен Polza.ai ИЛИ Gemini ключ)."""
    missing = []
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not TELEGRAM_CHANNEL_ID:
        missing.append("TELEGRAM_CHANNEL_ID")
    if not POLZA_AI_API_KEY and not GEMINI_API_KEY:
        missing.append("POLZA_AI_API_KEY (или GEMINI_API_KEY)")

    if missing:
        raise ValueError(
            f"Критическая ошибка конфигурации! Отсутствуют обязательные переменные: {', '.join(missing)}. "
            "Пожалуйста, заполните .env или GitHub Secrets."
        )


if __name__ == "__main__":
    try:
        validate_config()
        provider = "Polza.ai Pro Stack" if POLZA_AI_API_KEY else "Gemini Fallback"
        print(f"Конфигурация валидна! Активный режим: {provider}")
    except ValueError as e:
        print(e)
