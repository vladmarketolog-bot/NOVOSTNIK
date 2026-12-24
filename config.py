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
# Опционально: ID личного чата с автором (для режима AI-продюсера и Voice-to-Post)
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

# Настройки Gemini (SDK google-genai + Interactions API)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")
GEMINI_LITE_MODEL = os.getenv("GEMINI_LITE_MODEL", "gemini-3.5-flash-lite")

# Порог качества материала (0-100): ниже порога статьи отсекаются и не публикуются
MIN_RELEVANCE_SCORE = int(os.getenv("MIN_RELEVANCE_SCORE", "75"))

# Настройки базы данных
DATABASE_PATH = os.getenv("DATABASE_PATH", str(BASE_DIR / "bot_database.db"))

# Целевые поисковые запросы в Google News (строго retention, LTV, unit-экономика, без ипотеки и HR)
SEARCH_KEYWORDS = [
    '"customer retention" ("case study" OR "benchmark" OR "%") -mortgage -employee -teacher -staff',
    '"lifetime value" (marketing OR subscription OR ecommerce OR SaaS OR CRM) -mortgage -loan -motorhome -rv',
    '"churn rate" OR "repeat purchase" (retention OR loyalty OR cohort) marketing -employee',
    '(CRM OR onboarding OR loyalty) ("repeat customers" OR "customer retention") AI automation',
]

# Проверенные профильные RSS-источники (Product Growth, Retention, Subscription LTV, CRM, CRO)
RSS_FEEDS = [
    "https://www.lennysnewsletter.com/feed",
    "https://chartmogul.com/blog/feed.xml",
    "https://www.revenuecat.com/blog/rss.xml",
    "https://clevertap.com/blog/feed/",
    "https://www.elenaverna.com/feed",
    "https://rss.beehiiv.com/feeds/ypPdTTDhTZ.xml",
    "https://www.howtheygrow.co/feed",
    "https://churnkey.co/blog/rss.xml",
    "https://posthog.com/rss.xml",
    "https://www.caseyaccidental.com/feed",
]


def validate_config():
    """Проверяет наличие обязательных параметров конфигурации."""
    missing = []
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not TELEGRAM_CHANNEL_ID:
        missing.append("TELEGRAM_CHANNEL_ID")
    if not GEMINI_API_KEY:
        missing.append("GEMINI_API_KEY")

    if missing:
        raise ValueError(
            f"Критическая ошибка конфигурации! Отсутствуют обязательные переменные: {', '.join(missing)}. "
            "Пожалуйста, заполните .env или GitHub Secrets."
        )


if __name__ == "__main__":
    try:
        validate_config()
        print("Конфигурация успешно загружена и валидна!")
    except ValueError as e:
        print(e)
