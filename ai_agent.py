"""Профессиональная мульти-агентная редакция (Polza.ai + Voice Bible + Perplexity + Red-Team Критик)."""

import logging
import re
import urllib.parse
from typing import List, Optional

from pydantic import BaseModel, Field

import config
import editorial_checks
import llm_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

_voice_bible_cache: Optional[str] = None


def load_voice_bible(force_reload: bool = False) -> str:
    """Подгружает Конституцию вкуса (voice_bible.md) — правила ритма, стоп-лист и пары «Было → Стало»."""
    global _voice_bible_cache
    if _voice_bible_cache is None or force_reload:
        try:
            _voice_bible_cache = config.VOICE_BIBLE_PATH.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"Не удалось прочитать voice_bible.md: {e}")
            _voice_bible_cache = (
                "Пиши живо, как предприниматель-практик, без штампов, без вложенных скобок, "
                "короткие абзацы, минимум эмодзи."
            )
    return _voice_bible_cache


HTML_TECH_RULES = (
    "ТЕХНИЧЕСКИЙ ФОРМАТ TELEGRAM HTML: "
    "Используй ТОЛЬКО теги <b>...</b>, <i>...</i>, <code>...</code>, <tg-spoiler>...</tg-spoiler>. "
    "ЗАПРЕЩЕНЫ <br>, <p>, <div>, <ul>, <li>, <h1>-<h3>, **жирный**, ### заголовки, [текст](ссылка). "
    "Только обычные переносы строк (\\n)."
)


# --- Pydantic схемы этапов редакции ---


class DiscoveredArticleItem(BaseModel):
    title: str = Field(description="Точный заголовок найденного кейса/исследования.")
    url: str = Field(description="Прямой URL первоисточника (только реально существующие URL из поиска!).")
    why_ltv: str = Field(description="1 строка: какая цифра/механика по LTV, Retention, оттоку или повторным продажам внутри.")


class DiscoveryResult(BaseModel):
    articles: List[DiscoveredArticleItem] = Field(default_factory=list)


class FactSheetResult(BaseModel):
    """Этап 1 (Scout): ТОЛЬКО факты, цифры и скоринг — приоритет у историй КОНКРЕТНЫХ брендов!"""
    is_relevant: bool = Field(description="Подходит ли статья для канала про повторные продажи, Retention, LTV, лояльность, CRM и продуктовый маркетинг.")
    relevance_score: int = Field(description="Общая оценка практической пользы и интересности для живого читателя (0-100).")
    ltv_depth_score: int = Field(description="Насколько ясно материал показывает механику Retention, LTV, жизненного цикла клиента или повторных продаж (0-100).")
    has_named_brand_story: bool = Field(default=False, description="True ТОЛЬКО если это понятная история КОНКРЕТНОГО бренда/компании (кто -> какая проблема с клиентами -> что сделали -> результат). False для сводных 'State of...' отчётов и списков бенчмарков.")
    story_clarity_score: int = Field(default=50, description="Насколько легко пересказать историю простыми словами без графиков и статистики (0-100). Для сводных PDF-отчётов ставь <= 50.")
    rejection_reason: str = Field(default="", description="Короткая причина отклонения, если не подходит.")
    core_thesis: str = Field(default="", description="Главный сюжет в 1-2 простых предложениях (КТО, ЧТО сделал, ЗАЧЕМ).")
    hard_facts: List[str] = Field(default_factory=list, description="3-5 понятных фактов и цифр из истории (без воды и без свалки процентов).")
    mechanics: List[str] = Field(default_factory=list, description="Конкретные действия бренда/продукта/маркетинга, которые сработали.")
    caveats: str = Field(default="", description="Простая и честная оговорка (если есть) — кому это не подойдёт.")
    suggested_angle: str = Field(default="", description="Простой, сходу понятный угол подачи (как про бренд Ritual).")


class DraftCaseResult(BaseModel):
    hook_title: str = Field(description="Цепляющий заголовок без клише и ярлыков, через деньги, парадокс или потерю.")
    summary: str = Field(description="1-2 строки сути для воскресного дайджеста.")
    reels_hook: str = Field(description="1-2 разговорных предложения на первые 3 секунды Reels в стиле практика.")
    post_html: str = Field(description="Готовый пост в Telegram HTML (до 1650 символов) без фальшивого 'я', с плейсхолдером {link} в самом конце.")


class CriticResult(BaseModel):
    """Этап 4 (Red-Team Критик + LLM-Судья из другого семейства моделей)."""
    overall_score: int = Field(description="Итоговая оценка готовности к публикации (0-100).")
    voice_authenticity: int = Field(description="Насколько текст звучит как живой предприниматель, а не ИИ-учебник (0-100).")
    ltv_depth: int = Field(description="Глубина по LTV, Retention, экономике, цифрам и прикладным механикам (0-100).")
    clarity_no_slop: int = Field(description="Чистота русского языка, отсутствие штампов, вложенных скобок и канцелярита (0-100).")
    logic_and_honesty: int = Field(description="Точность фактов, отсутствие выдуманных экспериментов и честные ограничения (0-100).")
    hard_failures: List[str] = Field(default_factory=list, description="Конкретные провалы, из-за которых пост нельзя выпускать как есть.")
    critique_memo: str = Field(description="Жёсткий, конкретный список правок для Писателя (какую именно фразу вырезать и как переписать).")


class VoicePostResult(BaseModel):
    title: str = Field(description="Короткий сильный заголовок поста.")
    summary: str = Field(description="1-2 предложения сути для дайджеста недели.")
    post_html: str = Field(description="Финальный пост в Telegram HTML, сохраняющий живую позицию, обороты и оффер автора.")
    reels_hook: str = Field(description="Готовый 3-секундный хук для Reels по мотивам этой мысли.")


class WeeklyFeatureResult(BaseModel):
    title: str = Field(description="Прикладной заголовок без префикса 'Фича недели:'.")
    summary: str = Field(description="1 строка сути для дайджеста.")
    post_html: str = Field(description="Пост в Telegram HTML: потеря денег -> пошаговая механика -> шаблон в <code> -> метрика проверки и риск.")
    reels_hook: str = Field(description="Идея захода в Reels, ведущая на этот пост.")


class BlindTestResult(BaseModel):
    title: str = Field(description="Короткий человеческий заголовок задачи для дайджеста, без слова 'Слепой тест'.")
    summary: str = Field(description="1 живая строка сути для дайджеста.")
    setup_post_html: str = Field(description="Первый пост ДО опроса (3 коротких абзаца от третьего лица: бизнес и боль -> конкретные решения -> призыв голосовать ниже).")
    poll_question: str = Field(description="Самодостаточный 1-2-строчный вопрос (до 150 символов), БЕЗ ярлыка 'Слепой тест' и БЕЗ перечисления вариантов ответа внутри вопроса.")
    poll_options: List[str] = Field(description="2 или 3 параллельных по грамматике и похожих по длине варианта ответа (15-55 символов), БЕЗ префиксов 'Вариант А/Б'.")
    answer_post_html: str = Field(description="Третий пост ПОСЛЕ опроса: <b>Что сработало на самом деле (жми после ответа):</b>\\n<tg-spoiler>...</tg-spoiler>.")


class DigestResult(BaseModel):
    post_html: str = Field(description="Готовый воскресный LTV-дайджест в Telegram HTML (до 1650 символов).")


# --- Вспомогательные функции ролевой маршрутизации ---


def _scout_models() -> list[str]:
    return [config.POLZA_SCOUT_MODEL, *config.POLZA_SCOUT_FALLBACKS]


def _writer_models() -> list[str]:
    return [config.POLZA_WRITER_MODEL, *config.POLZA_WRITER_FALLBACKS]


def _critic_models() -> list[str]:
    return [config.POLZA_CRITIC_MODEL, *config.POLZA_CRITIC_FALLBACKS]


def _format_checks_feedback(chk: dict) -> str:
    lines = []
    for err in chk.get("hard_errors", []):
        lines.append(f"HARD ERROR: {err}")
    for warn in chk.get("warnings", []):
        lines.append(f"WARNING: {warn}")
    if chk.get("metrics"):
        lines.append(f"METRICS: {chk['metrics']}")
    return "\n".join(lines) if lines else "Автопроверки пройдены без ошибок."


def _critic_review_text(
    *,
    content_type: str,
    draft_summary_text: str,
    source_facts: str,
    det_checks: dict,
    allow_first_person: bool = False,
) -> CriticResult:
    """Кросс-модельный Red-Team Критик: оценивает текст глазами живого читателя в Telegram (а не рецензента научного журнала!)."""
    bible = load_voice_bible()
    system = (
        "Ты — главный редактор сильного Telegram-канала про LTV и Retention. "
        "Оценивай текст глазами ЗАНЯТОГО ПРЕДПРИНИМАТЕЛЯ, который листает ленту с телефона за 30 секунд!\n"
        "ГЛАВНЫЕ КРИТЕРИИ:\n"
        "1) **ТЕСТ ЗАГОЛОВКА (3 СЕКУНДЫ):** Поймёт ли читатель, НЕ открывавший статью, **кто/какой бизнес** и **что именно сделали**? За загадки и кривые переводы вроде «парадокс платного входа» или «платят чаще, остаются так же» — сразу ставь `overall_score <= 65`!\n"
        "2) Пост читается ЛЕГКО и СРАЗУ? Нет ли каши из цифр или непонятных терминов без живого объяснения?\n"
        "3) Один ясный сюжет с конкретным героем/брендом (как эталон про бренд Ritual в Voice Bible).\n"
        "4) Удобные буллеты с жирными ярлыками (`- <b>Название:</b> суть`), 2–5 понятных цифр на весь пост.\n"
        "5) Простой человеческий вывод для бизнеса (без лекций по статистике).\n"
        "6) НЕ штрафуй за плейсхолдер `{link}` — код автоматически заменяет его на кликабельную ссылку «Читать первоисточник»!\n"
        "7) НЕ штрафуй за аккуратную одиночную расшифровку английской аббревиатуры в скобках вроде `LTV (пожизненной ценности клиента)` — штрафуй только за вложенные скобки и объяснение базовых слов.\n\n"
        f"{bible}"
    )
    first_person_rule = (
        "В этом посте ДОПУСКАЕТСЯ и нужно сохранить живое «я» автора и его реальный призыв/оффер, НЕ приписывая ему выдуманных экспериментов."
        if allow_first_person
        else "В этом автопосте ОБЯЗАТЕЛЕН блок `<b>Мой комментарий:</b>` (не «Вывод для бизнеса» и не «мнение автора»). ЗАПРЕЩЕНО придумывать фейковые личные эксперименты вроде «я протестировал у себя»."
    )
    prompt = f"""Проверь черновик типа `{content_type}` перед публикацией в канал.
{first_person_rule}

ИСХОДНЫЕ ФАКТЫ (чтобы не было выдумок — но НЕ требуй впихнуть сюда все цифры из источника!):
{source_facts[:4500]}

ЧЕРНОВИК:
{draft_summary_text}

АВТОМАТИЧЕСКИЕ ПРОВЕРКИ (CI/CD ДЛЯ ТЕКСТА):
{_format_checks_feedback(det_checks)}

Выстави честные оценки (0-100):
- overall_score (если есть перегруз > 6 цифр, нет понятного сюжета или есть HARD ERROR — ставь <= 70!)
- voice_authenticity (как живой маркетолог vs сухой отчёт/учебник)
- ltv_depth (ясность логики по LTV, Retention и повторным продажам — через смысл, а не гору процентов!)
- clarity_no_slop (лёгкость чтения с телефона за 30 секунд, отсутствие канцелярита и лишних цифр)
- logic_and_honesty (нет выдуманных фактов, вывод логично вытекает из истории)

В critique_memo дай 2–4 коротких конкретных совета: какие лишние цифры вырезать, как упростить формулировку и сделать историю живее."""

    return llm_client.structured_completion(
        role="critic",
        system_instruction=system,
        user_prompt=prompt,
        schema_cls=CriticResult,
        models=_critic_models(),
        max_tokens=1600,
        gemini_thinking="medium",
    )


def _compute_combined_score(critic: CriticResult, det_checks: dict) -> int:
    penalty = len(det_checks.get("hard_errors", [])) * 12 + len(det_checks.get("warnings", [])) * 3
    return max(0, min(100, critic.overall_score - penalty))


def _sanitize_poll_payload(data: dict) -> dict:
    """Программно зачищает ярлыки и префиксы в опросе."""
    label_prefix_re = re.compile(
        r"^\s*(?:слепой\s*тест|тест|опрос|кейс|битва\s*механик|рубрика)\s*[:\-–—]\s*",
        flags=re.IGNORECASE,
    )
    option_prefix_re = re.compile(
        r"^\s*(?:вариант\s*[абвabc123]\s*[:\)\.\-–—]*|[абвabc123]\s*[\)\.\:])\s*",
        flags=re.IGNORECASE,
    )
    data = dict(data)
    data["title"] = label_prefix_re.sub("", data.get("title", "")).strip()
    data["poll_question"] = label_prefix_re.sub("", data.get("poll_question", "")).strip()
    data["poll_options"] = [
        option_prefix_re.sub("", opt).strip()[:85]
        for opt in data.get("poll_options", [])
        if opt and opt.strip()
    ]
    for field in ("setup_post_html", "answer_post_html", "poll_question"):
        data[field] = re.sub(r"\(([^()]*)\(([^()]*)\)([^()]*)\)", r"(\1— \2\3)", data.get(field, ""))
    return data


# --- Этап 0: Активный глубокий поиск свежих LTV/Retention статей через Perplexity Sonar ---


def discover_deep_ltv_articles(max_per_query: int = 4) -> list[dict]:
    """Ищет свежие исследования и кейсы по LTV/Retention по всему вебу (включая Bain, Reforge, Paddle, Klaviyo)."""
    if not llm_client.has_polza() or not config.ENABLE_WEB_RESEARCH:
        return []

    discovered: list[dict] = []
    seen_urls: set[str] = set()

    for query in config.DEEP_RESEARCH_QUERIES:
        res = llm_client.web_research(
            query=query,
            system_instruction=(
                "You are a senior growth research analyst. Return only genuine, recent primary articles, "
                "data studies, or practitioner case studies with real numbers on LTV, retention, churn, "
                "paywalls, onboarding, or repeat purchases. Include exact URLs."
            ),
            deep=False,
            max_tokens=1400,
        )
        raw_text = res.get("text", "")
        citations = res.get("citations", [])
        if not raw_text:
            continue

        try:
            parsed: DiscoveryResult = llm_client.structured_completion(
                role="discovery_parse",
                system_instruction=(
                    "Extract structured article leads ONLY from the provided research text and citation URLs. "
                    "Never invent or modify URLs. Skip homepage-only URLs."
                ),
                user_prompt=(
                    f"Research notes:\n{raw_text}\n\nVerified citation URLs:\n"
                    + "\n".join(citations[:20])
                ),
                schema_cls=DiscoveryResult,
                models=_scout_models(),
                max_tokens=1000,
                gemini_thinking="low",
            )
            allowed = set(citations)
            for item in parsed.articles[:max_per_query]:
                url = (item.url or "").strip()
                if not url.startswith("http") or url in seen_urls:
                    continue
                # Проверяем, что URL действительно пришёл из citations или текста поиска
                if allowed and url not in allowed and url not in raw_text:
                    continue
                domain = urllib.parse.urlparse(url).netloc.replace("www.", "")
                seen_urls.add(url)
                discovered.append(
                    {
                        "title": item.title.strip(),
                        "url": url,
                        "source": f"perplexity:{domain}",
                        "published_at": "",
                        "snippet": item.why_ltv.strip(),
                    }
                )
        except Exception as e:
            logger.warning(f"Не удалось разобрать результаты Perplexity discovery: {e}")

    logger.info(f"[discovery] Perplexity нашёл {len(discovered)} глубоких LTV/Retention кандидатов.")
    return discovered


def enrich_topic_with_research(title: str, core_facts: list[str], source_url: str = "") -> dict:
    """Короткий фактчек и контекст победившей истории через Perplexity Sonar Pro Search (без свалки посторонних цифр)."""
    if not llm_client.has_polza() or not config.ENABLE_WEB_RESEARCH:
        return {"notes": "", "citations": []}

    facts_block = "\n".join(f"- {f}" for f in core_facts[:6])
    query = (
        f"Briefly verify and add plain-English business context for this retention/LTV story:\n"
        f"Title: {title}\n"
        f"Source URL: {source_url or 'N/A'}\n"
        f"Core facts:\n{facts_block}\n\n"
        f"Return concisely (max 180 words, zero fluff):\n"
        f"1. Confirm the main story & headline numbers are accurate (flag any error or missing detail).\n"
        f"2. Who is the brand/audience and what makes this move smart in plain business terms?\n"
        f"3. One brief follow-up outcome or key takeaway for marketers (do NOT dump unrelated benchmark tables)."
    )
    res = llm_client.web_research(
        query=query,
        system_instruction=(
            "You are a rigorous fact-checker and LTV/retention analyst. Be skeptical, concise, and cite concrete numbers and sources."
        ),
        deep=True,
        max_tokens=1100,
    )
    return {
        "notes": res.get("text", ""),
        "citations": res.get("citations", []),
        "model": res.get("model", ""),
    }


# --- Этап 1: Быстрый отбор и извлечение чистых фактов (DeepSeek V4.1 Flash) ---


def screen_article_for_ltv(title: str, text: str, source_name: str) -> dict:
    """Дёшево отбирает сильные LTV/Retention материалы и формирует чистый Fact Sheet без прозы."""
    if not llm_client.has_polza() and not llm_client.has_gemini():
        return {"is_relevant": False, "relevance_score": 0, "ltv_depth_score": 0, "rejection_reason": "API keys missing"}

    truncated_text = text[:18000]
    system = (
        "Ты — жёсткий аналитик-фильтр редакции про удержание клиентов (Retention), LTV, отток (Churn), "
        "когорты, экономику подписок, повторные покупки, CRM и прикладную AI-автоматизацию маркетинга. "
        "Извлекай ТОЛЬКО сухие факты, цифры, выборки, таблицы и механики. НЕ пиши готовую художественную прозу."
    )
    prompt = f"""Оцени материал и извлеки понятную фактуру.
Заголовок: {title}
Источник: {source_name}
Текст (включая таблицы/списки):
{truncated_text}

ЖЁСТКИЙ ФИЛЬТР (мы ищем ИСТОРИИ БРЕНДОВ вроде кейса Ritual, а НЕ сухие сводные отчёты!):
- Пропускай (is_relevant=true) статьи про реальный кейс компании/бренда, продуктовую или маркетинговую стратегию удержания (Retention), LTV, жизненного цикла клиента, программы лояльности, повторных покупок, CRM, возврата клиентов или яркие эксперименты.
- СТАВЬ has_named_brand_story=true и высокий story_clarity_score (80+), если внутри есть **конкретный бренд/компания + понятная жизненная проблема + что конкретно сделали + какой смысл/результат**.
- СИЛЬНО ЗАНИЖАЙ story_clarity_score (<= 45) и ставь has_named_brand_story=false: сводным годовым отчётам («State of...», «Industry Benchmarks 2026»), таблицам без героя и пересказам 10 разных графиков — их тяжело и скучно читать в Telegram!
- ОТКЛОНЯЙ (is_relevant=false): обзоры инструментов («10 лучших сервисов»), HR-удержание сотрудников, вакансии, события/митапы, пресс-релизы без маркетинговой логики."""

    try:
        res: FactSheetResult = llm_client.structured_completion(
            role="scout",
            system_instruction=system,
            user_prompt=prompt,
            schema_cls=FactSheetResult,
            models=_scout_models(),
            max_tokens=1400,
            gemini_thinking="low",
        )
        return res.model_dump()
    except Exception as e:
        logger.error(f"Ошибка при скрининге статьи '{title}': {e}")
        return {
            "is_relevant": False,
            "relevance_score": 0,
            "ltv_depth_score": 0,
            "rejection_reason": f"Error: {e}",
            "hard_facts": [],
            "mechanics": [],
        }


# --- Этап 2-5: Глубокий разбор победителя (Perplexity -> Sonnet 5.6 -> GPT-6.2 Sol Pro Критик -> Перепись) ---


def produce_deep_case_post(article: dict, fact_sheet: dict) -> dict:
    """Полный редакционный цикл для победившего кейса."""
    title = article.get("title", "")
    source = article.get("source", "")
    url = article.get("url", "")
    raw_facts = fact_sheet.get("hard_facts", [])
    mechanics = fact_sheet.get("mechanics", [])

    # 2) Глубокий доресёрч и фактчек через Perplexity Sonar Pro Search
    enrichment = enrich_topic_with_research(title, raw_facts, source_url=url)
    enrichment_text = enrichment.get("notes", "")
    extra_citations = [c for c in enrichment.get("citations", []) if c != url][:5]

    facts_context = (
        f"ПЕРВОИСТОЧНИК: {title} ({source})\n"
        f"ТЕЗИС: {fact_sheet.get('core_thesis', '')}\n"
        f"УГОЛ ПОДАЧИ: {fact_sheet.get('suggested_angle', '')}\n"
        f"ФАКТЫ И ЦИФРЫ:\n" + "\n".join(f"- {f}" for f in raw_facts) + "\n\n"
        f"МЕХАНИКИ:\n" + "\n".join(f"- {m}" for m in mechanics) + "\n\n"
        f"ОГРАНИЧЕНИЯ И ПОДВОХИ:\n{fact_sheet.get('caveats', '')}\n"
    )
    if enrichment_text:
        facts_context += f"\nДОПОЛНИТЕЛЬНЫЕ БЕНЧМАРКИ И ФАКТЧЕК (Perplexity Sonar):\n{enrichment_text}\n"

    bible = load_voice_bible()
    writer_system = (
        "Ты — ведущий автор и редактор Telegram-канала про повторные продажи, Retention и LTV. "
        "Опирайся ТОЛЬКО на факты из брифа и доресёрча — ничего не выдумывай.\n\n"
        f"{HTML_TECH_RULES}\n\n{bible}"
    )
    writer_prompt = f"""Напиши кристально понятный пост-историю по эталону бренда Ritual из Voice Bible (до 1500 символов).

{facts_context}

ГЛАВНОЕ ПРАВИЛО ЗАГОЛОВКА:
Читатель, который НЕ читал статью, должен за 2 секунды понять **КТО (бренд или тип бизнеса)** и **ЧТО КОНКРЕТНО СДЕЛАЛ для удержания/LTV**.
- ✅ Хорошо: `⚡️ <b>LTV длиною в жизнь: как бренд Ritual растит удержание клиентов спустя 10 лет</b>`
- ✅ Хорошо: `⚡️ <b>Почему клиенты Starbucks возвращаются каждую неделю: ставка на подписку и баллы</b>`
- ❌ ПЛОХО (загадки и кривые кальки ЗАПРЕЩЕНЫ!): `Парадокс платного входа`, `Платят в 5 раз чаще, а остаются так же`, `Секрет удержания`.

ПРАВИЛА ТЕКСТА:
- Пиши нормальным живым русским языком, без кривых переводов вроде «платный вход» или «жёсткий пейволл» без пояснения. Если термин английский — скажи по-человечески (например, «платная подписка сразу при запуске приложения»).
- 2–4 понятные цифры на весь пост, встроенные прямо в историю (как «10 лет», «40% базы», «4,2 млн просмотров за 4 дня»).
- ОДИН сюжет: проблема клиентов → что сделал бренд → как запустили / почему это сработало → простой вывод для бизнеса.

ТОЧНАЯ СТРУКТУРА ПОСТА (post_html):
1. ⚡️ <b>[Понятный заголовок: Кто + Что сделал для удержания/LTV]</b>
2. Короткий заход (2–3 строки): жизненная ситуация или вопрос + какой бренд её решил.
3. <b>Главные инсайты:</b> — 3–4 пункта строго в формате:
   - <b>Короткий ярлык (2–3 слова):</b> 1–2 простых предложения без каши из цифр.
4. <b>Мой комментарий:</b> — (никогда не пиши «Вывод для бизнеса» или «мнение автора»!) простым живым языком: какую частую ошибку делают компании, почему подход из кейса работает и 1 простой совет маркетологам. Не выдумывай фейковые эксперименты от имени автора («я тестировал у себя»).
5. В самом конце:
Оригинал статьи:
{{link}}

Английские термины (`LTV`, `CAC`, `DTC`, `Retention`, `NRR`, `Churn`, `AOV`, `MRR`) можно ОДИН раз аккуратно пояснить в скобках, например: `LTV (пожизненной ценности клиента)`. Без вложенных скобок!

Также верни:
- hook_title (совпадает с заголовком без молнии),
- summary (1–2 строки сути для воскресного дайджеста),
- reels_hook (1–2 живых предложения для первых 3–4 секунд Reels по двухтактной формуле: узнаваемый бренд/масштаб + МГНОВЕННАЯ польза для бизнеса, выручки или возврата клиентов! НЕ пиши «пустые новости» без бизнес-ценности вроде «Очереди были, теперь точки закрываются» — предприниматель должен сходу понять, что это про деньги и его клиентов)."""

    draft: DraftCaseResult = llm_client.structured_completion(
        role="writer_case",
        system_instruction=writer_system,
        user_prompt=writer_prompt,
        schema_cls=DraftCaseResult,
        models=_writer_models(),
        max_tokens=2400,
        gemini_thinking="medium",
    )

    best_draft = draft
    best_checks = editorial_checks.check_post_html(draft.post_html, allow_first_person=False)
    best_critic = _critic_review_text(
        content_type="case",
        draft_summary_text=f"ЗАГОЛОВОК: {draft.hook_title}\n\n{draft.post_html}\n\nREELS HOOK: {draft.reels_hook}",
        source_facts=facts_context,
        det_checks=best_checks,
        allow_first_person=False,
    )
    best_score = _compute_combined_score(best_critic, best_checks)
    logger.info(
        f"[editorial] Case раунд 1: score={best_score}/100 "
        f"(voice={best_critic.voice_authenticity}, depth={best_critic.ltv_depth}, "
        f"slop={best_critic.clarity_no_slop}, hard_errors={len(best_checks['hard_errors'])})"
    )

    for r in range(config.MAX_REWRITE_ROUNDS):
        needs_rewrite = best_score < config.EDITORIAL_QUALITY_THRESHOLD or not best_checks["passed"]
        if not needs_rewrite:
            break

        logger.info(f"[editorial] Запускаю хирургическую перепись #{r + 1}...")
        rewrite_prompt = f"""Перепиши пост так, чтобы закрыть ВСЕ замечания Главреда и автопроверок, НЕ потеряв цифры и факты.

ИСХОДНЫЕ ФАКТЫ:
{facts_context}

ТЕКУЩИЙ ЧЕРНОВИК:
{best_draft.post_html}

ЗАМЕЧАНИЯ АВТОПРОВЕРОК:
{_format_checks_feedback(best_checks)}

РАЗБОР КРИТИКА:
{best_critic.critique_memo}
Провалы: {best_critic.hard_failures}

Сохрани плейсхолдер {{link}} в самом конце. Сделай текст короче, острее и живее."""

        revised: DraftCaseResult = llm_client.structured_completion(
            role="writer_case_rewrite",
            system_instruction=writer_system,
            user_prompt=rewrite_prompt,
            schema_cls=DraftCaseResult,
            models=_writer_models(),
            max_tokens=2400,
            gemini_thinking="medium",
        )
        rev_checks = editorial_checks.check_post_html(revised.post_html, allow_first_person=False)
        rev_critic = _critic_review_text(
            content_type="case",
            draft_summary_text=f"ЗАГОЛОВОК: {revised.hook_title}\n\n{revised.post_html}\n\nREELS HOOK: {revised.reels_hook}",
            source_facts=facts_context,
            det_checks=rev_checks,
            allow_first_person=False,
        )
        rev_score = _compute_combined_score(rev_critic, rev_checks)
        logger.info(f"[editorial] Case после переписи #{r + 1}: score={rev_score}/100 (было {best_score}/100)")
        if rev_score >= best_score:
            best_draft, best_checks, best_critic, best_score = revised, rev_checks, rev_critic, rev_score

    return {
        "hook_title": best_draft.hook_title,
        "summary": best_draft.summary,
        "key_facts": raw_facts[:4],
        "catch_or_debate": fact_sheet.get("caveats", ""),
        "reels_hook": best_draft.reels_hook,
        "post_text": best_draft.post_html,
        "research_citations": extra_citations,
        "editorial_score": best_score,
        "editorial_report": {
            "voice": best_critic.voice_authenticity,
            "depth": best_critic.ltv_depth,
            "clarity": best_critic.clarity_no_slop,
            "honesty": best_critic.logic_and_honesty,
            "hard_errors": best_checks["hard_errors"],
            "critique": best_critic.critique_memo,
        },
    }


def compute_article_score(fs: dict) -> int:
    """Взвешивает пользу, глубину LTV и ПОНЯТНОСТЬ истории конкретного бренда (штрафует сводные отчёты)."""
    rel = max(int(fs.get("relevance_score", 0)), 0)
    depth = max(int(fs.get("ltv_depth_score", 0)), 0)
    clarity = max(int(fs.get("story_clarity_score", 50)), 0)
    brand_bonus = 12 if fs.get("has_named_brand_story") else -20
    return max(0, min(100, int(round(rel * 0.35 + depth * 0.30 + clarity * 0.35)) + brand_bonus))


def analyze_and_format_article(title: str, text: str, source_name: str, url: str = "") -> dict:
    """Удобная обёртка: сначала дешёвый скрининг, затем (если проходит порог) полный цикл редакции."""
    fs = screen_article_for_ltv(title, text, source_name)
    depth = max(int(fs.get("ltv_depth_score", 0)), 0)
    combined_screen = compute_article_score(fs)

    if not fs.get("is_relevant") or combined_screen < config.MIN_RELEVANCE_SCORE:
        return {
            "is_relevant": False,
            "relevance_score": combined_screen,
            "ltv_depth_score": depth,
            "has_named_brand_story": bool(fs.get("has_named_brand_story")),
            "post_text": None,
            "rejection_reason": fs.get("rejection_reason") or f"низкий балл ({combined_screen} < {config.MIN_RELEVANCE_SCORE})",
        }

    article = {"title": title, "source": source_name, "url": url}
    produced = produce_deep_case_post(article, fs)
    return {
        "is_relevant": True,
        "relevance_score": combined_screen,
        "ltv_depth_score": depth,
        **produced,
    }


# --- Voice-to-Post Pro Pipeline (Whisper Large V3 / GigaAM-v3 -> Sonnet 5.6 -> GPT-6.2 Sol Pro) ---


def compose_post_from_voice_or_note(
    *,
    audio_bytes: bytes | None = None,
    mime_type: str = "audio/ogg",
    text_note: str | None = None,
    brief: dict | None = None,
) -> dict:
    """Транскрибирует голосовое через Whisper/GigaAM и оформляет живой пост с проверкой Критика."""
    parts = []
    if audio_bytes:
        ext = "ogg"
        if "mp3" in mime_type:
            ext = "mp3"
        elif "wav" in mime_type:
            ext = "wav"
        elif "m4a" in mime_type:
            ext = "m4a"
        transcript = llm_client.transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            filename=f"voice.{ext}",
        )
        if transcript:
            parts.append(f"Расшифровка голосового автора:\n{transcript}")
    if text_note:
        parts.append(f"Текстовая заметка автора:\n{text_note}")

    author_raw = "\n\n".join(parts).strip()
    if not author_raw:
        raise ValueError("Пустая заметка автора (ни аудио, ни текста).")

    bible = load_voice_bible()
    system = (
        "Ты — личный редактор и ghostwriter предпринимателя (стиль: живой документальный практик, "
        "как в сильных Reels — прямо, без корпоративной воды). "
        "Главная задача: СОХРАНИТЬ голос, примеры, позицию и офферы автора без искажений и без ИИ-шаблонов.\n\n"
        f"{HTML_TECH_RULES}\n\n{bible}"
    )

    if brief:
        facts = "\n".join(f"- {f}" for f in brief.get("key_facts", []))
        prompt = f"""У тебя есть кейс-первоисточник и живой комментарий автора.
Заголовок кейса: {brief.get('hook_title') or brief.get('title')}
Источник: {brief.get('source')}
Факты:
{facts}

{author_raw}

ЗАДАЧА:
1. Коротко и ярко дай суть и цифры кейса (4-6 строк).
2. Добавь раздел <b>Мой комментарий</b> — раскрой ИМЕННО мысль автора его живым языком (убери только слова-паразиты вроде «эээ/короче», НЕ превращай в канцелярит и НИКОГДА не пиши «мнение автора»).
3. В конце поставь плейсхолдер {{link}}.
4. Сохрани все реальные офферы/призывы автора, если он их упомянул."""
    else:
        prompt = f"""Автор прислал сольную заметку или голосовое для своего канала.

{author_raw}

ЗАДАЧА:
1. Упакуй в живой, плотный пост в Telegram HTML (до 1500 символов): цепляющий заголовок -> суть идеи/наблюдения/механики -> конкретный смысл или следующий шаг.
2. КРИТИЧЕСКИ ВАЖНО: НЕ выдумывай несуществующих «проведённых экспериментов» и цифр, которых автор не говорил!
3. Если автор упоминает свой ресурс/оффер («у меня есть промпты, можете запросить», «таблица», «шаблон») — ОБЯЗАТЕЛЬНО сохрани этот призыв в конце.
4. Сохрани живой тон от первого лица, не добавляй словарные скобки к CRM/SaaS/промпт/онбординг.
5. Сделай summary (1 строка) и reels_hook (3 секунды)."""

    draft: VoicePostResult = llm_client.structured_completion(
        role="writer_voice",
        system_instruction=system,
        user_prompt=prompt,
        schema_cls=VoicePostResult,
        models=_writer_models(),
        max_tokens=2000,
        gemini_thinking="medium",
    )

    best_draft = draft
    best_checks = editorial_checks.check_post_html(draft.post_html, allow_first_person=True)
    if not best_checks["passed"] or config.MAX_REWRITE_ROUNDS > 0:
        critic = _critic_review_text(
            content_type="author_voice",
            draft_summary_text=f"ЗАГОЛОВОК: {draft.title}\n\n{draft.post_html}",
            source_facts=author_raw,
            det_checks=best_checks,
            allow_first_person=True,
        )
        score = _compute_combined_score(critic, best_checks)
        if score < config.EDITORIAL_QUALITY_THRESHOLD or not best_checks["passed"]:
            revised: VoicePostResult = llm_client.structured_completion(
                role="writer_voice_rewrite",
                system_instruction=system,
                user_prompt=(
                    f"Исправь черновик по замечаниям Критика, СОХРАНИВ точную мысль и оффер автора:\n\n"
                    f"ИСХОДНАЯ РЕЧЬ АВТОРА:\n{author_raw}\n\n"
                    f"ЧЕРНОВИК:\n{draft.post_html}\n\n"
                    f"АВТОПРОВЕРКИ:\n{_format_checks_feedback(best_checks)}\n\n"
                    f"КРИТИКА:\n{critic.critique_memo}"
                ),
                schema_cls=VoicePostResult,
                models=_writer_models(),
                max_tokens=2000,
                gemini_thinking="medium",
            )
            rev_checks = editorial_checks.check_post_html(revised.post_html, allow_first_person=True)
            if len(rev_checks["hard_errors"]) <= len(best_checks["hard_errors"]):
                best_draft = revised

    return best_draft.model_dump()


# --- Еженедельная рубрика: Прикладная LTV-механика (вторник) ---


def generate_weekly_feature(recent_topics: list[str]) -> dict:
    """Генерирует глубокую прикладную LTV/Retention механику на внедрение за 1-3 дня."""
    avoid = "\n".join(f"- {t}" for t in recent_topics) if recent_topics else "пока пусто"

    research_notes = ""
    if llm_client.has_polza() and config.ENABLE_WEB_RESEARCH:
        res = llm_client.web_research(
            query=(
                "Give ONE concrete, high-ROI customer retention or LTV tactic (not in this list: "
                f"{', '.join(recent_topics[-8:]) if recent_topics else 'none'}) with a real documented benchmark or % lift "
                "from SaaS, subscription apps, or ecommerce (e.g., involuntary churn dunning, pause-vs-cancel, "
                "post-purchase day-N replenishment, annual-plan nudge, onboarding milestone activation, RFM winback)."
            ),
            system_instruction="Return concise factual evidence: tactic, target segment, exact % lift/benchmark, and source URL.",
            deep=False,
            max_tokens=700,
        )
        research_notes = res.get("text", "")

    bible = load_voice_bible()
    system = (
        "Ты — директор по продуктовому росту и Retention-архитектор. "
        "Пишешь короткие, предельно прикладные разборы механик повторных продаж, которые владельцы бизнеса сохраняют в Избранное.\n\n"
        f"{HTML_TECH_RULES}\n\n{bible}"
    )
    prompt = f"""Сгенерируй ОДНУ сильную прикладную механику для роста повторных продаж, удержания или LTV, которую реально внедрить за 1-3 дня.

НЕ повторяй недавние темы:
{avoid}

{"ОПОРА НА РЕАЛЬНЫЕ БЕНЧМАРКИ (Perplexity):\n" + research_notes if research_notes else ""}

Структура post_html (до 1550 символов):
- <b>Сильный прикладной заголовок</b> (без префикса «Фича недели:», через выгоду или потерю денег).
- Короткий заход (2 строки: где бизнес прямо сейчас теряет деньги на уже купленной базе).
- <b>Как устроено:</b> чётко по шагам (триггер -> действие -> условие, без слива маржи тупыми скидками).
- <b>Готовый шаблон:</b> конкретное сообщение/правило в <code>...</code> — скопируй и запускай.
- <b>Как проверить результат:</b> одна точная метрика через 14 дней и главный риск.

Без фейкового «я» и без вопросов-интерактивов в конце."""

    best: WeeklyFeatureResult = llm_client.structured_completion(
        role="writer_feature",
        system_instruction=system,
        user_prompt=prompt,
        schema_cls=WeeklyFeatureResult,
        models=_writer_models(),
        max_tokens=2200,
        gemini_thinking="medium",
    )
    best_chk = editorial_checks.check_post_html(best.post_html, allow_first_person=False)
    critic = _critic_review_text(
        content_type="feature",
        draft_summary_text=f"ЗАГОЛОВОК: {best.title}\n\n{best.post_html}",
        source_facts=research_notes or "Прикладная механика (не выдумывать несуществующие названия компаний и фейковые цифры).",
        det_checks=best_chk,
        allow_first_person=False,
    )
    best_score = _compute_combined_score(critic, best_chk)
    if (best_score < config.EDITORIAL_QUALITY_THRESHOLD or not best_chk["passed"]) and config.MAX_REWRITE_ROUNDS > 0:
        rev: WeeklyFeatureResult = llm_client.structured_completion(
            role="writer_feature_rewrite",
            system_instruction=system,
            user_prompt=(
                f"Перепиши пост по критике, сохранив конкретный шаблон и метрику проверки:\n\n"
                f"ЧЕРНОВИК:\n{best.post_html}\n\n"
                f"АВТОПРОВЕРКИ:\n{_format_checks_feedback(best_chk)}\n\n"
                f"КРИТИКА:\n{critic.critique_memo}"
            ),
            schema_cls=WeeklyFeatureResult,
            models=_writer_models(),
            max_tokens=2200,
            gemini_thinking="medium",
        )
        rev_chk = editorial_checks.check_post_html(rev.post_html, allow_first_person=False)
        rev_critic = _critic_review_text(
            content_type="feature",
            draft_summary_text=f"ЗАГОЛОВОК: {rev.title}\n\n{rev.post_html}",
            source_facts=research_notes or "Прикладная механика.",
            det_checks=rev_chk,
            allow_first_person=False,
        )
        if _compute_combined_score(rev_critic, rev_chk) >= best_score:
            best, best_score = rev, _compute_combined_score(rev_critic, rev_chk)

    out = best.model_dump()
    out["editorial_score"] = best_score
    return out


# --- Еженедельная рубрика: Опрос по реальному кейсу (четверг) ---


def generate_blind_test(recent_topics: list[str]) -> dict:
    """Генерирует задачу-опрос по жёсткому регламенту, опираясь на реальный A/B-кейс через Perplexity."""
    avoid = "\n".join(f"- {t}" for t in recent_topics) if recent_topics else "пока пусто"

    real_case_notes = ""
    if llm_client.has_polza() and config.ENABLE_WEB_RESEARCH:
        res = llm_client.web_research(
            query=(
                "Find ONE real, documented A/B test or controlled experiment on customer retention, LTV, "
                "churn reduction, pricing, paywall, onboarding, or repeat purchases with a surprising winner "
                "and exact % result. Avoid repeating: "
                + (", ".join(recent_topics[-8:]) if recent_topics else "none")
            ),
            system_instruction="Return concise factual summary: business type, problem, exact variants tested, winner, % lift, why it worked, source URL.",
            deep=False,
            max_tokens=700,
        )
        real_case_notes = res.get("text", "")

    bible = load_voice_bible()
    system = (
        "Ты — владелец сильного бизнес-блога в Telegram. "
        "Пишешь как живой предприниматель: простыми словами, без канцелярита и школьных скобок. "
        "Делаешь короткие кейсы-головоломки на 15 секунд: понятная история -> чистый самодостаточный опрос -> разбор под спойлером.\n\n"
        f"{HTML_TECH_RULES}\n\n{bible}"
    )
    prompt = f"""Собери связку из контекста, опроса и ответа по ЖЁСТКОМУ РЕГЛАМЕНТУ из Voice Bible.

УЖЕ БЫЛО (нельзя повторять):
{avoid}

{"РЕАЛЬНЫЙ A/B-КЕЙС ДЛЯ ОСНОВЫ (Perplexity):\n" + real_case_notes if real_case_notes else "Опирайся на типичный, реалистичный и честный кейс из практики удержания/LTV."}

Проверь перед выдачей:
1) setup_post_html — 3 коротких абзаца от третьего лица, без слова «Слепой тест» и без вложенных скобок.
2) poll_question — до 150 символов, понятен ДАЖЕ без верхнего поста, БЕЗ перечисления вариантов ответа внутри вопроса и БЕЗ «Слепой тест:».
3) poll_options — 2 или 3 варианта (15-55 символов), БЕЗ префиксов «Вариант А/Б/1.», одинаковая грамматика и близкая длина.
4) answer_post_html — строка 1: <b>Что сработало на самом деле (жми после ответа):</b>\nстрока 2: <tg-spoiler>Победил [точный вариант] — [+цифра]. Живое объяснение психологии на 2-3 предложения.</tg-spoiler>"""

    best_raw: BlindTestResult = llm_client.structured_completion(
        role="writer_poll",
        system_instruction=system,
        user_prompt=prompt,
        schema_cls=BlindTestResult,
        models=_writer_models(),
        max_tokens=2000,
        gemini_thinking="medium",
    )
    best = _sanitize_poll_payload(best_raw.model_dump())
    best_chk = editorial_checks.check_poll_bundle(
        best["setup_post_html"], best["poll_question"], best["poll_options"], best["answer_post_html"]
    )
    critic = _critic_review_text(
        content_type="poll_case",
        draft_summary_text=(
            f"ПОСТ ДО ОПРОСА:\n{best['setup_post_html']}\n\n"
            f"ВОПРОС ОПРОСА:\n{best['poll_question']}\n\n"
            f"ВАРИАНТЫ:\n" + "\n".join(f"- {o}" for o in best["poll_options"]) + "\n\n"
            f"ОТВЕТ ПОСЛЕ ОПРОСА:\n{best['answer_post_html']}"
        ),
        source_facts=real_case_notes or "Проверь реалистичность цифр, согласование падежей и понятность вопроса БЕЗ контекста.",
        det_checks=best_chk,
        allow_first_person=False,
    )
    best_score = _compute_combined_score(critic, best_chk)
    logger.info(f"[editorial] Poll раунд 1: score={best_score}/100 (hard_errors={len(best_chk['hard_errors'])})")

    if (best_score < config.EDITORIAL_QUALITY_THRESHOLD or not best_chk["passed"]) and config.MAX_REWRITE_ROUNDS > 0:
        rev_raw: BlindTestResult = llm_client.structured_completion(
            role="writer_poll_rewrite",
            system_instruction=system,
            user_prompt=(
                f"Исправь опрос и оба поста, закрыв ВСЕ замечания:\n\n"
                f"ТЕКУЩИЙ ВАРИАНТ:\n{best}\n\n"
                f"АВТОПРОВЕРКИ:\n{_format_checks_feedback(best_chk)}\n\n"
                f"КРИТИКА:\n{critic.critique_memo}"
            ),
            schema_cls=BlindTestResult,
            models=_writer_models(),
            max_tokens=2000,
            gemini_thinking="medium",
        )
        rev = _sanitize_poll_payload(rev_raw.model_dump())
        rev_chk = editorial_checks.check_poll_bundle(
            rev["setup_post_html"], rev["poll_question"], rev["poll_options"], rev["answer_post_html"]
        )
        rev_critic = _critic_review_text(
            content_type="poll_case",
            draft_summary_text=(
                f"ПОСТ ДО ОПРОСА:\n{rev['setup_post_html']}\n\n"
                f"ВОПРОС ОПРОСА:\n{rev['poll_question']}\n\n"
                f"ВАРИАНТЫ:\n" + "\n".join(f"- {o}" for o in rev["poll_options"]) + "\n\n"
                f"ОТВЕТ ПОСЛЕ ОПРОСА:\n{rev['answer_post_html']}"
            ),
            source_facts=real_case_notes or "Проверь реалистичность цифр и понятность вопроса без контекста.",
            det_checks=rev_chk,
            allow_first_person=False,
        )
        rev_score = _compute_combined_score(rev_critic, rev_chk)
        logger.info(f"[editorial] Poll после переписи: score={rev_score}/100 (было {best_score}/100)")
        if rev_score >= best_score:
            best, best_score = rev, rev_score

    best["editorial_score"] = best_score
    return best


# --- Еженедельный воскресный дайджест ---


def generate_weekly_digest(published_posts: list[dict]) -> dict:
    """Собирает плотный воскресный LTV-дайджест из материалов недели."""
    bible = load_voice_bible()
    system = (
        "Ты — редактор делового канала о повторных продажах, LTV и AI-маркетинге. "
        "Собираешь сжатый воскресный дайджест, ради которого люди заглядывают в канал раз в неделю.\n\n"
        f"{HTML_TECH_RULES}\n\n{bible}"
    )
    items_str = "\n".join(
        f"- [{p.get('rubric', 'post')}] {p.get('title')}: {p.get('summary', '')} (url: {p.get('url') or 'в канале'})"
        for p in published_posts
    )
    prompt = f"""Вот материалы, которые вышли в канале за эту неделю:
{items_str}

Собери <b>LTV-дайджест недели</b> в Telegram HTML (до 1650 символов):
1. Короткий заголовок: <b>Главное за неделю: деньги из базы, тесты и механики</b>
2. По 1-2 сжатые живые строки на каждый материал (главная цифра или прикладная мысль).
3. Финальный блок <b>Один вывод недели</b>: самая практичная мысль в 2 предложения на понедельник.
Без воды, штампов и вопросов в конце."""

    res: DigestResult = llm_client.structured_completion(
        role="writer_digest",
        system_instruction=system,
        user_prompt=prompt,
        schema_cls=DigestResult,
        models=_writer_models(),
        max_tokens=1800,
        gemini_thinking="low",
    )
    chk = editorial_checks.check_post_html(res.post_html, allow_first_person=False)
    if not chk["passed"]:
        logger.warning(f"[editorial] Digest warnings/errors: {chk['hard_errors']}")
    return res.model_dump()
