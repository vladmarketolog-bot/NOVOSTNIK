import argparse
import html
import logging
import sys
import time

from apscheduler.schedulers.blocking import BlockingScheduler

import ai_agent
import bot
import config
import db
import scraper

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def run_scout():
    """Собирает сильные материалы по Retention/LTV/CRM и отправляет лучший бриф автору (или в канал, если ADMIN_CHAT_ID не задан)."""
    logger.info("=== Запуск режима SCOUT (поиск сильных кейсов) ===")
    config.validate_config()

    try:
        db.delete_old_records(days=60)
    except Exception as e:
        logger.warning(f"Не удалось очистить старые записи БД: {e}")

    new_articles = scraper.get_all_new_articles()
    if not new_articles:
        logger.info("Новых необработанных статей не найдено.")
        return

    candidates = []
    articles_to_process = new_articles[:24]
    logger.info(f"Анализ {len(articles_to_process)} статей (round-robin по источникам)...")

    for article in articles_to_process:
        url = article["url"]
        title = article["title"]
        source = article["source"]
        pub_date = article["published_at"]

        logger.info(f"Обработка: '{title}' ({source})")
        text = scraper.fetch_article_text(url)
        if not text or len(text.split()) < 120:
            logger.info("Статья пропущена (слишком короткий или недоступный текст).")
            db.mark_url_processed(url, title, source, pub_date, "ignored")
            continue

        analysis = ai_agent.analyze_and_format_article(title, text, source)
        score = analysis.get("relevance_score", 0)
        is_rel = analysis.get("is_relevant", False)

        if is_rel and score >= config.MIN_RELEVANCE_SCORE:
            logger.info(f"Сильный кандидат! Оценка: {score}/100")
            candidates.append({"article": article, "analysis": analysis, "score": score})
            if len(candidates) >= 3:
                logger.info("Собрано 3 сильных кандидата, завершаем перебор.")
                break
        else:
            reason = analysis.get("rejection_reason") or f"низкий балл ({score} < {config.MIN_RELEVANCE_SCORE})"
            logger.info(f"Отклонено: {reason}")
            if not str(reason).startswith("Error:"):
                db.mark_url_processed(url, title, source, pub_date, "ignored")

    if not candidates:
        logger.info("Сегодня ни один материал не прошел жесткий порог качества. Тишина лучше мусора.")
        return

    candidates.sort(key=lambda c: c["score"], reverse=True)
    best = candidates[0]
    best_art = best["article"]
    best_an = best["analysis"]

    # Остальных кандидатов помечаем как ignored, чтобы не копился устаревший хвост
    for c in candidates[1:]:
        art = c["article"]
        db.mark_url_processed(art["url"], art["title"], art["source"], art["published_at"], "ignored")

    if config.ADMIN_CHAT_ID:
        brief_id = db.create_brief(
            {
                "rubric": "case",
                "url": best_art["url"],
                "title": best_art["title"],
                "source": best_art["source"],
                "published_at": best_art["published_at"],
                "relevance_score": best["score"],
                "hook_title": best_an.get("hook_title") or best_art["title"],
                "key_facts": best_an.get("key_facts", []),
                "catch_or_debate": best_an.get("catch_or_debate", ""),
                "reels_hook": best_an.get("reels_hook", ""),
                "auto_post_html": best_an.get("post_text", ""),
                "draft_post_html": "",
                "status": "pending_review",
                "admin_message_id": None,
                "preview_message_id": None,
                "channel_message_id": None,
            }
        )
        brief = db.get_brief(brief_id)
        admin_msg_id = bot.send_brief_to_admin(brief)
        if admin_msg_id:
            db.update_brief(brief_id, admin_message_id=admin_msg_id)
            db.mark_url_processed(best_art["url"], best_art["title"], best_art["source"], best_art["published_at"], "queued", admin_msg_id)
            logger.info(f"Бриф #{brief_id} отправлен автору в личку.")
            return

    # Fallback: если ADMIN_CHAT_ID не настроен — публикуем строгий авто-разбор без фейкового 'я'
    msg_id = bot.post_to_channel(best_an.get("post_text", ""), best_art["url"])
    if msg_id:
        db.mark_url_processed(best_art["url"], best_art["title"], best_art["source"], best_art["published_at"], "posted", msg_id)
        db.record_published_post(
            rubric="case",
            title=best_an.get("hook_title") or best_art["title"],
            summary="; ".join(best_an.get("key_facts", [])[:2]),
            telegram_message_id=msg_id,
            url=best_art["url"],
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

    # Команды управления прямо из Telegram
    if text.startswith("/"):
        cmd = text.split()[0].lower()
        if cmd in ("/start", "/help"):
            bot.notify_admin(
                f"👋 <b>Редактор канала на связи!</b>\n"
                f"Твой ADMIN_CHAT_ID: <code>{msg.chat.id}</code>\n\n"
                f"<b>Как работать за 1 минуту в день:</b>\n"
                f"1. Отвечай (Reply) голосовым или текстом на любой бриф — соберу живой пост с твоим комментарием.\n"
                f"2. Кидай голосовое просто так (без Reply) — оформлю пост в рубрику «Лаборатория» + хук для Reels.\n\n"
                f"<b>Команды:</b> /scout /feature /test /digest"
            )
            return
        if cmd == "/scout":
            bot.notify_admin("🔎 Ищу свежий кейс...")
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

    # Проверяем голос / аудио / текст
    voice_obj = msg.voice or msg.audio
    if not voice_obj and not text:
        return

    audio_bytes = None
    mime_type = "audio/ogg"
    if voice_obj:
        logger.info("Получено голосовое сообщение от автора, скачиваем...")
        audio_bytes, mime_type = bot.download_telegram_file(voice_obj.file_id)

    brief = None
    if msg.reply_to_message:
        brief = db.find_brief_by_admin_msg(msg.reply_to_message.message_id)

    bot.notify_admin("✍️ Собираю пост из твоего комментария...")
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
    if any(word in text.lower() for word in ("сразу", "публикуй", "в канал")):
        pub_id = _publish_brief(brief, use_draft=True)
        if pub_id:
            bot.notify_admin(
                f"🚀 Пост <b>#{brief_id}</b> сразу опубликован в канал!\n\n"
                f"🎬 <b>Хук для Reels:</b> <i>{html.escape(result.get('reels_hook', ''))}</i>"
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
    # Повторно отправляем превью, если оно ранее не дошло до админа
    for bid, brief in list(state.get("briefs", {}).items()):
        if brief.get("status") == "draft_ready" and not brief.get("preview_message_id") and brief.get("draft_post_html"):
            pid = bot.send_draft_preview_to_admin(
                brief_id=bid,
                post_html=brief["draft_post_html"],
                source_url=brief.get("url") or None,
                reels_hook=brief.get("reels_hook", ""),
            )
            if pid:
                db.update_brief(bid, preview_message_id=pid)

    offset = state.get("update_offset")

    try:
        updates = bot.bot.get_updates(
            offset=offset,
            timeout=5,
            allowed_updates=["message", "callback_query"],
        )
    except Exception as e:
        logger.error(f"Не удалось получить обновления Telegram (возможно, запущен другой polling/webhook): {e}")
        return

    if not updates:
        logger.info("Новых ответов от автора нет.")
        return

    logger.info(f"Получено обновлений: {len(updates)}")
    max_update_id = offset - 1 if offset else 0

    for upd in updates:
        if upd.update_id > max_update_id:
            max_update_id = upd.update_id

        # Сначала фиксируем offset, чтобы не зациклиться на сбойном сообщении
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


def run_feature():
    """Публикует еженедельную прикладную рубрику 'Фича недели'."""
    logger.info("=== Запуск рубрики: Фича недели ===")
    config.validate_config()
    recent = db.get_recent_topics()
    res = ai_agent.generate_weekly_feature(recent)

    msg_id = bot.post_to_channel(res["post_html"], source_url=None, disable_preview=True)
    if msg_id:
        db.record_published_post(
            rubric="feature",
            title=res["title"],
            summary=res["summary"],
            telegram_message_id=msg_id,
        )
        bot.notify_admin(
            f"🔧 <b>Фича недели опубликована!</b>\n<b>{html.escape(res['title'])}</b>\n\n"
            f"🎬 <b>Идея Reels к этому посту:</b>\n<i>{html.escape(res.get('reels_hook', ''))}</i>"
        )


def run_blind_test():
    """Публикует интерактивный 'Слепой тест' (Telegram Poll + разбор под спойлером)."""
    logger.info("=== Запуск рубрики: Слепой тест ===")
    config.validate_config()
    recent = db.get_recent_topics()
    res = ai_agent.generate_blind_test(recent)

    poll_msg_id = bot.send_poll_to_channel(
        question=res["poll_question"],
        options=res["poll_options"],
        explanation_post_html=res["companion_post_html"],
    )
    if poll_msg_id:
        db.record_published_post(
            rubric="blind_test",
            title=res["title"],
            summary=res["summary"],
            telegram_message_id=poll_msg_id,
        )
        bot.notify_admin(f"🎯 <b>Слепой тест опубликован!</b> ({html.escape(res['title'])})")


def run_digest():
    """Публикует еженедельный 'LTV-дайджест недели' из материалов за последние 7 дней."""
    logger.info("=== Запуск рубрики: LTV-дайджест недели ===")
    config.validate_config()
    recent_posts = db.get_recent_published_posts(days=7)
    if len(recent_posts) < 2:
        logger.info(f"Недостаточно постов за неделю для дайджеста ({len(recent_posts)}). Пропускаем.")
        return

    res = ai_agent.generate_weekly_digest(recent_posts)
    msg_id = bot.post_to_channel(res["post_html"], source_url=None, disable_preview=True)
    if msg_id:
        db.record_published_post(
            rubric="digest",
            title="LTV-дайджест недели",
            summary=f"Сводка {len(recent_posts)} материалов недели",
            telegram_message_id=msg_id,
        )
        bot.notify_admin(f"📬 <b>Еженедельный LTV-дайджест опубликован</b> ({len(recent_posts)} материалов).")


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
    parser = argparse.ArgumentParser(description="Telegram Editorial & Growth Engine")
    parser.add_argument(
        "--mode",
        choices=["scout", "inbox", "feature", "blind_test", "digest"],
        default="scout",
        help="Режим однократного запуска",
    )
    parser.add_argument("--loop", action="store_true", help="Алиас для --listen")
    parser.add_argument("--listen", action="store_true", help="Постоянный режим с polling лички и расписанием")
    args = parser.parse_args()

    logger.info("Бот-редактор запущен!")
    if args.listen or args.loop:
        run_listen_loop()
        return

    mode_map = {
        "scout": run_scout,
        "inbox": run_inbox_sync,
        "feature": run_feature,
        "blind_test": run_blind_test,
        "digest": run_digest,
    }
    mode_map[args.mode]()
    logger.info("Работа завершена.")


if __name__ == "__main__":
    main()
