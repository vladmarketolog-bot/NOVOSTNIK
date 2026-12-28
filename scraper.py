import json
import logging
import re
import urllib.parse
from itertools import zip_longest

import feedparser
import httpx
import requests
from bs4 import BeautifulSoup

import config
import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}
TIMEOUT = 15.0

try:
    from googlenewsdecoder import gnewsdecoder
except Exception as e:
    logger.debug(f"googlenewsdecoder library not used: {e}")
    gnewsdecoder = None

try:
    import trafilatura
except Exception:
    trafilatura = None

# Предварительный скоринг заголовков/аннотаций, чтобы глубокие LTV/Retention материалы шли первыми
LTV_HIGH_SIGNAL_RE = re.compile(
    r"\b(?:ltv|lifetime\s+value|retention|churn|nrr|net\s+revenue\s+retention|cohort|repeat\s+purchase|"
    r"cancel(?:lation)?\s+flow|involuntary\s+churn|win[- ]?back|paywall|trial\s+conversion|"
    r"unit\s+economics|payback|arpu|mrr|d30|d90|onboarding|lifecycle|loyalty|crm|pricing|benchmark|"
    r"case\s+study|reactivation|upsell|expansion\s+revenue|subscription)\b",
    flags=re.IGNORECASE,
)
NOISE_SIGNAL_RE = re.compile(
    r"\b(?:hiring|recruiter|interview|job\s+opening|mortgage|loan|teacher\s+retention|employee\s+retention|"
    r"staff\s+retention|gift\s+guide|holiday\s+gift|webinar|register\s+now|office\s+hours|event\s+recap|"
    r"city\s+tour|wrap\s+on\s+the)\b",
    flags=re.IGNORECASE,
)


def compute_ltv_priority(title: str, snippet: str = "", url: str = "") -> int:
    """Лёгкая эвристика приоритета статьи (не заменяет AI-отбор, а поднимает профильные кейсы в очереди)."""
    blob = f"{title} {snippet} {url}"
    hits = len(set(m.group(0).lower() for m in LTV_HIGH_SIGNAL_RE.finditer(blob)))
    penalties = len(set(m.group(0).lower() for m in NOISE_SIGNAL_RE.finditer(blob)))
    return hits * 10 - penalties * 25


def normalize_url(url: str) -> str:
    """Убирает UTM/рекламные параметры, чтобы не обрабатывать одну и ту же статью дважды."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
        if not parsed.scheme or not parsed.netloc:
            return url.strip()
        drop_prefixes = ("utm_", "fbclid", "gclid", "mc_", "ref", "oc")
        query_pairs = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
            if not k.lower().startswith(drop_prefixes)
        ]
        clean_path = parsed.path.rstrip("/") or "/"
        return urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc.lower(), clean_path, "", urllib.parse.urlencode(query_pairs), "")
        )
    except Exception:
        return url.strip()


def decode_google_news_url_native(source_url: str) -> str:
    """Нативно декодирует ссылку Google News через Google batchexecute API."""
    try:
        url_obj = urllib.parse.urlparse(source_url)
        path = url_obj.path.split("/")
        if len(path) < 2 or path[-2] not in ["articles", "read"]:
            return source_url
        base64_str = path[-1]

        r = requests.get(f"https://news.google.com/articles/{base64_str}", headers=HEADERS, timeout=10)
        soup = BeautifulSoup(r.text, "html.parser")
        elem = next((div for div in soup.find_all("div") if div.get("data-n-a-sg")), None)

        if not elem:
            r = requests.get(f"https://news.google.com/rss/articles/{base64_str}", headers=HEADERS, timeout=10)
            soup = BeautifulSoup(r.text, "html.parser")
            elem = next((div for div in soup.find_all("div") if div.get("data-n-a-sg")), None)

        if not elem or not elem.get("data-n-a-sg"):
            return source_url

        sig = elem.get("data-n-a-sg")
        ts = elem.get("data-n-a-ts")
        payload = [
            "Fbv4je",
            f'["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{base64_str}",{ts},"{sig}"]',
        ]
        post_headers = {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "User-Agent": HEADERS["User-Agent"],
        }
        resp = requests.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            headers=post_headers,
            data=f"f.req={urllib.parse.quote(json.dumps([[payload]]))}",
            timeout=10,
        )
        parts = resp.text.split("\n\n")
        if len(parts) > 1:
            parsed = json.loads(parts[1])[:-2]
            return json.loads(parsed[0][2])[1]
    except Exception as e:
        logger.warning(f"Ошибка при нативном декодировании Google News URL: {e}")
    return source_url


def resolve_url(url: str) -> str:
    """Разворачивает ссылку Google News или редирект до оригинального URL."""
    if "news.google.com" not in url:
        return normalize_url(url)

    decoded = decode_google_news_url_native(url)
    if decoded and "news.google.com" not in decoded:
        logger.info(f"Успешно декодирован Google News URL: {decoded}")
        return normalize_url(decoded)

    if gnewsdecoder:
        try:
            res = gnewsdecoder(url)
            if res.get("status"):
                decoded_url = res["decoded_url"]
                logger.info(f"Успешно декодирован Google News URL (библиотека): {decoded_url}")
                return normalize_url(decoded_url)
        except Exception as e:
            logger.warning(f"Не удалось декодировать Google News URL через библиотеку: {e}")

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=TIMEOUT) as client:
            resp = client.head(url)
            return normalize_url(str(resp.url))
    except Exception as e:
        logger.warning(f"Не удалось разрешить редирект для {url}: {e}")
        return normalize_url(url)


def _extract_markdown_bs4(html_text: str) -> str:
    """Извлекает статью с сохранением заголовков, списков, цитат и ТАБЛИЦ (где часто лежат LTV-бенчмарки)."""
    soup = BeautifulSoup(html_text, "html.parser")
    for element in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript", "svg"]):
        element.decompose()

    container = soup.find("article") or soup.find("main") or soup.body or soup
    blocks: list[str] = []

    for node in container.find_all(["h1", "h2", "h3", "p", "li", "blockquote", "table"]):
        # Пропускаем вложенные p/li внутри table, чтобы не дублировать текст
        if node.name != "table" and node.find_parent("table"):
            continue
        if node.name == "table":
            rows = []
            for tr in node.find_all("tr")[:30]:
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                cells = [c for c in cells if c]
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append("\n".join(rows))
            continue

        txt = node.get_text(" ", strip=True)
        if not txt:
            continue
        if node.name in ("h1", "h2", "h3"):
            blocks.append(f"## {txt}")
        elif node.name == "li" and len(txt.split()) >= 4:
            blocks.append(f"- {txt}")
        elif node.name == "blockquote" and len(txt.split()) >= 6:
            blocks.append(f"> {txt}")
        elif node.name == "p" and len(txt.split()) >= 7:
            blocks.append(txt)

    if blocks:
        return "\n\n".join(blocks)

    text = container.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines() if len(line.strip().split()) > 10]
    return "\n\n".join(lines[:60])


def fetch_article_text(url: str, rss_fallback: str = "") -> str:
    """Скачивает статью и извлекает чистый Markdown-текст с таблицами, списками и цифрами."""
    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=TIMEOUT) as client:
            response = client.get(url)
            if response.status_code not in (200, 202):
                logger.warning(f"Ошибка при загрузке статьи {url}: статус {response.status_code}")
                return rss_fallback
            html_text = response.text

        extracted = ""
        if trafilatura is not None:
            try:
                extracted = (
                    trafilatura.extract(
                        html_text,
                        include_tables=True,
                        include_formatting=True,
                        output_format="markdown",
                        favor_precision=False,
                    )
                    or ""
                ).strip()
            except Exception as e:
                logger.debug(f"trafilatura fallback на BS4 для {url}: {e}")

        if len(extracted.split()) < 140:
            bs4_text = _extract_markdown_bs4(html_text)
            if len(bs4_text.split()) > len(extracted.split()):
                extracted = bs4_text

        if len(extracted.split()) < 100 and rss_fallback and len(rss_fallback.split()) > len(extracted.split()):
            return rss_fallback
        return extracted
    except Exception as e:
        logger.error(f"Ошибка при получении текста статьи {url}: {e}")
        return rss_fallback


def _extract_rss_snippet(entry) -> str:
    raw = ""
    if getattr(entry, "content", None):
        try:
            raw = entry.content[0].get("value", "")
        except Exception:
            raw = ""
    if not raw:
        raw = getattr(entry, "summary", "") or getattr(entry, "description", "") or ""
    if not raw:
        return ""
    if "<" in raw and ">" in raw:
        return _extract_markdown_bs4(raw)
    return raw.strip()


def get_articles_from_rss(feed_url: str, source_name: str, max_entries: int = 8) -> list:
    """Парсит RSS/Atom-ленту, сортирует по LTV/Retention релевантности и возвращает новые статьи."""
    logger.info(f"Парсинг RSS ленты: {feed_url} ({source_name})")
    articles = []
    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=TIMEOUT) as client:
            resp = client.get(feed_url)
            if resp.status_code != 200:
                logger.warning(f"Не удалось получить RSS-ленту {feed_url}: статус {resp.status_code}")
                return []
            xml_data = resp.content

        feed = feedparser.parse(xml_data)
        for entry in feed.entries[:max_entries]:
            url = getattr(entry, "link", None)
            if not url:
                continue

            resolved_url = resolve_url(url)
            if db.is_url_processed(resolved_url):
                continue

            title = getattr(entry, "title", "No Title")
            published_at = getattr(entry, "published", getattr(entry, "updated", ""))
            snippet = _extract_rss_snippet(entry)
            priority = compute_ltv_priority(title, snippet[:600], resolved_url)

            # Отсеиваем очевидный шум вроде «gift guide» или «recruiter interview» ещё до LLM
            if priority < 0:
                logger.debug(f"Пропущен очевидный нецелевой заголовок ({priority}): {title}")
                continue

            articles.append(
                {
                    "title": title,
                    "url": resolved_url,
                    "source": source_name,
                    "published_at": published_at,
                    "snippet": snippet,
                    "ltv_priority": priority,
                }
            )

        articles.sort(key=lambda a: a.get("ltv_priority", 0), reverse=True)
    except Exception as e:
        logger.error(f"Ошибка при парсинге RSS {feed_url}: {e}")
    return articles


def get_google_news_articles() -> list:
    """Собирает статьи из Google News по LTV/Retention запросам за последние 14 дней."""
    buckets = []
    for keyword in config.SEARCH_KEYWORDS:
        encoded_keyword = urllib.parse.quote(keyword)
        google_rss_url = f"https://news.google.com/rss/search?q={encoded_keyword}+when:14d&hl=en-US&gl=US&ceid=US:en"
        logger.info(f"Поиск в Google News по запросу: '{keyword}'")
        buckets.append(get_articles_from_rss(google_rss_url, "Google News Search", max_entries=6))

    interleaved = []
    seen = set()
    for group in zip_longest(*buckets):
        for art in group:
            if art and art["url"] not in seen:
                seen.add(art["url"])
                interleaved.append(art)
    return interleaved


def get_all_new_articles(extra_articles: list | None = None) -> list:
    """Собирает статьи из RSS, Google News и Perplexity discovery, перемешивая round-robin с приоритетом LTV."""
    source_buckets = []

    if extra_articles:
        clean_extra = []
        for art in extra_articles:
            url = normalize_url(art.get("url", ""))
            if not url or db.is_url_processed(url):
                continue
            art = dict(art)
            art["url"] = url
            art["ltv_priority"] = compute_ltv_priority(art.get("title", ""), art.get("snippet", ""), url) + 15
            clean_extra.append(art)
        if clean_extra:
            clean_extra.sort(key=lambda a: a.get("ltv_priority", 0), reverse=True)
            source_buckets.append(clean_extra)

    for feed_url in config.RSS_FEEDS:
        domain = urllib.parse.urlparse(feed_url).netloc.replace("www.", "")
        bucket = get_articles_from_rss(feed_url, domain, max_entries=6)
        if bucket:
            source_buckets.append(bucket)

    gnews_articles = get_google_news_articles()
    if gnews_articles:
        source_buckets.append(gnews_articles[::2])
        if gnews_articles[1::2]:
            source_buckets.append(gnews_articles[1::2])

    unique_articles = []
    seen_urls = set()
    for group in zip_longest(*source_buckets):
        for article in group:
            if article and article["url"] not in seen_urls:
                seen_urls.add(article["url"])
                unique_articles.append(article)

    logger.info(f"Всего найдено {len(unique_articles)} новых LTV/Retention статей (round-robin с приоритизацией).")
    return unique_articles
