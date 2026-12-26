import feedparser
import requests
from datetime import datetime
from typing import Optional
import time
from dateutil import parser as date_parser

from database import (
    get_active_sources, get_keywords, insert_news,
    update_source_fetch, get_connection
)
from utils import retry, request_limiter, logger, Timer, RetryError
from html_parser import canonicalize_url, prepare_text_fields


# Configurações
REQUEST_TIMEOUT = 30
USER_AGENT = "MacroNewsCron/1.0 (News Aggregator)"
MAX_RETRIES = 3


def calculate_priority(title: str, description: str, positive_keywords: list,
                       negative_keywords: list) -> tuple[float, list]:
    """
    Calcula a prioridade de uma notícia baseado nas keywords.
    Retorna (score, lista de keywords encontradas)
    """
    text = f"{title} {description}".lower()

    # Verificar keywords negativas primeiro
    for kw in negative_keywords:
        if kw in text:
            return -1.0, []  # Score negativo = ignorar

    # Calcular score baseado em keywords positivas
    matched = []
    score = 0.0

    for kw in positive_keywords:
        if kw in text:
            matched.append(kw)
            # Peso maior para keywords no título
            if kw in title.lower():
                score += 2.0
            else:
                score += 1.0

    return score, matched


def parse_date(date_str: str) -> Optional[datetime]:
    """Tenta parsear uma data de várias formas."""
    if not date_str:
        return None

    try:
        return date_parser.parse(date_str)
    except (ValueError, TypeError, OverflowError):
        return None


@retry(
    max_attempts=MAX_RETRIES,
    delay=1.0,
    backoff=2.0,
    exceptions=(requests.exceptions.RequestException, requests.exceptions.Timeout)
)
def fetch_feed(url: str) -> Optional[feedparser.FeedParserDict]:
    """Faz o fetch de um feed RSS com retry automático."""
    # Rate limiting
    request_limiter.wait()

    headers = {"User-Agent": USER_AGENT}
    response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()

    feed = feedparser.parse(response.content)

    if feed.bozo and not feed.entries:
        return None

    return feed




def process_feed(source: dict, positive_keywords: list, negative_keywords: list) -> dict:
    """
    Processa um feed RSS e salva as notícias no banco.
    Retorna estatísticas do processamento.
    """
    with Timer(f"fetch {source['name']}") as timer:
        stats = {
            "source_id": source["id"],
            "source_name": source["name"],
            "success": False,
            "news_count": 0,
            "new_count": 0,
            "skipped_count": 0,
            "error": None
        }

        try:
            feed = fetch_feed(source["url"])

            if not feed:
                raise Exception("Feed vazio ou inválido")

            stats["news_count"] = len(feed.entries)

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
                author = fields["author"]

                if not title or not link:
                    continue

                published = parse_date(
                    entry.get("published", "") or
                    entry.get("pubDate", "") or
                    entry.get("updated", "")
                )

                # Calcular prioridade
                score, matched = calculate_priority(
                    title, description, positive_keywords, negative_keywords
                )

                # Ignorar notícias com score negativo
                if score < 0:
                    stats["skipped_count"] += 1
                    continue

                # Inserir no banco
                news_id = insert_news(
                    source_id=source["id"],
                    title=title,
                    link=link,
                    description=description,
                    content=content,
                    author=author,
                    published_at=published,
                    priority_score=score,
                    matched_keywords=matched
                )

                if news_id:
                    stats["new_count"] += 1

            stats["success"] = True

        except RetryError as e:
            stats["error"] = f"Falhou após {MAX_RETRIES} tentativas: {e.last_exception}"
            logger.warning(f"Feed {source['name']}: {stats['error']}")
        except Exception as e:
            stats["error"] = str(e)
            logger.warning(f"Feed {source['name']}: {stats['error']}")

        # Atualizar estatísticas da fonte
        update_source_fetch(
            source_id=source["id"],
            success=stats["success"],
            news_count=stats["new_count"],
            error_message=stats["error"],
            duration_ms=timer.elapsed_ms
        )

        return stats


def fetch_all_sources(category: str = None) -> list:
    """
    Processa todas as fontes ativas.
    Opcionalmente filtra por categoria.
    """
    sources = get_active_sources()

    if category:
        sources = [s for s in sources if s["category"] == category]

    positive_kw, negative_kw = get_keywords()

    results = []
    for source in sources:
        result = process_feed(source, positive_kw, negative_kw)
        results.append(result)

    return results


def get_fetch_summary(results: list) -> dict:
    """Gera um resumo dos resultados do fetch."""
    summary = {
        "total_sources": len(results),
        "successful": sum(1 for r in results if r["success"]),
        "failed": sum(1 for r in results if not r["success"]),
        "total_news": sum(r["news_count"] for r in results),
        "new_news": sum(r["new_count"] for r in results),
        "skipped": sum(r["skipped_count"] for r in results),
        "errors": [
            {"source": r["source_name"], "error": r["error"]}
            for r in results if r["error"]
        ]
    }
    return summary


if __name__ == "__main__":
    from rich.console import Console
    from rich.table import Table

    console = Console()

    console.print("\n[bold blue]Iniciando fetch de todas as fontes...[/bold blue]\n")

    results = fetch_all_sources()
    summary = get_fetch_summary(results)

    # Tabela de resultados
    table = Table(title="Resultados do Fetch")
    table.add_column("Fonte", style="cyan")
    table.add_column("Status", style="green")
    table.add_column("Total", justify="right")
    table.add_column("Novas", justify="right", style="yellow")
    table.add_column("Ignoradas", justify="right", style="dim")

    for r in results:
        status = "[green]OK[/green]" if r["success"] else f"[red]ERRO[/red]"
        table.add_row(
            r["source_name"][:40],
            status,
            str(r["news_count"]),
            str(r["new_count"]),
            str(r["skipped_count"])
        )

    console.print(table)

    # Resumo
    console.print(f"\n[bold]Resumo:[/bold]")
    console.print(f"  Fontes processadas: {summary['total_sources']}")
    console.print(f"  [green]Sucesso: {summary['successful']}[/green]")
    console.print(f"  [red]Falhas: {summary['failed']}[/red]")
    console.print(f"  Notícias encontradas: {summary['total_news']}")
    console.print(f"  [yellow]Novas notícias salvas: {summary['new_news']}[/yellow]")
    console.print(f"  Ignoradas (filtro): {summary['skipped']}")

    if summary["errors"]:
        console.print(f"\n[bold red]Erros:[/bold red]")
        for err in summary["errors"][:10]:  # Mostrar até 10 erros
            console.print(f"  {err['source']}: {err['error'][:60]}")
