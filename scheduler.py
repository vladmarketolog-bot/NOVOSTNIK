import argparse
import html
import logging

from apscheduler.schedulers.blocking import BlockingScheduler

import ai_agent
import bot
import config
import db
import llm_client
import scraper

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def _format_stats_footer() -> str:
    stats = llm_client.get_run_stats()
    models = ", ".join(stats["models"][:4]) or "n/a"
    cost = f"~{stats['cost_rub']:.2f} ₽" if stats["cost_rub"] > 0 else "по тарифу API"
    return f"<i>Модели: {html.escape(models)} | Запросов: {stats['calls']} | Стоимость: {cost}</i>"


def run_scout(dry_run: bool = False):
    """Собирает глубокие материалы по LTV/Retention (RSS + Google News + Perplexity), отбирает лучший и прогоняет через всю редакцию."""
    logger.info(f"=== Запуск режима SCOUT (Pro Editorial Stack, dry_run={dry_run}) ===")
    config.validate_config()
    llm_client.reset_run_stats()

    if not dry_run:
        try:
            db.delete_old_records(days=60)
        except Exception as e:
            logger.warning(f"Не удалось очистить старые записи БД: {e}")

    # Этап 0: Активный глубокий веб-поиск свежих LTV/Retention кейсов через Perplexity Sonar
    discovered = ai_agent.discover_deep_ltv_articles(max_per_query=4)

    new_articles = scraper.get_all_new_articles(extra_articles=discovered)
    if not new_articles:
        logger.info("Новых необработанных статей не найдено.")
        return

    candidates = []
    articles_to_screen = new_articles[:30]
    logger.info(f"Этап 1 (дешёвый скрининг фактов): {len(articles_to_screen)} кандидатов...")

    for article in articles_to_screen:
        url = article["url"]
        title = article["title"]
        source = article["source"]
        pub_date = article.get("published_at", "")
        snippet = article.get("snippet", "")

        logger.info(f"Скрининг: '{title}' ({source}, priority={article.get('ltv_priority', 0)})")
        text = scraper.fetch_article_text(url, rss_fallback=snippet)
        if not text or len(text.split()) < 120:
            logger.info("Пропуск (слишком короткий или недоступный текст).")
            if not dry_run:
                db.mark_url_processed(url, title, source, pub_date, "ignored")
            continue

        fs = ai_agent.screen_article_for_ltv(title, text, source)
        rel_score = int(fs.get("relevance_score", 0))
        depth_score = int(fs.get("ltv_depth_score", 0))
        clarity_score = int(fs.get("story_clarity_score", 50))
        has_brand = bool(fs.get("has_named_brand_story"))
        combined = ai_agent.compute_article_score(fs)

        if fs.get("is_relevant") and combined >= config.MIN_RELEVANCE_SCORE:
            logger.info(
                f"Сильный кандидат! Итог: {combined}/100 "
                f"(rel={rel_score}, ltv={depth_score}, clarity={clarity_score}, brand_story={has_brand})"
            )
            candidates.append(
                {
                    "article": article,
                    "fact_sheet": fs,
                    "score": combined,
                    "ltv_depth_score": depth_score,
                    "has_named_brand_story": has_brand,
                }
            )
            if len(candidates) >= 4:
                logger.info("Собрано 4 сильных кандидата, завершаем скрининг.")
                break
        else:
            reason = fs.get("rejection_reason") or (
                f"низкий балл ({combined} < {config.MIN_RELEVANCE_SCORE}, brand_story={has_brand}, clarity={clarity_score})"
            )
            logger.info(f"Отклонено: {reason}")
            if not dry_run and not str(reason).startswith("Error:"):
                db.mark_url_processed(url, title, source, pub_date, "ignored")

    if not candidates:
        logger.info("Сегодня ни один материал не прошел порог качества по LTV/Retention. Тишина лучше воды.")
        return

    # Приоритет отдаём самым глубоким по LTV/Retention материалам
    candidates.sort(key=lambda c: (c["score"], c["ltv_depth_score"]), reverse=True)
    best = candidates[0]
    best_art = best["article"]
    best_fs = best["fact_sheet"]

    if not dry_run:
        for c in candidates[1:]:
            art = c["article"]
            db.mark_url_processed(art["url"], art["title"], art["source"], art.get("published_at", ""), "ignored")

    # Этапы 2-5: Perplexity Pro Search -> Claude Sonnet 5.6 -> GPT-6.2 Sol Pro Критик -> (опционально) перепись
    logger.info(
        f"Этап 2-5 (полный цикл редакции) для победителя: '{best_art['title']}' "
        f"(score={best['score']}, ltv_depth={best['ltv_depth_score']})"
    )
    produced = ai_agent.produce_deep_case_post(best_art, best_fs)
    stats = llm_client.get_run_stats()

    if dry_run:
        logger.info("=== DRY RUN: публикация в канал отключена ===")
        print("\n--- ГОТОВЫЙ ПОСТ ---")
        print(produced.get("post_text", ""))
        print("\n--- REELS HOOK ---")
        print(produced.get("reels_hook", ""))
        print(f"\n--- QUALITY: {produced.get('editorial_score')}/100 | CITATIONS: {produced.get('research_citations')} ---")
        print(f"--- STATS: {stats} ---")
        return

    msg_id = bot.post_to_channel(produced.get("post_text", ""), best_art["url"])
    if msg_id:
        db.mark_url_processed(
            best_art["url"], best_art["title"], best_art["source"], best_art.get("published_at", ""), "posted", msg_id
        )
        db.record_published_post(
            rubric="case",
            title=produced.get("hook_title") or best_art["title"],
            summary=produced.get("summary") or "; ".join(produced.get("key_facts", [])[:2]),
            telegram_message_id=msg_id,
            url=best_art["url"],
            editorial_score=produced.get("editorial_score"),
            models_used=stats["models"],
            research_sources=produced.get("research_citations"),
        )
        extra_links = ""
        if produced.get("research_citations"):
            extra_links = f"\n🔎 <b>Доп. источников фактчека:</b> {len(produced['research_citations'])}"
        bot.notify_admin(
            f"📰 <b>Вышел разбор в канал</b> (редакция: <b>{produced.get('editorial_score', 0)}/100</b> | LTV-глубина: <b>{best['ltv_depth_score']}/100</b>)\n"
            f"<b>{html.escape(produced.get('hook_title') or best_art['title'])}</b>\n\n"
            f"🎬 <b>Хук для Reels:</b> <i>{html.escape(produced.get('reels_hook', ''))}</i>"
            f"{extra_links}\n"
            f"{_format_stats_footer()}"
        )


def _publish_brief(brief: dict, use_draft: bool = True) -> int | None:
    """Публикует бриф (черновик с голосом или авто-разбор) в канал."""
    post_html = brief.get("draft_post_html") if (use_draft and brief.get("draft_post_html")) else brief.get("auto_post_html", "")
    if not post_html:
        return None
    source_url = brief.get("url") or None
    msg_id = bot.post_to_channel(post_html, source_url=source_url, disable_preview=(source_url is None))
    if msg_id:
        db.update_brief(brief["id"], status="published", channel_message_id=msg_id)
        if source_url:
            db.mark_url_processed(
                source_url,
                brief.get("title", ""),
                brief.get("source", ""),
                brief.get("published_at", ""),
                "posted",
                msg_id,
            )
        db.record_published_post(
            rubric=brief.get("rubric", "case"),
            title=brief.get("draft_title") or brief.get("hook_title") or brief.get("title", ""),
            summary=brief.get("draft_summary") or "; ".join(brief.get("key_facts", [])[:2]),
            telegram_message_id=msg_id,
            url=source_url or "",
        )
    return msg_id


def _handle_callback_query(cq):
    data = cq.data or ""
    chat_id = cq.message.chat.id if cq.message else None
    if str(chat_id) != str(config.ADMIN_CHAT_ID):
        return

    try:
        if data.startswith("pub_auto:") or data.startswith("pub_draft:"):
            use_draft = data.startswith("pub_draft:")
            brief_id = data.split(":", 1)[1]
            brief = db.get_brief(brief_id)
            if not brief:
                bot.bot.answer_callback_query(cq.id, "Бриф не найден.")
                return
            if brief.get("status") == "published":
                bot.bot.answer_callback_query(cq.id, "Уже опубликовано.")
                return
            msg_id = _publish_brief(brief, use_draft=use_draft)
            if msg_id:
                bot.bot.answer_callback_query(cq.id, "Опубликовано в канал!")
                bot.notify_admin(f"🚀 Пост <b>#{brief_id}</b> опубликован в канал (ID: {msg_id}).")
            else:
                bot.bot.answer_callback_query(cq.id, "Ошибка публикации.")
        elif data.startswith("skip:"):
            brief_id = data.split(":", 1)[1]
            brief = db.get_brief(brief_id)
            if brief:
                db.update_brief(brief_id, status="skipped")
                if brief.get("url"):
                    db.mark_url_processed(brief["url"], brief.get("title", ""), brief.get("source", ""), brief.get("published_at", ""), "ignored")
            bot.bot.answer_callback_query(cq.id, "Пропущено.")
            bot.notify_admin(f"🗑 Бриф <b>#{brief_id}</b> пропущен.")
    except Exception as e:
        logger.error(f"Ошибка обработки callback {data}: {e}")


def _handle_admin_message(msg):
    if str(msg.chat.id) != str(config.ADMIN_CHAT_ID):
        return

    text = (msg.text or msg.caption or "").strip()

    if text.startswith("/"):
        cmd = text.split()[0].lower()
        if cmd in ("/start", "/help"):
            stack = "Polza.ai Pro Stack" if llm_client.has_polza() else "Gemini резервный"
            bot.notify_admin(
                f"👋 <b>Редактор канала на связи ({stack})!</b>\n"
                f"Канал сам копает LTV/Retention (Пн/Ср/Пт), публикует прикладную механику (Вт), "
                f"опрос по реальному кейсу (Чт) и LTV-дайджест (Вс).\n\n"
                f"<b>Как дополнять канал собой:</b>\n"
                f"Кидай сюда голосовое или текст — расшифрую, бережно упакую в твоём стиле и <b>сразу опубликую</b> (+ хук для Reels).\n"
                f"<i>Добавь слово «черновик», если сначала хочешь посмотреть текст.</i>\n\n"
                f"Команды: /scout /feature /test /digest"
            )
            return
        if cmd == "/scout":
            bot.notify_admin("🔎 Копаю свежие кейсы по LTV/Retention...")
            run_scout()
            return
        if cmd == "/feature":
            run_feature()
            return
        if cmd == "/test":
            run_blind_test()
            return
        if cmd == "/digest":
            run_digest()
            return

    voice_obj = msg.voice or msg.audio
    if not voice_obj and not text:
        return

    llm_client.reset_run_stats()
    audio_bytes = None
    mime_type = "audio/ogg"
    if voice_obj:
        logger.info("Получено голосовое сообщение от автора, скачиваем...")
        audio_bytes, mime_type = bot.download_telegram_file(voice_obj.file_id)

    brief = None
    if msg.reply_to_message:
        brief = db.find_brief_by_admin_msg(msg.reply_to_message.message_id)

    bot.notify_admin("✍️ Расшифровываю и собираю пост в твоём стиле...")
    result = ai_agent.compose_post_from_voice_or_note(
        audio_bytes=audio_bytes,
        mime_type=mime_type,
        text_note=text or None,
        brief=brief,
    )

    if brief:
        brief_id = brief["id"]
        db.update_brief(
            brief_id,
            draft_title=result["title"],
            draft_summary=result["summary"],
            draft_post_html=result["post_html"],
            reels_hook=result["reels_hook"],
            status="draft_ready",
        )
    else:
        brief_id = db.create_brief(
            {
                "rubric": "lab",
                "url": "",
                "title": result["title"],
                "source": "author_voice",
                "published_at": "",
                "relevance_score": 100,
                "hook_title": result["title"],
                "draft_title": result["title"],
                "draft_summary": result["summary"],
                "key_facts": [],
                "catch_or_debate": "",
                "reels_hook": result["reels_hook"],
                "auto_post_html": result["post_html"],
                "draft_post_html": result["post_html"],
                "status": "draft_ready",
                "admin_message_id": msg.message_id,
                "preview_message_id": None,
                "channel_message_id": None,
            }
        )

    brief = db.get_brief(brief_id)
    wants_preview = any(word in text.lower() for word in ("черновик", "превью", "покажи"))
    if not wants_preview:
        pub_id = _publish_brief(brief, use_draft=True)
        if pub_id:
            bot.notify_admin(
                f"🚀 <b>Твой пост (#{brief_id}) опубликован в канал!</b>\n"
                f"<b>{html.escape(result['title'])}</b>\n\n"
                f"🎬 <b>Хук для Reels:</b> <i>{html.escape(result.get('reels_hook', ''))}</i>\n"
                f"{_format_stats_footer()}"
            )
            return

    preview_msg_id = bot.send_draft_preview_to_admin(
        brief_id=brief_id,
        post_html=result["post_html"],
        source_url=brief.get("url") or None,
        reels_hook=result.get("reels_hook", ""),
    )
    if preview_msg_id:
        db.update_brief(brief_id, preview_message_id=preview_msg_id)


def run_inbox_sync():
    """Проверяет новые голосовые ответы и нажатия кнопок автора (работает без VPS через GitHub Actions)."""
    config.validate_config()
    if not config.ADMIN_CHAT_ID or not bot.bot:
        logger.info("ADMIN_CHAT_ID не задан — пропускаем проверку inbox.")
        return

    state = db.load_editorial_state()
    # Автоматически публикуем готовые черновики, ожидавшие отправки (если не было отправлено превью)
    for bid, brief in list(state.get("briefs", {}).items()):
        if brief.get("status") == "draft_ready" and not brief.get("preview_message_id") and brief.get("draft_post_html"):
            pub_id = _publish_brief(brief, use_draft=True)
            if pub_id:
                bot.notify_admin(
                    f"🚀 <b>Твой пост (#{bid}) опубликован в канал!</b>\n"
                    f"<b>{html.escape(brief.get('draft_title') or brief.get('title', ''))}</b>\n\n"
                    f"🎬 <b>Хук для Reels:</b> <i>{html.escape(brief.get('reels_hook', ''))}</i>"
                )

    offset = state.get("update_offset")

    try:
        updates = bot.bot.get_updates(
            offset=offset,
            timeout=5,
            allowed_updates=["message", "callback_query"],
        )
    except Exception as e:
        logger.error(f"Не удалось получить обновления Telegram: {e}")
        return

    if not updates:
        logger.info("Новых ответов от автора нет.")
        return

    logger.info(f"Получено обновлений: {len(updates)}")
    max_update_id = offset - 1 if offset else 0

    for upd in updates:
        if upd.update_id > max_update_id:
            max_update_id = upd.update_id

        st = db.load_editorial_state()
        st["update_offset"] = max_update_id + 1
        db.save_editorial_state(st)

        try:
            if upd.callback_query:
                _handle_callback_query(upd.callback_query)
            elif upd.message:
                _handle_admin_message(upd.message)
        except Exception as e:
            logger.error(f"Ошибка обработки update {upd.update_id}: {e}")
            bot.notify_admin("⚠️ Временный сбой при обработке сообщения (Polza/Gemini/Telegram). Попробуй переслать ещё раз.")


def run_feature(dry_run: bool = False):
    """Публикует еженедельную прикладную механику LTV/Retention."""
    logger.info(f"=== Запуск рубрики: Прикладная механика (dry_run={dry_run}) ===")
    config.validate_config()
    llm_client.reset_run_stats()
    recent = db.get_recent_topics()
    res = ai_agent.generate_weekly_feature(recent)
    stats = llm_client.get_run_stats()

    if dry_run:
        print(res["post_html"])
        print(f"\n--- QUALITY: {res.get('editorial_score')}/100 | STATS: {stats} ---")
        return

    msg_id = bot.post_to_channel(res["post_html"], source_url=None, disable_preview=True)
    if msg_id:
        db.record_published_post(
            rubric="feature",
            title=res["title"],
            summary=res["summary"],
            telegram_message_id=msg_id,
            editorial_score=res.get("editorial_score"),
            models_used=stats["models"],
            post_html=res.get("post_html", ""),
        )
        bot.notify_admin(
            f"🔧 <b>Прикладная механика опубликована</b> (редакция: <b>{res.get('editorial_score', 0)}/100</b>)\n"
            f"<b>{html.escape(res['title'])}</b>\n\n"
            f"🎬 <b>Идея Reels к этому посту:</b>\n<i>{html.escape(res.get('reels_hook', ''))}</i>\n"
            f"{_format_stats_footer()}"
        )


def run_blind_test(dry_run: bool = False):
    """Публикует опрос по реальному A/B-кейсу: контекст -> опрос -> разбор под спойлером."""
    logger.info(f"=== Запуск рубрики: Опрос по кейсу (dry_run={dry_run}) ===")
    config.validate_config()
    llm_client.reset_run_stats()
    recent = db.get_recent_topics()
    res = ai_agent.generate_blind_test(recent)
    stats = llm_client.get_run_stats()

    if dry_run:
        print("--- SETUP ---\n", res["setup_post_html"])
        print("--- QUESTION ---\n", res["poll_question"])
        print("--- OPTIONS ---\n", res["poll_options"])
        print("--- ANSWER ---\n", res["answer_post_html"])
        print(f"\n--- QUALITY: {res.get('editorial_score')}/100 | STATS: {stats} ---")
        return

    poll_msg_id = bot.send_poll_to_channel(
        question=res["poll_question"],
        options=res["poll_options"],
        setup_post_html=res["setup_post_html"],
        answer_post_html=res["answer_post_html"],
    )
    if poll_msg_id:
        db.record_published_post(
            rubric="blind_test",
            title=res["title"],
            summary=res["summary"],
            telegram_message_id=poll_msg_id,
            editorial_score=res.get("editorial_score"),
            models_used=stats["models"],
            blind_test_data={
                "setup_post_html": res.get("setup_post_html", ""),
                "poll_question": res.get("poll_question", ""),
                "poll_options": res.get("poll_options", []),
                "answer_post_html": res.get("answer_post_html", ""),
            },
        )
        bot.notify_admin(
            f"🎯 <b>Опрос по кейсу опубликован</b> (редакция: <b>{res.get('editorial_score', 0)}/100</b>)\n"
            f"<b>{html.escape(res['title'])}</b>\n"
            f"{_format_stats_footer()}"
        )


def run_digest(dry_run: bool = False):
    """Публикует еженедельный 'LTV-дайджест недели' из материалов за последние 7 дней."""
    logger.info(f"=== Запуск рубрики: LTV-дайджест недели (dry_run={dry_run}) ===")
    config.validate_config()
    llm_client.reset_run_stats()
    recent_posts = db.get_recent_published_posts(days=7)
    if len(recent_posts) < 2:
        logger.info(f"Недостаточно постов за неделю для дайджеста ({len(recent_posts)}). Пропускаем.")
        return

    res = ai_agent.generate_weekly_digest(recent_posts)
    stats = llm_client.get_run_stats()

    if dry_run:
        print(res["post_html"])
        print(f"\n--- STATS: {stats} ---")
        return

    msg_id = bot.post_to_channel(res["post_html"], source_url=None, disable_preview=True)
    if msg_id:
        db.record_published_post(
            rubric="digest",
            title="LTV-дайджест недели",
            summary=f"Сводка {len(recent_posts)} материалов недели",
            telegram_message_id=msg_id,
            models_used=stats["models"],
        )
        bot.notify_admin(
            f"📬 <b>Еженедельный LTV-дайджест опубликован</b> ({len(recent_posts)} материалов).\n"
            f"{_format_stats_footer()}"
        )


def run_listen_loop():
    """Постоянный режим для VPS/ПК: мгновенно ловит голосовые в личке и держит недельное расписание."""
    logger.info("Запуск в режиме постоянного продюсера (--listen)...")
    scheduler = BlockingScheduler()
    scheduler.add_job(run_scout, "cron", day_of_week="mon,wed,fri", hour=10, minute=0, id="scout")
    scheduler.add_job(run_feature, "cron", day_of_week="tue", hour=10, minute=0, id="feature")
    scheduler.add_job(run_blind_test, "cron", day_of_week="thu", hour=15, minute=0, id="blind_test")
    scheduler.add_job(run_digest, "cron", day_of_week="sun", hour=18, minute=0, id="digest")
    scheduler.add_job(run_inbox_sync, "interval", seconds=5, id="inbox_poll", max_instances=1)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")


def main():
    parser = argparse.ArgumentParser(description="Telegram Editorial & Growth Engine (Polza.ai Pro Stack)")
    parser.add_argument(
        "--mode",
        choices=["scout", "inbox", "feature", "blind_test", "digest"],
        default="scout",
        help="Режим однократного запуска",
    )
    parser.add_argument("--dry-run", action="store_true", help="Тестовый прогон без публикации в канал и без записи состояния")
    parser.add_argument("--loop", action="store_true", help="Алиас для --listen")
    parser.add_argument("--listen", action="store_true", help="Постоянный режим с polling лички и расписанием")
    args = parser.parse_args()

    logger.info("Бот-редактор запущен!")
    if args.listen or args.loop:
        run_listen_loop()
        return

    if args.mode == "scout":
        run_scout(dry_run=args.dry_run)
    elif args.mode == "inbox":
        run_inbox_sync()
    elif args.mode == "feature":
        run_feature(dry_run=args.dry_run)
    elif args.mode == "blind_test":
        run_blind_test(dry_run=args.dry_run)
    elif args.mode == "digest":
        run_digest(dry_run=args.dry_run)

    logger.info("Работа завершена.")


if __name__ == "__main__":
    main()
