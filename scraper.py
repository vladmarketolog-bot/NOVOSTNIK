import json
import logging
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
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
    )
}
TIMEOUT = 15.0

try:
    from googlenewsdecoder import gnewsdecoder
except Exception as e:
    logger.debug(f"googlenewsdecoder library not used: {e}")
    gnewsdecoder = None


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
        return url

    decoded = decode_google_news_url_native(url)
    if decoded and "news.google.com" not in decoded:
        logger.info(f"Успешно декодирован Google News URL: {decoded}")
        return decoded

    if gnewsdecoder:
        try:
            res = gnewsdecoder(url)
            if res.get("status"):
                decoded_url = res["decoded_url"]
                logger.info(f"Успешно декодирован Google News URL (библиотека): {decoded_url}")
                return decoded_url
        except Exception as e:
            logger.warning(f"Не удалось декодировать Google News URL через библиотеку: {e}")

    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=TIMEOUT) as client:
            resp = client.head(url)
            return str(resp.url)
    except Exception as e:
        logger.warning(f"Не удалось разрешить редирект для {url}: {e}")
        return url


def fetch_article_text(url: str) -> str:
    """Скачивает веб-страницу и извлекает очищенный текст статьи."""
    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=TIMEOUT) as client:
            response = client.get(url)
            if response.status_code not in (200, 202):
                logger.warning(f"Ошибка при загрузке статьи {url}: статус {response.status_code}")
                return ""

            soup = BeautifulSoup(response.text, "html.parser")
            for element in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript"]):
                element.decompose()

            # Предпочитаем <article> или <main>, если они содержат основной текст
            container = soup.find("article") or soup.find("main") or soup
            paragraphs = container.find_all("p")
            good_paragraphs = [
                p.get_text(" ", strip=True)
                for p in paragraphs
                if len(p.get_text(" ", strip=True).split()) > 10
            ]

            if not good_paragraphs:
                paragraphs = soup.find_all("p")
                good_paragraphs = [
                    p.get_text(" ", strip=True)
                    for p in paragraphs
                    if len(p.get_text(" ", strip=True).split()) > 10
                ]

            if not good_paragraphs:
                text = container.get_text(separator="\n")
                lines = [line.strip() for line in text.splitlines() if len(line.strip().split()) > 10]
                return "\n\n".join(lines[:40])

            return "\n\n".join(good_paragraphs)
    except Exception as e:
        logger.error(f"Ошибка при получении текста статьи {url}: {e}")
        return ""


def get_articles_from_rss(feed_url: str, source_name: str, max_entries: int = 5) -> list:
    """Парсит RSS/Atom-ленту и возвращает список новых необработанных статей."""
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

            articles.append(
                {
                    "title": title,
                    "url": resolved_url,
                    "source": source_name,
                    "published_at": published_at,
                }
            )
    except Exception as e:
        logger.error(f"Ошибка при парсинге RSS {feed_url}: {e}")
    return articles


def get_google_news_articles() -> list:
    """Собирает статьи из Google News по ключевым словам за последние 7 дней."""
    buckets = []
    for keyword in config.SEARCH_KEYWORDS:
        encoded_keyword = urllib.parse.quote(keyword)
        google_rss_url = f"https://news.google.com/rss/search?q={encoded_keyword}+when:7d&hl=en-US&gl=US&ceid=US:en"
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


def get_all_new_articles() -> list:
    """Собирает новые статьи и перемешивает их round-robin по источникам,
    чтобы ни один RSS-фид не монополизировал очередь."""
    source_buckets = []

    for feed_url in config.RSS_FEEDS:
        domain = urllib.parse.urlparse(feed_url).netloc.replace("www.", "")
        bucket = get_articles_from_rss(feed_url, domain, max_entries=4)
        if bucket:
            source_buckets.append(bucket)

    gnews_articles = get_google_news_articles()
    if gnews_articles:
        # Делим Google News на под-бакеты, чтобы они чередовались с RSS равномерно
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

    logger.info(f"Всего найдено {len(unique_articles)} новых (необработанных) статей (round-robin).")
    return unique_articles
