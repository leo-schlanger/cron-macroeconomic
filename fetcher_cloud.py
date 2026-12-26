"""
Fetcher de RSS - Versão Cloud com deduplicação.
"""
import feedparser
import requests
from datetime import datetime, timezone, timedelta
from typing import Optional
import time
from dateutil import parser as date_parser

from database_supabase import (
    get_active_sources, get_keywords, insert_news, update_source_fetch, get_connection
)
from deduplication import (
    DedupIndex, get_recent_titles_for_dedup,
)
from utils import retry, request_limiter, logger, Timer, RetryError
from html_parser import canonicalize_url, prepare_text_fields

REQUEST_TIMEOUT = 15
USER_AGENT = "MacroNewsCron/1.0"
MAX_RETRIES = 3
MAX_NEWS_AGE_HOURS = 72  # Ignorar notícias com mais de 72h

# Peso por categoria de fonte (multiplicador do priority_score)
SOURCE_CATEGORY_WEIGHT = {
    "central_banks": 2.0,       # Fontes oficiais de bancos centrais
    "data_statistics": 1.8,     # Dados econômicos oficiais
    "macro_global": 1.5,        # Tier-1: Bloomberg, WSJ, FT, Reuters
    "research_think_tanks": 1.3, # BIS, NBER, Bruegel, OECD
    "commodities": 1.2,         # Petróleo, metais, mineração
    "forex_rates": 1.2,         # Câmbio
    "supply_chain": 1.1,        # Logística
    "crypto": 1.0,              # Cripto
    "europe": 1.0,              # Regional
    "asia": 1.0,
    "middle_east": 1.0,
    "africa": 1.0,
    "latin_america": 1.0,
    "oceania": 1.0,
}

# Índice de dedup da corrida (hashes já calculados).
_dedup_index: Optional[DedupIndex] = None
_cache_time = None
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def get_recent_titles_cached(conn=None) -> DedupIndex:
    """Índice das últimas 24h, refeito no máximo a cada 5 minutos."""
    global _dedup_index, _cache_time

    now = datetime.now()

    if _dedup_index is None or _cache_time is None or \
       (now - _cache_time).total_seconds() > 300:
        own_conn = conn is None
        if own_conn:
            conn = get_connection()
        try:
            rows = get_recent_titles_for_dedup(conn, hours=24)
        finally:
            if own_conn:
                conn.close()
        _dedup_index = DedupIndex(rows)
        _cache_time = now
        logger.info(f"[Dedup] Cache atualizado: {len(_dedup_index)} títulos")

    return _dedup_index


def add_to_cache(news_id: int, title: str, description: str, link: str = ""):
    """Adiciona notícia ao índice local para o resto da corrida."""
    if _dedup_index is not None:
        _dedup_index.add({
            'id': news_id,
            'title': title,
            'description': description,
            'link': link,
        })


def calculate_priority(title: str, description: str, positive_keywords: list = None,
                       negative_keywords: list = None) -> tuple:
    """Pre-filter score (see scoring.py). The keyword lists from the DB are no
    longer used: they matched substrings ("sec" in "section", "ban" in "bank")
    and missed oil, yields, FX and all Brazil terms. Never negative: nothing is
    discarded at fetch time any more, the LLM triage decides."""
    from scoring import score_headline
    return score_headline(title, description)


def parse_date(date_str: str) -> Optional[datetime]:
    """Data do RSS sempre em UTC. Misturar naive e aware rebenta o sort do feed."""
    if not date_str:
        return None
    try:
        parsed = date_parser.parse(date_str)
    except (ValueError, TypeError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def entry_sort_key(entry) -> datetime:
    published = parse_date(entry.get("published") or entry.get("pubDate") or entry.get("updated"))
    return published or _EPOCH


@retry(
    max_attempts=MAX_RETRIES,
    delay=1.0,
    backoff=2.0,
    exceptions=(requests.exceptions.RequestException, requests.exceptions.Timeout)
)
def fetch_feed(url: str):
    """Faz o fetch de um feed RSS com retry automático."""
    request_limiter.wait()
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    return feed if feed.entries or not feed.bozo else None




def process_feed(source: dict, positive_kw: list, negative_kw: list, conn=None) -> dict:
    with Timer(f"fetch {source['name']}") as timer:
        stats = {
            "source_id": source["id"],
            "source_name": source["name"],
            "success": False,
            "news_count": 0,
            "new_count": 0,
            "skipped_count": 0,
            "duplicate_count": 0,
            "error": None
        }

        try:
            feed = fetch_feed(source["url"])
            if not feed:
                raise Exception("Feed vazio")

            stats["news_count"] = len(feed.entries)
            stats["stale_count"] = 0

            feed.entries.sort(key=entry_sort_key, reverse=True)

            # Cutoff de freshness: ignorar notícias muito antigas
            freshness_cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=MAX_NEWS_AGE_HOURS)

            # Carregar títulos recentes para deduplicação
            recent = get_recent_titles_cached(conn=conn)

            for entry in feed.entries:
                link = canonicalize_url(entry.get("link", ""))
                raw_content = ""
                if entry.get("content"):
                    raw_content = entry["content"][0].get("value", "")
                fields = prepare_text_fields(
                    entry.get("title", ""),
                    entry.get("summary", "") or entry.get("description", ""),
                    raw_content,
                    entry.get("author", ""),
                )
                title = fields["title"]
                description = fields["description"]
                content = fields["content"]
                if not title or not link:
                    continue

                duplicate_id = recent.duplicate_of(title, description, link, threshold=0.6)
                if duplicate_id:
                    stats["duplicate_count"] += 1
                    continue

                published = parse_date(
                    entry.get("published") or entry.get("pubDate") or entry.get("updated")
                )

                # Filtrar notícias antigas (freshness check)
                if published:
                    pub_aware = published if published.tzinfo else published.replace(tzinfo=timezone.utc)
                    if pub_aware < freshness_cutoff:
                        stats["stale_count"] += 1
                        continue

                score, matched = calculate_priority(title, description)

                # Aplicar peso da categoria da fonte
                source_weight = SOURCE_CATEGORY_WEIGHT.get(source.get("category", ""), 1.0)
                weighted_score = round(score * source_weight, 2)

                news_id = insert_news(
                    source_id=source["id"],
                    title=title,
                    link=link,
                    description=description,
                    content=content,
                    author=fields["author"],
                    published_at=published,
                    priority_score=weighted_score,
                    matched_keywords=matched,
                    conn=conn,
                )

                if news_id:
                    stats["new_count"] += 1
                    # Adicionar ao cache para evitar duplicatas no mesmo batch
                    add_to_cache(news_id, title, description, link)

            stats["success"] = True

        except RetryError as e:
            stats["error"] = f"Falhou após {MAX_RETRIES} tentativas: {e.last_exception}"
            logger.warning(f"Feed {source['name']}: {stats['error']}")
        except Exception as e:
            stats["error"] = str(e)
            logger.warning(f"Feed {source['name']}: {stats['error']}")

        update_source_fetch(
            source_id=source["id"],
            success=stats["success"],
            news_count=stats["new_count"],
            error_message=stats["error"],
            duration_ms=timer.elapsed_ms,
            conn=conn,
        )

        return stats


def fetch_all_sources(category: str = None) -> list:
    global _dedup_index, _cache_time
    # Reset cache no início
    _dedup_index = None
    _cache_time = None

    # Uma única conexão persistente para todo o run — evita centenas de
    # handshakes TCP+TLS contra o Supabase, que era o gargalo principal.
    conn = get_connection()

    try:
        sources = get_active_sources(conn=conn)
        if category:
            sources = [s for s in sources if s["category"] == category]

        positive_kw, negative_kw = get_keywords(conn=conn)
        results = []

        total_duplicates = 0

        for i, source in enumerate(sources, 1):
            logger.info(f"[{i}/{len(sources)}] {source['name']}...")

            try:
                result = process_feed(source, positive_kw, negative_kw, conn=conn)
            except Exception as e:
                # Se a conexão morreu no meio do run, reconectar uma vez e seguir.
                logger.warning(f"Erro processando {source['name']}: {e}. Reconectando ao DB...")
                try:
                    conn.close()
                except Exception:
                    pass
                conn = get_connection()
                # Invalidar cache de dedup para recarregar com a nova conexão
                _dedup_index = None
                _cache_time = None
                result = process_feed(source, positive_kw, negative_kw, conn=conn)

            status = "OK" if result["success"] else "ERRO"
            dup_info = f", {result['duplicate_count']} dup" if result['duplicate_count'] > 0 else ""
            stale_info = f", {result.get('stale_count', 0)} antigas" if result.get('stale_count', 0) > 0 else ""
            logger.info(f"  {status} ({result['new_count']} novas{dup_info}{stale_info})")

            total_duplicates += result['duplicate_count']
            results.append(result)

        if total_duplicates > 0:
            logger.info(f"[Dedup] Total de duplicatas ignoradas: {total_duplicates}")

        return results
    finally:
        try:
            conn.close()
        except Exception:
            pass


def get_fetch_summary(results: list) -> dict:
    return {
        "total_sources": len(results),
        "successful": sum(1 for r in results if r["success"]),
        "failed": sum(1 for r in results if not r["success"]),
        "total_news": sum(r["news_count"] for r in results),
        "new_news": sum(r["new_count"] for r in results),
        "skipped": sum(r["skipped_count"] for r in results),
        "stale": sum(r.get("stale_count", 0) for r in results),
        "duplicates": sum(r.get("duplicate_count", 0) for r in results),
        "errors": [{"source": r["source_name"], "error": r["error"]} for r in results if r["error"]]
    }
