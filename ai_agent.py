import base64
import logging
from typing import List, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BANNED_CLICHES = (
    "СТРОГИЙ ЗАПРЕТ НА ШТАМПЫ И МУСОР: Никогда не используй фразы «Я часто сталкиваюсь с тем», "
    "«На мой взгляд», «Главная ошибка маркетологов», «В современном мире», «Давайте разберёмся», "
    "«Играйте вдолгую», «Развивайте когортный анализ», «Ключевой вызов», «Подводя итоги», "
    "«Уникальный», «Революционный», «Но самое важное тут другое», «Лабораторный эксперимент», "
    "«Разбор и ответ (жми после голосования)». "
    "ЗАПРЕЩЕНЫ мусорные префиксы и ярлыки: «Слепой тест:», «Тест:», «Битва механик:», "
    "«Кейс:», «Фича недели:», «Вариант А:», «Вариант Б:»."
)

HTML_RULES = (
    "ФОРМАТ И ЖИВОЙ СТИЛЬ (TELEGRAM HTML): "
    "1) Теги: используй ТОЛЬКО <b>...</b>, <i>...</i>, <code>...</code>, <tg-spoiler>...</tg-spoiler>. "
    "НИКОГДА не используй <br>, <p>, <div>, <ul>, <li>, <h1>-<h3>, **жирный**, # или [текст](ссылка) — только обычные переносы строк (\\n). "
    "2) ЯЗЫК КАК У ЖИВОГО ПРЕДПРИНИМАТЕЛЯ, А НЕ УЧЕБНИКА ИИ: пиши просто, хлёстко, по делу. "
    "ЗАПРЕЩЕНО ставить скобки внутри скобок (например, «(Churn (отток))»). "
    "ЗАПРЕЩЕНО расшифровывать в скобках слова, которые и так знает любой бизнес/маркетолог: "
    "CRM, SaaS, промпт, онбординг, оффер, скрипт, воронка, ИИ, конверсия, трафик, чек. "
    "Редкие аббревиатуры (LTV, CAC, MRR, Churn, AOV) либо сразу пиши по-русски («отток», «повторные оплаты», «стоимость привлечения»), "
    "либо один раз естественно поясни через тире (например: «LTV — сколько денег клиент приносит за всё время»), без нагромождения скобок. "
    "3) Короткие абзацы по 2-4 строки. Минимум эмодзи (0-2 на пост, без эмодзи в конце каждого предложения)."
)

_client: Optional[genai.Client] = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        if not config.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY не установлен.")
        _client = genai.Client(
            api_key=config.GEMINI_API_KEY,
            http_options=types.HttpOptions(
                timeout=45_000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
    return _client


def _run_structured_interaction(
    *,
    system_instruction: str,
    user_input,
    schema_cls: type[BaseModel],
    thinking_level: str = "medium",
) -> BaseModel:
    """Выполняет Interactions API вызов с быстрым retry и fallback на резервные модели."""
    import time

    client = _get_client()
    models_to_try = [config.GEMINI_MODEL]
    for fb in (config.GEMINI_FALLBACK_MODEL, getattr(config, "GEMINI_LITE_MODEL", "gemini-3.5-flash-lite")):
        if fb and fb not in models_to_try:
            models_to_try.append(fb)

    last_err = None
    for round_idx in range(3):
        for model_name in models_to_try:
            try:
                interaction = client.interactions.create(
                    model=model_name,
                    system_instruction=system_instruction,
                    input=user_input,
                    generation_config={"thinking_level": thinking_level},
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema_cls.model_json_schema(),
                    },
                )
                return schema_cls.model_validate_json(interaction.output_text)
            except Exception as e:
                last_err = e
                logger.warning(f"Модель {model_name} (раунд {round_idx + 1}) не ответила: {e}")
        if round_idx < 2:
            time.sleep(2 * (round_idx + 1))
    logger.error(f"Все модели Gemini API недоступны: {last_err}")
    raise last_err


# --- Pydantic схемы ответов ---


class ArticleBriefResult(BaseModel):
    is_relevant: bool = Field(description="Подходит ли статья для канала про повторные продажи, Retention, LTV, CRM и AI-маркетинг.")
    relevance_score: int = Field(description="Оценка качества и практической пользы от 0 до 100.")
    rejection_reason: str = Field(default="", description="Короткая причина отклонения, если статья не подходит.")
    hook_title: str = Field(default="", description="Цепляющий заголовок без клише, через деньги, парадокс или конфликт.")
    key_facts: List[str] = Field(default_factory=list, description="3-4 конкретных факта или цифры из статьи.")
    catch_or_debate: str = Field(default="", description="Где подвох в этой истории, кому это НЕ подойдет и о чем поспорить.")
    reels_hook: str = Field(default="", description="1-2 предложения в стиле живого фаундера для первых 3 секунд Reels по этой теме.")
    auto_post_html: str = Field(default="", description="Готовый пост в Telegram HTML без фальшивого 'я', с плейсхолдером {link} в конце.")


class VoicePostResult(BaseModel):
    title: str = Field(description="Короткий сильный заголовок поста.")
    summary: str = Field(description="1-2 предложения сути для дайджеста недели.")
    post_html: str = Field(description="Финальный пост в Telegram HTML, сохраняющий живую позицию и обороты автора.")
    reels_hook: str = Field(description="Готовый 3-секундный хук для Reels по мотивам этой мысли.")


class WeeklyFeatureResult(BaseModel):
    title: str = Field(description="Заголовок фичи недели (без воды).")
    summary: str = Field(description="1 строка сути для дайджеста.")
    post_html: str = Field(description="Пост в Telegram HTML: механика, шаблон/формула/триггер, какую метрику смотреть и где не слить маржу.")
    reels_hook: str = Field(description="Идея захода в Reels, чтобы вести трафик на этот пост.")


class BlindTestResult(BaseModel):
    title: str = Field(description="Короткий человеческий заголовок задачи для дайджеста, без слов 'Слепой тест'.")
    summary: str = Field(description="1 живая строка сути для дайджеста.")
    setup_post_html: str = Field(description="Первый пост ПЕРЕД опросом (контекст в 3-5 строк: бизнес, проблема с цифрой, какие подходы тестировали и короткий призыв проголосовать ниже).")
    poll_question: str = Field(description="Самодостаточный 1-2-строчный вопрос для опроса (до 160 символов), БЕЗ перечисления вариантов ответа внутри вопроса и БЕЗ слова 'Слепой тест'.")
    poll_options: List[str] = Field(description="2 или 3 параллельных по грамматике и похожих по длине варианта ответа (до 60 символов каждый), БЕЗ префиксов 'Вариант А/Б'.")
    answer_post_html: str = Field(description="Ответ-разбор ПОСЛЕ опроса: короткая строка заголовка + <tg-spoiler>победивший вариант, цифра эффекта и живое объяснение почему</tg-spoiler>.")


class DigestResult(BaseModel):
    post_html: str = Field(description="Готовый 'LTV-дайджест недели' в Telegram HTML.")


# --- Публичные функции ---


def analyze_and_format_article(title: str, text: str, source_name: str) -> dict:
    """Анализирует статью и формирует как бриф для автора, так и чистый автопост без фальшивого 'я'."""
    if not config.GEMINI_API_KEY:
        return {"is_relevant": False, "relevance_score": 0, "post_text": None, "rejection_reason": "API key missing"}

    truncated_text = text[:15000]
    system_instruction = (
        "Ты — жесткий главный редактор бизнес-медиа о повторных продажах, удержании клиентов (Retention), "
        "LTV (пожизненной ценности клиента), unit-экономике, CRM и ИИ-автоматизации маркетинга. "
        "Твоя задача — безжалостно отсеивать пиар-воду и вытаскивать только реальные кейсы с цифрами, "
        "механиками и деньгами.\n"
        f"{BANNED_CLICHES}\n{HTML_RULES}"
    )

    prompt = f"""Проанализируй статью:
Заголовок: {title}
Источник: {source_name}
Текст:
{truncated_text}

Критерии жёсткого отбора (ставь is_relevant=false и низкий score, если это не про практику):
1. Пропускаем ТОЛЬКО материалы с реальными цифрами, механиками удержания, онбординга, монетизации, подписок, CRM-воронок, снижения оттока или прикладной AI-автоматизации маркетинга.
2. ОТКЛОНЯЙ: общие новости шоу-бизнеса/спонсорства брендов, биржевые сводки без механики роста, прописные истины без фактуры, чистый SEO-спам или HR-удержание сотрудников.
3. Оценка 80+ — только за редкую, прикладную фактуру, которую владелец бизнеса или маркетолог захочет сохранить.

Если статья сильная, сформируй:
- hook_title: заголовок через деньги, парадокс или ошибку (без клише и слова «Заголовок»).
- key_facts: 3-4 сжатых факта с цифрами.
- catch_or_debate: где в этом кейсе подвох, перекос выборки или почему в СНГ/малом бизнесе это может не взлететь.
- reels_hook: 1-2 разговорных предложения для первых 3 секунд Reels (формат «практик с улицы»).
- auto_post_html: готовый пост в Telegram HTML (до 1400 символов). Структура:
  1) <b>Цепляющий заголовок</b>
  2) Короткое интро (2 строки: кто, что сделал, зачем)
  3) Список фактов (простые буллеты <code>•</code> или <code>-</code> без визуального шума)
  4) Раздел <b>Кому брать, а где подвох</b> — без фейкового местоимения «я», четкий прагматичный фильтр: кому реально применимо, где скрытый риск и один конкретный шаг проверки.
  5) Плейсхолдер {{link}} в самом конце. Никаких URL внутри текста."""

    try:
        res: ArticleBriefResult = _run_structured_interaction(
            system_instruction=system_instruction,
            user_input=prompt,
            schema_cls=ArticleBriefResult,
            thinking_level="low",
        )
        return {
            "is_relevant": res.is_relevant,
            "relevance_score": res.relevance_score,
            "rejection_reason": res.rejection_reason,
            "hook_title": res.hook_title,
            "key_facts": res.key_facts,
            "catch_or_debate": res.catch_or_debate,
            "reels_hook": res.reels_hook,
            "post_text": res.auto_post_html,
        }
    except Exception as e:
        logger.error(f"Ошибка при анализе статьи в Gemini API: {e}")
        return {
            "is_relevant": False,
            "relevance_score": 0,
            "post_text": None,
            "hook_title": "",
            "key_facts": [],
            "catch_or_debate": "",
            "reels_hook": "",
            "rejection_reason": f"Error: {e}",
        }


def compose_post_from_voice_or_note(
    *,
    audio_bytes: bytes | None = None,
    mime_type: str = "audio/ogg",
    text_note: str | None = None,
    brief: dict | None = None,
) -> dict:
    """Превращает голосовую заметку или текст автора в живой пост (по статье или как сольный Build-in-Public пост)."""
    system_instruction = (
        "Ты — личный редактор и ghostwriter основателя/маркетолога (стиль: живой документальный практик, "
        "как Casey Neistat в текстах — прямо, с фактами, легкой самоиронией, без корпоративной шелухи). "
        "Твоя главная задача — СОХРАНИТЬ голос, позицию, живые примеры и остроту автора, не превращая их в ИИ-шаблон.\n"
        f"{BANNED_CLICHES}\n{HTML_RULES}"
    )

    if brief:
        facts = "\n".join(f"- {f}" for f in brief.get("key_facts", []))
        context_text = f"""У тебя есть статья-первоисточник и живая реакция автора (в голосе или тексте).
Заголовок кейса: {brief.get('hook_title') or brief.get('title')}
Источник: {brief.get('source')}
Факты из материала:
{facts}

Задача:
1. Сначала коротко и ярко дай суть и цифры из кейса (4-6 строк, чтобы читатель был в контексте).
2. Затем добавь раздел <b>Мой комментарий</b> — раскрой ИМЕННО ТО, что сказал автор в заметке, его живым языком (убери только слова-паразиты вроде «эээ/короче», но не переписывай в канцелярит!).
3. В конце поставь плейсхолдер {{link}}.
4. Сделай заголовок, 1-строчное summary и короткий хук для Reels по этой связке."""
    else:
        context_text = """Автор надиктовал или написал сольную заметку/идею для своего канала.
Задача:
1. Упакуй это в сильный, живой пост в Telegram HTML (до 1500 символов): цепляющий заголовок -> суть идеи/механики/истории -> конкретный практический смысл или шаг.
2. КРИТИЧЕСКИ ВАЖНО: Передай ТОЧНО то, что сказал автор, НЕ выдумывая от себя несуществующих «проведённых экспериментов» и «лабораторных результатов», если автор делится идеей или подходом!
3. Если автор упоминает свой ресурс/оффер (например, «у меня есть промпты, можете запросить» / «шаблон» / «таблица») — ОБЯЗАТЕЛЬНО сохрани этот призыв в конце поста.
4. Сохрани живой человеческий тон от первого лица, не превращая речь в канцелярит.
5. Сделай 1-строчное summary для дайджеста и 3-секундный хук для Reels."""

    if text_note:
        context_text += f"\n\nТекстовая заметка автора:\n{text_note}"

    user_input: list[dict] = [{"type": "text", "text": context_text}]
    if audio_bytes:
        user_input.append(
            {
                "type": "audio",
                "data": base64.b64encode(audio_bytes).decode("utf-8"),
                "mime_type": mime_type,
            }
        )

    res: VoicePostResult = _run_structured_interaction(
        system_instruction=system_instruction,
        user_input=user_input if audio_bytes else context_text,
        schema_cls=VoicePostResult,
        thinking_level="medium",
    )
    return res.model_dump()


def generate_weekly_feature(recent_topics: list[str]) -> dict:
    """Генерирует практическую 'Фичу недели' для сохранения и внедрения в бизнес."""
    system_instruction = (
        "Ты — директор по продуктовому росту и Retention-архитектор. "
        "Пишешь короткие, предельно прикладные разборы механик повторных продаж, которые читатели сохраняют в Избранное "
        "и пересылают команде.\n"
        f"{BANNED_CLICHES}\n{HTML_RULES}"
    )
    avoid = "\n".join(f"- {t}" for t in recent_topics) if recent_topics else "пока пусто"
    prompt = f"""Сгенерируй ОДНУ сильную прикладную механику (фичу недели) для роста повторных продаж, удержания (Retention) или LTV, которую можно внедрить в бизнес (e-com, сервис, подписка, школа, B2B/B2C) за 1-3 дня без переписывания всего продукта.

Не повторяй недавние темы:
{avoid}

Структура поста в post_html (до 1500 символов):
- <b>[Сильный прикладной заголовок без префикса 'Фича недели:' — через выгоду или боль]</b>
- Короткий заход (2 строки: где бизнес прямо сейчас теряет деньги на своей базе).
- <b>Как это устроено:</b> чётко по шагам (триггер -> действие -> условие без слива маржи скидками).
- <b>Готовый шаблон:</b> конкретное сообщение или правило в <code>...</code>, чтобы скопировать и запустить.
- <b>Как проверить результат:</b> одна конкретная метрика через 14 дней и главный риск.

Пиши живым языком практика, без воды и без вопросов-интерактивов в конце."""

    res: WeeklyFeatureResult = _run_structured_interaction(
        system_instruction=system_instruction,
        user_input=prompt,
        schema_cls=WeeklyFeatureResult,
        thinking_level="medium",
    )
    return res.model_dump()


def _sanitize_poll_payload(res: BlindTestResult) -> dict:
    """Программно гарантирует соблюдение жесткого регламента опроса (убирает ярлыки и префиксы)."""
    import re

    data = res.model_dump()
    label_prefix_re = re.compile(
        r"^\s*(?:слепой\s*тест|тест|опрос|кейс|битва\s*механик|рубрика)\s*[:\-–—]\s*",
        flags=re.IGNORECASE,
    )
    option_prefix_re = re.compile(
        r"^\s*(?:вариант\s*[абвabc123]|[абвabc123]\s*[\)\.\:])\s*",
        flags=re.IGNORECASE,
    )

    data["title"] = label_prefix_re.sub("", data["title"]).strip()
    data["poll_question"] = label_prefix_re.sub("", data["poll_question"]).strip()
    data["poll_options"] = [
        option_prefix_re.sub("", opt).strip()[:85]
        for opt in data.get("poll_options", [])
        if opt and opt.strip()
    ]
    # Убираем вложенные скобки, если модель случайно их вставила
    for field in ("setup_post_html", "answer_post_html", "poll_question"):
        data[field] = re.sub(r"\(([^()]*)\(([^()]*)\)([^()]*)\)", r"(\1— \2\3)", data[field])
    return data


def generate_blind_test(recent_topics: list[str]) -> dict:
    """Генерирует связку из контекста, чистого опроса по жесткому регламенту и разбора под спойлером."""
    system_instruction = (
        "Ты — владелец сильного бизнес-блога в Telegram. "
        "Пишешь как живой предприниматель: простыми словами, без канцелярита («гибкие альтернативы», «процесс знакомства»), "
        "без падежных ошибок и без школьных скобок. "
        "Делаешь короткие кейсы-головоломки на 15 секунд: сначала понятная история, потом чистый опрос, потом ответ под спойлером.\n"
        f"{BANNED_CLICHES}\n{HTML_RULES}"
    )
    avoid = "\n".join(f"- {t}" for t in recent_topics) if recent_topics else "пока пусто"
    prompt = f"""Придумай один реальный A/B-кейс из практики удержания клиентов, повторных продаж, ценообразования, CRM или онбординга (НЕ повторяй темы и механики из списка ниже!).

УЖЕ БЫЛО (нельзя повторять даже под другим соусом):
{avoid}

ЖЁСТКИЙ РЕГЛАМЕНТ ОФОРМЛЕНИЯ (соблюдать дословно):

1) setup_post_html (ПЕРВЫЙ пост — идёт ДО опроса, 3 коротких абзаца):
   - Абзац 1: конкретный бизнес и живая боль в цифрах (например: «В онлайн-школе 45% учеников бросали курс на 3-м уроке» или «В доставке еды половина новых клиентов не возвращалась за вторым заказом»). Пиши от третьего лица («команда сервиса», «ребята из проекта»), НЕ пиши «мы решили», чтобы не приписывать чужой бизнес автору канала.
   - Абзац 2: какие именно 2 (или 3) решения проверили — НАЗОВИ ИХ КОНКРЕТНО, без абстрактных слов вроде «гибкие альтернативы» или «мотивационные триггеры»!
   - Абзац 3: «Как думаете, что принесло больше денег? Проголосуйте ниже 👇»
   - ЗАПРЕЩЕНО: слово «Слепой тест», вложенные скобки, словарные определения базовых терминов.

2) poll_question (ВОПРОС ОПРОСА — до 150 символов):
   - 1–2 коротких предложения: мини-контекст бизнеса + прямой вопрос («Что сильнее подняло... / Что принесло больше...»).
   - Вопрос должен быть на 100% понятен даже отдельно от верхнего поста.
   - ЗАПРЕЩЕНО: писать «Слепой тест:», перечислять сами варианты внутри вопроса («Вариант А — ..., Вариант Б — ...»).

3) poll_options (2 или 3 ВАРИАНТА ОТВЕТА — каждый 15–55 символов):
   - ЗАПРЕЩЕНЫ префиксы «Вариант А:», «Вариант Б:», «1.», «А)».
   - ЕДИНАЯ ГРАММАТИКА И ДЛИНА: все варианты отвечают на вопрос одной и той же формой речи и примерно равны по длине. Все звучат правдоподобно.
   - Эталон хорошего опроса:
     • Вопрос: «В доставке роллов половина новичков не делает второй заказ. Что сработало лучше на 14-й день?»
     • Вариант 1: «Промокод на скидку 20%»
     • Вариант 2: «Подарочный ролл к заказу от 1500 ₽»
     • Вариант 3: «Обычное напоминание без бонуса»

4) answer_post_html (ТРЕТИЙ пост — идёт ПОСЛЕ опроса, БЕЗ пересказа задачи!):
   - Строка 1: <b>Что сработало на самом деле (жми после ответа):</b>
   - Строка 2: <tg-spoiler>Победил [точный вариант] — [+цифра]. Живое грамотное объяснение на 2–3 предложения, почему так сработала психология покупателя и как это повторить у себя.</tg-spoiler>

Проверь русский язык на идеальное согласование падежей и отсутствие «роботизированных» фраз перед ответом."""

    res: BlindTestResult = _run_structured_interaction(
        system_instruction=system_instruction,
        user_input=prompt,
        schema_cls=BlindTestResult,
        thinking_level="medium",
    )
    return _sanitize_poll_payload(res)


def generate_weekly_digest(published_posts: list[dict]) -> dict:
    """Собирает еженедельный LTV-дайджест из лучших публикаций за неделю."""
    system_instruction = (
        "Ты — редактор делового канала о повторных продажах, LTV и AI-маркетинге. "
        "Собираешь сжатый воскресный дайджест, ради которого люди заглядывают в канал раз в неделю.\n"
        f"{BANNED_CLICHES}\n{HTML_RULES}"
    )
    items_str = "\n".join(
        f"- [{p.get('rubric', 'post')}] {p.get('title')}: {p.get('summary', '')} (url: {p.get('url') or 'в канале'})"
        for p in published_posts
    )
    prompt = f"""Вот материалы, которые вышли в канале за эту неделю:
{items_str}

Собери <b>LTV-дайджест недели</b> в Telegram HTML (до 1600 символов):
1. Короткий заголовок: <b>📬 Главное за неделю: деньги из базы, тесты и механики</b>
2. По 1-2 сжатые строки на каждый материал выше (что конкретно там полезного или какая цифра).
3. Финальный блок <b>Один вывод недели</b>: самая практичная мысль в 2 предложения, с которой стоит начать понедельник."""

    res: DigestResult = _run_structured_interaction(
        system_instruction=system_instruction,
        user_input=prompt,
        schema_cls=DigestResult,
        thinking_level="low",
    )
    return res.model_dump()
