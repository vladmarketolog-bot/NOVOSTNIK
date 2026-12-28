"""Детерминированный анти-слоп гейт («CI/CD для текста») — проверяет черновик до и после LLM-критика."""

import re
import statistics

BANNED_PHRASES = (
    "я часто сталкиваюсь с тем",
    "главная ошибка маркетологов",
    "в современном мире",
    "давайте разберёмся",
    "давайте разберемся",
    "играйте вдолгую",
    "развивайте когортный анализ",
    "ключевой вызов",
    "подводя итоги",
    "уникальный",
    "революционный",
    "но самое важное тут другое",
    "лабораторный эксперимент",
    "разбор и ответ (жми после голосования",
    "удержание — наше все",
    "удержание — наше всё",
    "мощный буст",
    "гибкие альтернативы",
    "мотивационные триггеры",
    "процесса знакомства с продуктом",
    "процесс знакомства с продуктом",
    "не секрет, что",
    "мнение автора",
)

GARBAGE_PREFIX_RE = re.compile(
    r"(?:^|\n)\s*(?:<b>\s*)?(?:слепой\s*тест|тест|опрос|битва\s*механик|кейс|фича\s*недели|рубрика)\s*[:\-–—]",
    flags=re.IGNORECASE,
)
OPTION_PREFIX_RE = re.compile(
    r"^\s*(?:вариант\s*[абвabc123]\s*[:\)\.\-–—]*|[абвabc123]\s*[\)\.\:])",
    flags=re.IGNORECASE,
)
NESTED_PARENS_RE = re.compile(r"\([^()]*\([^()]*\)[^()]*\)")
BASIC_TERM_GLOSS_RE = re.compile(
    r"\b(?:CRM|SaaS|промпт\w*|онбординг\w*|оффер\w*|скрипт\w*|воронк\w*|ИИ|конверси\w*|трафик\w*)\s*\([^)]{4,45}\)",
    flags=re.IGNORECASE,
)
UNSUPPORTED_HTML_RE = re.compile(r"</?(?:br|p|div|ul|ol|li|h[1-6]|span|table|tr|td)\b[^>]*>", flags=re.IGNORECASE)
MARKDOWN_BOLD_RE = re.compile(r"\*\*[^*]+\*\*")
MARKDOWN_HEADER_RE = re.compile(r"(?m)^#{1,4}\s+\S")
FAKE_FIRST_PERSON_RE = re.compile(
    r"(?<!\w)(?:я\s+(?:протестировал\w*|запустил\w*|проверил\w*|сделал\w*|увидел\w*|считаю|думаю|решил\w*|наблюдал\w*|часто)|"
    r"мы\s+(?:протестировали|запустили|проверили|внедрили|увидели|получили)\s+в\s+наш\w*|"
    r"в\s+мо[ей]\w*\s+(?:практик|агентств|компани|команд))",
    flags=re.IGNORECASE,
)


def strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def _sentence_lengths(plain_text: str) -> list[int]:
    parts = re.split(r"[.!?…\n]+", plain_text)
    lengths = []
    for part in parts:
        words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+(?:[-'][A-Za-zА-Яа-яЁё0-9]+)?", part)
        if len(words) >= 2:
            lengths.append(len(words))
    return lengths


def count_stats_density(plain_text: str) -> int:
    """Считает количество процентов, сумм и множителей — ловит «табличный перегруз» цифрами."""
    # Убираем плейсхолдер ссылки
    cleaned = re.sub(r"\{+link\}+", " ", plain_text or "")
    # Ловим %, $, €, ₽, млн/тыс/млрд, x/× (но не обычные пункты списка или короткие числа типа '1-3')
    matches = re.findall(
        r"\d+(?:[.,]\d+)?\s*(?:%|₽|\$|€|млн|млрд|тыс|x\b|×)",
        cleaned,
        flags=re.IGNORECASE,
    )
    dollar_prefix = re.findall(r"[\$€₽]\s*\d+(?:[.,]\d+)?", cleaned)
    return len(matches) + len(dollar_prefix)


def compute_rhythm_metrics(html_text: str) -> dict:
    plain = strip_html(html_text)
    lengths = _sentence_lengths(plain)
    stat_count = count_stats_density(plain)
    if not lengths:
        return {
            "sentence_count": 0,
            "avg_words": 0.0,
            "std_words": 0.0,
            "long_ratio": 0.0,
            "char_count": len(plain),
            "stat_count": stat_count,
        }
    avg = statistics.mean(lengths)
    std = statistics.pstdev(lengths) if len(lengths) > 1 else 0.0
    long_ratio = sum(1 for n in lengths if n > 28) / len(lengths)
    return {
        "sentence_count": len(lengths),
        "avg_words": round(avg, 1),
        "std_words": round(std, 1),
        "long_ratio": round(long_ratio, 2),
        "char_count": len(plain),
        "stat_count": stat_count,
    }


def check_post_html(html_text: str, *, allow_first_person: bool = False, max_chars: int = 2200) -> dict:
    """Проверяет Telegram HTML-пост по жёстким правилам Voice Bible."""
    hard_errors: list[str] = []
    warnings: list[str] = []
    text = (html_text or "").strip()
    plain = strip_html(text)
    low = plain.lower()

    if not plain:
        return {"passed": False, "hard_errors": ["Пустой текст поста"], "warnings": [], "metrics": {}}

    for phrase in BANNED_PHRASES:
        if phrase in low:
            hard_errors.append(f"Найден запрещённый штамп: «{phrase}»")

    if GARBAGE_PREFIX_RE.search(text):
        hard_errors.append("Найден мусорный префикс/ярлык (например, «Слепой тест:», «Кейс:», «Фича недели:»)")

    nested = NESTED_PARENS_RE.findall(plain)
    if nested:
        for n in nested[:3]:
            hard_errors.append(f"Вложенные скобки: {n[:60]}")

    glosses = BASIC_TERM_GLOSS_RE.findall(plain)
    if glosses:
        for g in glosses[:4]:
            hard_errors.append(f"Лишняя словарная расшифровка базового термина: {g[:60]}")

    if UNSUPPORTED_HTML_RE.search(text):
        warnings.append("Найдены неподдерживаемые HTML-теги (<br>, <p>, <li> и т.п.) — лучше обычные переносы строк")

    if MARKDOWN_BOLD_RE.search(text) or MARKDOWN_HEADER_RE.search(text):
        warnings.append("Найдена Markdown-разметка (** или ###) вместо Telegram HTML")

    if not allow_first_person:
        unquoted = re.sub(r"«[^»]*»|\"[^\"]*\"", " ", plain)
        match = FAKE_FIRST_PERSON_RE.search(unquoted)
        if match:
            hard_errors.append(f"Фальшивое первое лицо в автопосте: «{match.group(0)}»")

    if len(plain) > max_chars:
        warnings.append(f"Пост слишком длинный для Telegram ({len(plain)} > {max_chars} симв.)")

    metrics = compute_rhythm_metrics(text)
    if metrics["stat_count"] > 6:
        hard_errors.append(
            f"Перегруз цифрами: {metrics['stat_count']} стат-метрик (проценты/суммы/множители) в одном посте — "
            "оставь 2–5 самых понятных цифр и расскажи одну цельную историю!"
        )
    elif metrics["stat_count"] > 5:
        warnings.append(
            f"На грани перегруза цифрами ({metrics['stat_count']} стат-метрик) — лучше оставить 2–4 опорные цифры."
        )
    if metrics["sentence_count"] >= 5 and metrics["std_words"] < 3.0:
        warnings.append(
            f"Монотонный ритм (разброс длины предложений std={metrics['std_words']}; чередуй короткие и длинные фразы)"
        )
    if metrics["long_ratio"] > 0.25:
        warnings.append(f"Слишком много длинных предложений >28 слов ({int(metrics['long_ratio'] * 100)}%)")

    return {
        "passed": len(hard_errors) == 0,
        "hard_errors": hard_errors,
        "warnings": warnings,
        "metrics": metrics,
    }


def check_poll_bundle(setup_post_html: str, poll_question: str, poll_options: list[str], answer_post_html: str) -> dict:
    """Проверяет связку опроса: контекст -> самодостаточный вопрос -> ровные варианты -> спойлер."""
    hard_errors: list[str] = []
    warnings: list[str] = []

    setup_chk = check_post_html(setup_post_html, allow_first_person=False, max_chars=1200)
    ans_chk = check_post_html(answer_post_html, allow_first_person=False, max_chars=1200)
    hard_errors.extend([f"[Контекст] {e}" for e in setup_chk["hard_errors"]])
    hard_errors.extend([f"[Ответ] {e}" for e in ans_chk["hard_errors"]])
    warnings.extend([f"[Контекст] {w}" for w in setup_chk["warnings"]])
    warnings.extend([f"[Ответ] {w}" for w in ans_chk["warnings"]])

    q = (poll_question or "").strip()
    q_low = q.lower()
    if not q:
        hard_errors.append("[Вопрос] Пустой вопрос опроса")
    else:
        if len(q) > 165:
            hard_errors.append(f"[Вопрос] Слишком длинный ({len(q)} > 165 симв.)")
        if GARBAGE_PREFIX_RE.search(q) or "слепой тест" in q_low:
            hard_errors.append("[Вопрос] Запрещён ярлык «Слепой тест»")
        if re.search(r"вариант\s*[абвabc12]", q_low):
            hard_errors.append("[Вопрос] Нельзя перечислять «Вариант А / Вариант Б» внутри вопроса")
        if NESTED_PARENS_RE.search(q):
            hard_errors.append("[Вопрос] Вложенные скобки в вопросе")

    opts = [o.strip() for o in (poll_options or []) if o and o.strip()]
    if len(opts) < 2 or len(opts) > 3:
        hard_errors.append(f"[Варианты] Должно быть 2 или 3 варианта, сейчас: {len(opts)}")
    else:
        seen = set()
        for idx, opt in enumerate(opts, 1):
            if OPTION_PREFIX_RE.search(opt):
                hard_errors.append(f"[Вариант {idx}] Запрещён префикс («Вариант А / 1. / А)»): «{opt}»")
            if len(opt) > 65:
                hard_errors.append(f"[Вариант {idx}] Слишком длинный ({len(opt)} > 65 симв.): «{opt}»")
            norm = opt.lower()
            if norm in seen:
                hard_errors.append(f"[Вариант {idx}] Дубль варианта: «{opt}»")
            seen.add(norm)
        lengths = [len(o) for o in opts]
        if min(lengths) > 0 and max(lengths) / min(lengths) > 2.3:
            warnings.append(
                f"[Варианты] Сильный перекос длины ({min(lengths)} vs {max(lengths)} симв.) — выровняй для честного опроса"
            )

    if "<tg-spoiler>" not in (answer_post_html or "").lower():
        hard_errors.append("[Ответ] Нет тега <tg-spoiler> для скрытия разбора")

    return {
        "passed": len(hard_errors) == 0,
        "hard_errors": hard_errors,
        "warnings": warnings,
        "metrics": {
            "question_chars": len(q),
            "option_count": len(opts),
            "setup_metrics": setup_chk["metrics"],
            "answer_metrics": ans_chk["metrics"],
        },
    }
