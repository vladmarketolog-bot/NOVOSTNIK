import html
import logging
import re

import requests
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

if config.TELEGRAM_BOT_TOKEN:
    bot = telebot.TeleBot(config.TELEGRAM_BOT_TOKEN)
else:
    bot = None
    logger.warning("TELEGRAM_BOT_TOKEN не установлен! Бот не сможет отправлять сообщения.")


ALLOWED_TELEGRAM_TAG_RE = re.compile(
    r"</?(?!b\b|strong\b|i\b|em\b|u\b|ins\b|s\b|strike\b|del\b|code\b|pre\b|a\b|tg-spoiler\b|blockquote\b)[a-zA-Z0-9-]+[^>]*>",
    flags=re.IGNORECASE,
)
RAW_LT_RE = re.compile(
    r"<(?!(?:/?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|tg-spoiler|blockquote)\b[^>]*>|a\s+[^>]*>|/a>))",
    flags=re.IGNORECASE,
)
RAW_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")


def normalize_telegram_html(text: str) -> str:
    """Приводит текст от модели к валидному Telegram HTML без неподдерживаемых тегов (<br>, <p>) и сырых </> символов."""
    cleaned = text.strip()
    # Конвертируем <br>, <p>, <li> в переносы строк и буллеты
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</p>\s*<p>", "\n\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</?p[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<li[^>]*>", "• ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</li>", "\n", cleaned, flags=re.IGNORECASE)
    # Убираем остальные неподдерживаемые Telegram HTML-теги
    cleaned = ALLOWED_TELEGRAM_TAG_RE.sub("", cleaned)
    # Если модель все же вставила **жирный**, конвертируем в <b>
    cleaned = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", cleaned, flags=re.DOTALL)
    # Убираем случайные markdown-заголовки ### в начале строк
    cleaned = re.sub(r"(?m)^#{1,4}\s*", "", cleaned)
    # Экранируем случайные & (R&D) и < (CAC < LTV), чтобы Telegram HTML парсер не падал
    cleaned = RAW_AMP_RE.sub("&amp;", cleaned)
    cleaned = RAW_LT_RE.sub("&lt;", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def format_post_html(post_html: str, source_url: str | None = None, max_len: int = 4090) -> str:
    """Форматирует HTML-пост, подставляет ссылку и гарантирует соблюдение лимита Telegram (4096 символов)."""
    formatted = normalize_telegram_html(post_html)
    link_block = ""
    if source_url:
        safe_url = html.escape(source_url, quote=True)
        link_block = f'🔗 <a href="{safe_url}">Читать первоисточник</a>'
        if "{link}" in formatted:
            body, _, _ = formatted.partition("{link}")
            formatted = f"{body.rstrip()}\n\n{link_block}"
        elif "{{link}}" in formatted:
            body, _, _ = formatted.partition("{{link}}")
            formatted = f"{body.rstrip()}\n\n{link_block}"
        else:
            formatted = f"{formatted}\n\n{link_block}"
    else:
        formatted = formatted.replace("{link}", "").replace("{{link}}", "").strip()

    if len(formatted) > max_len:
        # Безопасно подрезаем текст до лимита (без обрыва тегов в середине)
        reserve = len(link_block) + 10 if link_block else 10
        body_part = formatted[: max(200, max_len - reserve)]
        # Убираем незакрытый обрезанный тег в конце
        body_part = re.sub(r"<[^>]*$", "", body_part).rstrip()
        # Закрываем частые теги, если остались незакрытыми
        for tag in ("tg-spoiler", "blockquote", "code", "pre", "b", "i", "a"):
            if body_part.lower().count(f"<{tag}") > body_part.lower().count(f"</{tag}>"):
                body_part += f"</{tag}>"
        formatted = f"{body_part}...\n\n{link_block}" if link_block else f"{body_part}..."
    return formatted


def post_to_channel(
    post_html: str,
    source_url: str | None = None,
    disable_preview: bool = False,
    reply_to_message_id: int | None = None,
) -> int | None:
    """Публикует пост в Telegram-канал в режиме HTML с безопасным fallback."""
    if not bot:
        logger.error("Невозможно отправить сообщение: bot не инициализирован.")
        return None

    formatted = format_post_html(post_html, source_url)
    try:
        logger.info(f"Публикация поста в канал {config.TELEGRAM_CHANNEL_ID}...")
        message = bot.send_message(
            chat_id=config.TELEGRAM_CHANNEL_ID,
            text=formatted,
            parse_mode="HTML",
            disable_web_page_preview=disable_preview,
            reply_to_message_id=reply_to_message_id,
        )
        logger.info(f"Пост успешно опубликован! Message ID: {message.message_id}")
        return message.message_id
    except Exception as e:
        logger.error(f"Ошибка HTML-публикации в Telegram: {e}")
        try:
            plain = re.sub(r"<[^>]+>", "", formatted)
            message = bot.send_message(
                chat_id=config.TELEGRAM_CHANNEL_ID,
                text=plain,
                disable_web_page_preview=disable_preview,
                reply_to_message_id=reply_to_message_id,
            )
            return message.message_id
        except Exception as ex:
            logger.error(f"Критическая ошибка при отправке чистого текста: {ex}")
            return None


def send_poll_to_channel(
    question: str,
    options: list[str],
    setup_post_html: str | None = None,
    answer_post_html: str | None = None,
) -> int | None:
    """Публикует в правильном порядке: 1) контекст задачи -> 2) чистый опрос -> 3) разбор под спойлером."""
    if not bot:
        logger.error("Невозможно отправить опрос: bot не инициализирован.")
        return None

    safe_question = question.strip()[:295]
    safe_options = [opt.strip()[:95] for opt in options[:10] if opt.strip()]
    if len(safe_options) < 2:
        logger.error("Недостаточно вариантов ответа для опроса.")
        return None

    try:
        setup_msg_id = None
        if setup_post_html:
            setup_msg_id = post_to_channel(
                setup_post_html,
                source_url=None,
                disable_preview=True,
            )

        poll_msg = bot.send_poll(
            chat_id=config.TELEGRAM_CHANNEL_ID,
            question=safe_question,
            options=safe_options,
            is_anonymous=True,
            reply_to_message_id=setup_msg_id,
        )
        logger.info(f"Опрос опубликован! Poll Message ID: {poll_msg.message_id}")

        if answer_post_html:
            post_to_channel(
                answer_post_html,
                source_url=None,
                disable_preview=True,
                reply_to_message_id=poll_msg.message_id,
            )
        return setup_msg_id or poll_msg.message_id
    except Exception as e:
        logger.error(f"Ошибка публикации опроса в Telegram: {e}")
        return None


def _build_brief_keyboard(brief_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup()
    kb.row(
        InlineKeyboardButton("✅ Выложить авто-разбор", callback_data=f"pub_auto:{brief_id}"),
        InlineKeyboardButton("❌ Пропустить", callback_data=f"skip:{brief_id}"),
    )
    return kb


def _build_preview_keyboard(brief_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup()
    kb.row(
        InlineKeyboardButton("🚀 Опубликовать в канал", callback_data=f"pub_draft:{brief_id}"),
        InlineKeyboardButton("🗑 Отменить", callback_data=f"skip:{brief_id}"),
    )
    return kb


def send_brief_to_admin(brief: dict) -> int | None:
    """Отправляет карточку-бриф автору в личку для голосового комментария или подтверждения."""
    if not bot or not config.ADMIN_CHAT_ID:
        return None

    brief_id = brief["id"]
    facts_text = "\n".join(f"• {html.escape(f)}" for f in brief.get("key_facts", []))
    safe_url = html.escape(brief.get("url", ""), quote=True)

    text = (
        f"🧠 <b>Бриф #{brief_id}</b> | Оценка: <b>{brief.get('relevance_score', 0)}/100</b> | {html.escape(brief.get('source', ''))}\n\n"
        f"<b>{html.escape(brief.get('hook_title', brief.get('title', '')))}</b>\n\n"
        f"<b>Суть и цифры:</b>\n{facts_text}\n\n"
        f"<b>Где подвох / о чём спорить:</b>\n{html.escape(brief.get('catch_or_debate', ''))}\n\n"
        f"🎬 <b>Хук для Reels:</b>\n<i>{html.escape(brief.get('reels_hook', ''))}</i>\n\n"
        f"🔗 <a href=\"{safe_url}\">Первоисточник</a>\n\n"
        f"🎙 <i>Ответь (Reply) на это сообщение голосовым или текстом — я вошью твою живую мысль в пост. Или жми кнопку:</i>"
    )
    try:
        msg = bot.send_message(
            chat_id=config.ADMIN_CHAT_ID,
            text=text[:4000],
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=_build_brief_keyboard(brief_id),
        )
        return msg.message_id
    except Exception as e:
        logger.error(f"Не удалось отправить бриф в админ-чат: {e}")
        return None


def send_draft_preview_to_admin(brief_id: str, post_html: str, source_url: str | None = None, reels_hook: str = "") -> int | None:
    """Отправляет собранный из голоса/текста черновик автору на финальный клик."""
    if not bot or not config.ADMIN_CHAT_ID:
        return None

    preview = format_post_html(post_html, source_url)
    footer = f"\n\n🎬 <b>Идея хука для Reels:</b> <i>{html.escape(reels_hook)}</i>" if reels_hook else ""
    text = f"📝 <b>Черновик #{brief_id} (из твоего комментария):</b>\n————————————\n\n{preview}{footer}"
    try:
        msg = bot.send_message(
            chat_id=config.ADMIN_CHAT_ID,
            text=text[:4000],
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=_build_preview_keyboard(brief_id),
        )
        return msg.message_id
    except Exception as e:
        logger.error(f"Не удалось отправить HTML-превью черновика в админ-чат: {e}")
        try:
            plain = re.sub(r"<[^>]+>", "", text)[:4000]
            msg = bot.send_message(
                chat_id=config.ADMIN_CHAT_ID,
                text=plain,
                disable_web_page_preview=True,
                reply_markup=_build_preview_keyboard(brief_id),
            )
            return msg.message_id
        except Exception as ex:
            logger.error(f"Критическая ошибка отправки превью: {ex}")
            return None


def notify_admin(text: str):
    """Отправляет короткое сервисное уведомление в админ-чат."""
    if not bot or not config.ADMIN_CHAT_ID:
        return
    try:
        bot.send_message(
            chat_id=config.ADMIN_CHAT_ID,
            text=text[:4000],
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить уведомление админу: {e}")


def download_telegram_file(file_id: str) -> tuple[bytes, str]:
    """Скачивает файл (голосовое/аудио) из Telegram и возвращает (bytes, mime_type)."""
    file_info = bot.get_file(file_id)
    file_url = f"https://api.telegram.org/file/bot{config.TELEGRAM_BOT_TOKEN}/{file_info.file_path}"
    resp = requests.get(file_url, timeout=30)
    resp.raise_for_status()
    path_lower = (file_info.file_path or "").lower()
    if path_lower.endswith(".mp3"):
        mime = "audio/mp3"
    elif path_lower.endswith(".wav"):
        mime = "audio/wav"
    elif path_lower.endswith(".m4a"):
        mime = "audio/m4a"
    else:
        mime = "audio/ogg"
    return resp.content, mime
