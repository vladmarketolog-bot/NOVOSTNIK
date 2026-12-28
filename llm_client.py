"""Единый шлюз к Polza.ai (Claude, GPT, DeepSeek, Perplexity Sonar, Whisper/GigaAM) + резервный Gemini."""

import base64
import json
import logging
import re
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel

import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# Телеметрия прогона (стоимость и модели для отчёта в Telegram админу)
_run_stats: dict[str, Any] = {"calls": 0, "cost_rub": 0.0, "models": [], "tokens_in": 0, "tokens_out": 0}
_gemini_client = None


def reset_run_stats():
    _run_stats.clear()
    _run_stats.update({"calls": 0, "cost_rub": 0.0, "models": [], "tokens_in": 0, "tokens_out": 0})


def get_run_stats() -> dict[str, Any]:
    unique_models = list(dict.fromkeys(_run_stats["models"]))
    return {
        "calls": _run_stats["calls"],
        "cost_rub": round(_run_stats["cost_rub"], 2),
        "models": unique_models,
        "tokens_in": _run_stats["tokens_in"],
        "tokens_out": _run_stats["tokens_out"],
    }


def _record_usage(model: str, usage: Optional[dict]):
    _run_stats["calls"] += 1
    _run_stats["models"].append(model)
    if not isinstance(usage, dict):
        return
    p_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    _run_stats["tokens_in"] += p_tok
    _run_stats["tokens_out"] += c_tok
    cost = usage.get("cost_rub") or usage.get("cost")
    if isinstance(cost, (int, float)):
        _run_stats["cost_rub"] += float(cost)


def has_polza() -> bool:
    return bool(config.POLZA_AI_API_KEY)


def has_gemini() -> bool:
    return bool(config.GEMINI_API_KEY)


def _polza_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {config.POLZA_AI_API_KEY}",
        "Content-Type": "application/json",
    }


def _clean_json_schema(schema: Any) -> Any:
    """Убирает лишний мета-шум title из Pydantic schema, чтобы экономить токены и избегать сбоев провайдеров."""
    if isinstance(schema, dict):
        return {k: _clean_json_schema(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_clean_json_schema(item) for item in schema]
    return schema


def _extract_json_object(raw_text: str) -> dict:
    """Надёжно извлекает JSON-объект из ответа модели (даже если обёрнут в ```json ... ```)."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Пустой ответ модели (нет JSON)")

    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fenced:
        return json.loads(fenced.group(1))

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start : end + 1])

    raise ValueError(f"Не удалось распарсить JSON из ответа: {text[:240]}")


def _call_polza_structured_once(
    *,
    model: str,
    system_instruction: str,
    user_prompt: str,
    schema_cls: type[BaseModel],
    max_tokens: int = 2400,
    reasoning_effort: Optional[str] = None,
) -> BaseModel:
    """Выполняет структурированный вызов на Polza.ai: 1) forced tool_choice -> 2) json_schema -> 3) plain JSON."""
    url = f"{config.POLZA_BASE_URL}/chat/completions"
    schema = _clean_json_schema(schema_cls.model_json_schema())
    tool_name = f"submit_{schema_cls.__name__.lower()}"

    base_messages = [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": user_prompt},
    ]

    # Не передаём temperature — модели Claude 5.6 и часть reasoning-моделей OpenAI не принимают его.
    def _post(payload: dict) -> dict:
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, headers=_polza_headers(), json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:350]}")
            return resp.json()

    # Стратегия 1: forced tool calling (у Anthropic и gpt-6.2-sol-pro на Polza.ai — сразу json_schema без 400/502)
    skip_tool_choice = model.startswith("anthropic/") or model == "openai/gpt-6.2-sol-pro"
    if not skip_tool_choice:
        try:
            payload = {
                "model": model,
                "messages": base_messages,
                "max_tokens": max_tokens,
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "description": f"Отправь строго структурированный результат по схеме {schema_cls.__name__}.",
                            "parameters": schema,
                        },
                    }
                ],
                "tool_choice": {"type": "function", "function": {"name": tool_name}},
            }
            data = _post(payload)
            _record_usage(model, data.get("usage"))
            msg = data["choices"][0]["message"]
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                args_raw = tool_calls[0]["function"]["arguments"]
                args_obj = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                return schema_cls.model_validate(args_obj)
            content = msg.get("content") or ""
            if content:
                return schema_cls.model_validate(_extract_json_object(content))
            raise ValueError("Ответ tool_choice не содержал ни tool_calls, ни content")
        except Exception as e_tool:
            logger.debug(f"[{model}] tool_choice не сработал ({e_tool}), пробую response_format json_schema...")

    # Стратегия 2: response_format json_schema
    try:
        payload = {
            "model": model,
            "messages": base_messages,
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": tool_name,
                    "strict": False,
                    "schema": schema,
                },
            },
        }
        data = _post(payload)
        _record_usage(model, data.get("usage"))
        content = data["choices"][0]["message"].get("content") or ""
        return schema_cls.model_validate(_extract_json_object(content))
    except Exception as e_fmt:
        logger.debug(f"[{model}] response_format не сработал ({e_fmt}), пробую чистый JSON-промпт...")

    # Стратегия 3: строгая JSON-инструкция в промпте + парсер
    json_hint = (
        f"\n\nВерни ТОЛЬКО валидный JSON-объект (без пояснений и без markdown) строго по этой схеме:\n"
        f"{json.dumps(schema, ensure_ascii=False)}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_prompt + json_hint},
        ],
        "max_tokens": max_tokens,
    }
    data = _post(payload)
    _record_usage(model, data.get("usage"))
    content = data["choices"][0]["message"].get("content") or ""
    return schema_cls.model_validate(_extract_json_object(content))


def _get_gemini_client():
    global _gemini_client
    if _gemini_client is None:
        from google import genai
        from google.genai import types

        if not config.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY не установлен.")
        _gemini_client = genai.Client(
            api_key=config.GEMINI_API_KEY,
            http_options=types.HttpOptions(
                timeout=35_000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
    return _gemini_client


def _call_gemini_structured(
    *,
    system_instruction: str,
    user_input: Any,
    schema_cls: type[BaseModel],
    thinking_level: str = "medium",
) -> BaseModel:
    """Резервный вызов напрямую в Google Gemini Interactions API."""
    client = _get_gemini_client()
    models_to_try = [config.GEMINI_MODEL]
    for fb in (config.GEMINI_FALLBACK_MODEL, getattr(config, "GEMINI_LITE_MODEL", "gemini-3.5-flash-lite")):
        if fb and fb not in models_to_try:
            models_to_try.append(fb)

    last_err = None
    for round_idx in range(2):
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
                _record_usage(f"gemini:{model_name}", None)
                return schema_cls.model_validate_json(interaction.output_text)
            except Exception as e:
                last_err = e
                logger.warning(f"Gemini {model_name} (раунд {round_idx + 1}) не ответила: {e}")
        if round_idx == 0:
            time.sleep(2)
    raise last_err


def structured_completion(
    *,
    role: str,
    system_instruction: str,
    user_prompt: str,
    schema_cls: type[BaseModel],
    models: Optional[list[str]] = None,
    max_tokens: int = 2400,
    reasoning_effort: Optional[str] = None,
    gemini_thinking: str = "medium",
) -> BaseModel:
    """Универсальный ролевой вызов: сначала цепочка моделей Polza.ai, затем резерв Gemini."""
    if has_polza():
        chain = models or [config.POLZA_WRITER_MODEL, *config.POLZA_WRITER_FALLBACKS]
        seen = set()
        dedup_chain = [m for m in chain if m and not (m in seen or seen.add(m))]

        last_err = None
        for model in dedup_chain:
            try:
                logger.info(f"[{role}] Вызов {model} (Polza.ai)...")
                return _call_polza_structured_once(
                    model=model,
                    system_instruction=system_instruction,
                    user_prompt=user_prompt,
                    schema_cls=schema_cls,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            except Exception as e:
                last_err = e
                logger.warning(f"[{role}] Модель {model} не справилась: {e}")

        if not has_gemini():
            raise RuntimeError(f"[{role}] Все модели Polza.ai недоступны: {last_err}")
        logger.warning(f"[{role}] Переключаюсь на резервный Gemini API...")

    if has_gemini():
        return _call_gemini_structured(
            system_instruction=system_instruction,
            user_input=user_prompt,
            schema_cls=schema_cls,
            thinking_level=gemini_thinking,
        )

    raise ValueError("Не задан ни POLZA_AI_API_KEY, ни GEMINI_API_KEY.")


def web_research(
    *,
    query: str,
    system_instruction: str = "",
    deep: bool = False,
    max_tokens: int = 1600,
) -> dict[str, Any]:
    """Живой веб-ресёрч через Perplexity Sonar на Polza.ai с возвратом прямых URL-источников (citations)."""
    if not has_polza() or not config.ENABLE_WEB_RESEARCH:
        return {"text": "", "citations": [], "model": ""}

    models_to_try = (
        [config.POLZA_DEEP_RESEARCH_MODEL, config.POLZA_RESEARCH_MODEL]
        if deep
        else [config.POLZA_RESEARCH_MODEL]
    )
    url = f"{config.POLZA_BASE_URL}/chat/completions"

    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    messages.append({"role": "user", "content": query})

    for model in dict.fromkeys(m for m in models_to_try if m):
        try:
            logger.info(f"[research] Веб-поиск через {model} (deep={deep})...")
            payload = {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
            }
            with httpx.Client(timeout=95.0) as client:
                resp = client.post(url, headers=_polza_headers(), json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:350]}")
                data = resp.json()

            _record_usage(model, data.get("usage"))
            msg = data["choices"][0]["message"]
            content = msg.get("content") or ""

            citations: list[str] = []
            for item in data.get("citations") or []:
                if isinstance(item, str) and item.startswith("http"):
                    citations.append(item)
                elif isinstance(item, dict) and str(item.get("url", "")).startswith("http"):
                    citations.append(item["url"])
            for ann in msg.get("annotations") or []:
                url_cit = ann.get("url_citation") if isinstance(ann, dict) else None
                if isinstance(url_cit, dict) and str(url_cit.get("url", "")).startswith("http"):
                    citations.append(url_cit["url"])
            # Подхватываем и прямые URL из текста, если провайдер не вернул отдельное поле citations
            for inline_url in re.findall(r"https?://[^\s\)\]>\"']+", content):
                cleaned = inline_url.rstrip(".,;:)")
                if cleaned not in citations:
                    citations.append(cleaned)

            return {"text": content, "citations": list(dict.fromkeys(citations)), "model": model}
        except Exception as e:
            logger.warning(f"[research] Ошибка {model}: {e}")

    return {"text": "", "citations": [], "model": ""}


def transcribe_audio(
    *,
    audio_bytes: bytes,
    mime_type: str = "audio/ogg",
    filename: str = "voice.ogg",
    vocab_prompt: str = (
        "LTV, Retention, Churn, CAC, NRR, ARPU, AOV, MRR, CRM, SaaS, DTC, "
        "онбординг, ретеншн, когортный анализ, отток, сиремка, промпт, воронка, повторные продажи."
    ),
) -> str:
    """Транскрибирует голосовую заметку: Whisper Large V3 -> GigaAM-v3 -> резервный Gemini audio."""
    if has_polza():
        stt_url = f"{config.POLZA_BASE_URL}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {config.POLZA_AI_API_KEY}"}
        attempts = [
            (config.POLZA_STT_MODEL, True),   # Whisper поддерживает language/prompt/response_format
            (config.POLZA_STT_FALLBACK, False),  # GigaAM-v3: только file + model
        ]
        for model, supports_extra in attempts:
            if not model:
                continue
            try:
                logger.info(f"[stt] Расшифровка голосового через {model}...")
                form_data = {"model": model}
                if supports_extra and "whisper" in model.lower():
                    form_data.update({"language": "ru", "prompt": vocab_prompt, "response_format": "json"})
                files = {"file": (filename, audio_bytes, mime_type)}
                with httpx.Client(timeout=75.0) as client:
                    resp = client.post(stt_url, headers=headers, data=form_data, files=files)
                    if resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                    ctype = resp.headers.get("content-type", "")
                    if "application/json" in ctype:
                        payload = resp.json()
                        transcript = (payload.get("text") or "").strip()
                    else:
                        transcript = resp.text.strip()
                if transcript:
                    _record_usage(model, None)
                    logger.info(f"[stt] Успешно расшифровано ({len(transcript)} симв.)")
                    return transcript
            except Exception as e:
                logger.warning(f"[stt] Ошибка {model}: {e}")

    # Резервный путь через нативный Gemini inline audio
    if has_gemini():
        logger.info("[stt] Переключаюсь на резервную расшифровку через Gemini audio...")
        client = _get_gemini_client()
        interaction = client.interactions.create(
            model=config.GEMINI_FALLBACK_MODEL or config.GEMINI_MODEL,
            system_instruction="Сделай точную дословную расшифровку русской голосовой заметки без комментариев от себя.",
            input=[
                {"type": "text", "text": "Расшифруй аудио дословно, сохранив термины (LTV, CRM, Retention, промпт)."},
                {
                    "type": "audio",
                    "data": base64.b64encode(audio_bytes).decode("utf-8"),
                    "mime_type": mime_type,
                },
            ],
        )
        _record_usage("gemini:stt", None)
        return (interaction.output_text or "").strip()

    raise RuntimeError("Не удалось расшифровать голосовое сообщение ни через Polza.ai, ни через Gemini.")
