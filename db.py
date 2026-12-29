import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DB_FILE_PATH = BASE_DIR / "processed_articles.json"
EDITORIAL_STATE_PATH = BASE_DIR / "editorial_state.json"

DEFAULT_EDITORIAL_STATE = {
    "update_offset": None,
    "briefs": {},
    "published_posts": [],
    "last_rubric_runs": {},
}


def load_db() -> dict:
    """Загружает базу обработанных URL из processed_articles.json."""
    if not DB_FILE_PATH.exists():
        return {}
    try:
        with open(DB_FILE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"Не удалось прочитать processed_articles.json, создаем новую: {e}")
        return {}


def save_db(data: dict):
    """Сохраняет базу обработанных URL."""
    try:
        with open(DB_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Не удалось сохранить processed_articles.json: {e}")


def is_url_processed(url: str) -> bool:
    """Проверяет, обрабатывалась ли ссылка ранее."""
    return url in load_db()


def mark_url_processed(
    url: str,
    title: str,
    source: str,
    published_at: str,
    status: str,
    telegram_message_id: int = None,
):
    """Сохраняет ссылку в processed_articles.json со статусом обработки."""
    db_data = load_db()
    db_data[url] = {
        "title": title,
        "source": source,
        "published_at": published_at,
        "processed_at": datetime.now().isoformat(),
        "status": status,
        "telegram_message_id": telegram_message_id,
    }
    save_db(db_data)


def delete_old_records(days: int = 60):
    """Удаляет старые записи из processed_articles.json."""
    db_data = load_db()
    now = datetime.now()
    urls_to_delete = []

    for url, info in db_data.items():
        processed_at_str = info.get("processed_at")
        if processed_at_str:
            try:
                processed_at = datetime.fromisoformat(processed_at_str)
                if (now - processed_at).days > days:
                    urls_to_delete.append(url)
            except Exception:
                continue

    if urls_to_delete:
        logger.info(f"Удаление {len(urls_to_delete)} старых записей из базы данных...")
        for url in urls_to_delete:
            del db_data[url]
        save_db(db_data)


def load_editorial_state() -> dict:
    """Загружает состояние очереди брифов, черновиков и опубликованных рубрик."""
    if not EDITORIAL_STATE_PATH.exists():
        return json.loads(json.dumps(DEFAULT_EDITORIAL_STATE))
    try:
        with open(EDITORIAL_STATE_PATH, "r", encoding="utf-8") as f:
            state = json.load(f)
        for k, v in DEFAULT_EDITORIAL_STATE.items():
            state.setdefault(k, json.loads(json.dumps(v)))
        return state
    except Exception as e:
        logger.warning(f"Не удалось прочитать editorial_state.json, используем пустое состояние: {e}")
        return json.loads(json.dumps(DEFAULT_EDITORIAL_STATE))


def save_editorial_state(state: dict):
    """Сохраняет editorial_state.json с ограничением истории для компактности в Git."""
    try:
        # Держим до 40 последних брифов и 60 опубликованных записей
        briefs = state.get("briefs", {})
        if len(briefs) > 40:
            sorted_ids = sorted(
                briefs.keys(),
                key=lambda bid: briefs[bid].get("created_at", ""),
                reverse=True,
            )[:40]
            state["briefs"] = {bid: briefs[bid] for bid in sorted_ids}

        posts = state.get("published_posts", [])
        if len(posts) > 60:
            state["published_posts"] = posts[-60:]

        with open(EDITORIAL_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Не удалось сохранить editorial_state.json: {e}")


def create_brief(brief_data: dict) -> str:
    """Создает новый бриф в очереди и возвращает короткий ID (например, b042)."""
    state = load_editorial_state()
    briefs = state["briefs"]
    next_num = 1 + max(
        [int(bid[1:]) for bid in briefs.keys() if bid.startswith("b") and bid[1:].isdigit()] or [0]
    )
    brief_id = f"b{next_num:03d}"
    brief_data["id"] = brief_id
    brief_data["created_at"] = datetime.now().isoformat()
    briefs[brief_id] = brief_data
    save_editorial_state(state)
    return brief_id


def update_brief(brief_id: str, **fields):
    """Обновляет поля существующего брифа."""
    state = load_editorial_state()
    if brief_id in state["briefs"]:
        state["briefs"][brief_id].update(fields)
        save_editorial_state(state)


def get_brief(brief_id: str) -> dict | None:
    """Возвращает бриф по ID."""
    return load_editorial_state()["briefs"].get(brief_id)


def find_brief_by_admin_msg(message_id: int) -> dict | None:
    """Находит бриф по ID сообщения карточки/превью в админ-чате."""
    briefs = load_editorial_state()["briefs"]
    for b in briefs.values():
        if b.get("admin_message_id") == message_id or b.get("preview_message_id") == message_id:
            return b
    return None


def record_published_post(
    rubric: str,
    title: str,
    summary: str,
    telegram_message_id: int,
    url: str = "",
    editorial_score: int | None = None,
    models_used: list[str] | None = None,
    research_sources: list[str] | None = None,
    post_html: str = "",
    blind_test_data: dict | None = None,
):
    """Фиксирует опубликованный пост любой рубрики для еженедельного дайджеста, анти-дублей и авто-генерации Reels."""
    state = load_editorial_state()
    entry = {
        "rubric": rubric,
        "title": title,
        "summary": summary,
        "url": url,
        "telegram_message_id": telegram_message_id,
        "published_at": datetime.now().isoformat(),
    }
    if editorial_score is not None:
        entry["editorial_score"] = editorial_score
    if models_used:
        entry["models_used"] = models_used
    if research_sources:
        entry["research_sources"] = research_sources[:5]
    if post_html:
        entry["post_html"] = post_html[:4000]
    if blind_test_data:
        entry["blind_test_data"] = blind_test_data
    state["published_posts"].append(entry)
    state["last_rubric_runs"][rubric] = datetime.now().isoformat()
    save_editorial_state(state)


def get_recent_published_posts(days: int = 7) -> list[dict]:
    """Возвращает посты, опубликованные за последние N дней."""
    state = load_editorial_state()
    cutoff = datetime.now() - timedelta(days=days)
    recent = []
    for post in state.get("published_posts", []):
        dt_str = post.get("published_at")
        if not dt_str:
            continue
        try:
            if datetime.fromisoformat(dt_str) >= cutoff:
                recent.append(post)
        except Exception:
            continue
    return recent


def get_recent_topics(limit: int = 12) -> list[str]:
    """Возвращает заголовки и суть последних постов, чтобы рубрики не повторялись."""
    posts = load_editorial_state().get("published_posts", [])
    items = []
    for p in posts[-limit:]:
        title = p.get("title", "").strip()
        summary = p.get("summary", "").strip()
        if title:
            items.append(f"{title} — {summary}" if summary else title)
    return items


if not DB_FILE_PATH.exists():
    save_db({})
if not EDITORIAL_STATE_PATH.exists():
    save_editorial_state(json.loads(json.dumps(DEFAULT_EDITORIAL_STATE)))
