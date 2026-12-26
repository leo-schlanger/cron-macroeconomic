"""
Módulo de parsing HTML robusto usando BeautifulSoup.
Substitui parsing baseado em regex por soluções mais confiáveis.

Limpeza alinhada ao que agregadores de notícia fazem antes de guardar
(Media Cloud, pipelines de RSS): tirar script/estilo, boilerplate de feed
e parâmetros de tracking no URL. Não baixa a página inteira — o cron só
vê o item RSS, então readability/trafilatura não entram aqui.
"""
from html import unescape
from typing import Optional, List
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import re

try:
    from bs4 import BeautifulSoup
    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False

# Caps applied at ingest. The curator only reads ~4k chars of body.
TITLE_MAX = 400
DESCRIPTION_MAX = 2000
CONTENT_MAX = 8000
AUTHOR_MAX = 200

_NOISE_TAGS = ("script", "style", "noscript", "iframe", "svg", "form")
_INVISIBLE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
# RSS footers that are not the story. Kept narrow so real sentences survive.
_BOILERPLATE = (
    re.compile(r"\bthe post .+ appeared first on .+$", re.I),
    re.compile(r"\(appeared first on [^)]+\)", re.I),
    re.compile(r"\bcontinue reading(\s+.*)?$", re.I),
    re.compile(r"\bread more(\s+at\b.*)?$", re.I),
    re.compile(r"\bclick here to (read|subscribe|share).*$", re.I),
    re.compile(r"\bsubscribe to (our|the) .+$", re.I),
    re.compile(r"\bsign up for (our|the) .+$", re.I),
    re.compile(r"\bshare this (article|story|post)\b.*$", re.I),
    re.compile(r"\[…\]|\[\.\.\.\]"),
)
# Query keys that never identify the article (Media Cloud / Reuters RSS).
_DROP_QUERY = re.compile(
    r"^(utm_|mc_|fbclid$|gclid$|gbraid$|wbraid$|yclid$|igshid$|_ga$|"
    r"ref$|ref_src$|soc_src$|cmpid$|si$|feedtype$|feedname$)",
    re.I,
)


def _is_valid_image_url(url: str) -> bool:
    """Valida que URL de imagem é segura (http/https)."""
    if not url:
        return False
    return url.startswith(('http://', 'https://', '//'))


def _drop_noise(soup) -> None:
    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()


def strip_boilerplate(text: str) -> str:
    """Remove rodapés típicos de RSS. Não mexe no miolo da notícia."""
    if not text:
        return ""
    for rx in _BOILERPLATE:
        text = rx.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_html(text: str) -> str:
    """
    Remove tags HTML, script/style e boilerplate de feed.

    Args:
        text: Texto com possíveis tags HTML

    Returns:
        Texto limpo sem HTML
    """
    if not text:
        return ""

    if HAS_BS4:
        soup = BeautifulSoup(text, "html.parser")
        _drop_noise(soup)
        clean = soup.get_text(separator=" ")
    else:
        clean = re.sub(
            r"<(script|style|noscript)\b[^>]*>.*?</\1>",
            " ",
            text,
            flags=re.I | re.S,
        )
        clean = re.sub(r"<[^>]+>", " ", clean)
        clean = unescape(clean)

    clean = _INVISIBLE.sub("", clean).replace("\xa0", " ")
    clean = re.sub(r"\s+", " ", clean).strip()
    return strip_boilerplate(clean)


def clip_text(text: str, limit: int) -> str:
    """Corta no último espaço antes do limite. Sem reticências (não vão para o hash)."""
    text = text or ""
    if not limit or len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return (cut or text[:limit]).rstrip()


def prepare_text_fields(title: str, description: str = "", content: str = "",
                        author: str = "") -> dict:
    """Limpa e limita os campos que entram na tabela news."""
    return {
        "title": clip_text(clean_html(title), TITLE_MAX),
        "description": clip_text(clean_html(description), DESCRIPTION_MAX),
        "content": clip_text(clean_html(content), CONTENT_MAX),
        "author": clip_text(clean_html(author), AUTHOR_MAX),
    }


def canonicalize_url(url: str) -> str:
    """URL estável para dedup e UNIQUE(link).

    Minúsculas no host, sem fragmento, sem www, sem query de tracking
    (utm_*, fbclid, feedType/feedName da Reuters). O path fica como veio:
    alguns sites distinguem maiúsculas. Query que identifica o artigo fica.
    """
    if not url:
        return ""
    raw = url.strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return raw
    host = parts.hostname.lower() if parts.hostname else parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not _DROP_QUERY.match(k)]
    query.sort()
    path = parts.path or ""
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query), ""))


def extract_og_image(html: str) -> Optional[str]:
    """
    Extrai URL da imagem Open Graph de uma página HTML.

    Args:
        html: Conteúdo HTML da página

    Returns:
        URL da imagem ou None
    """
    if not html:
        return None

    if HAS_BS4:
        soup = BeautifulSoup(html, 'html.parser')

        # Tentar og:image primeiro
        og_tag = soup.find('meta', property='og:image')
        if og_tag and og_tag.get('content') and _is_valid_image_url(og_tag['content']):
            return og_tag['content']

        # Fallback para twitter:image
        twitter_tag = soup.find('meta', attrs={'name': 'twitter:image'})
        if twitter_tag and twitter_tag.get('content') and _is_valid_image_url(twitter_tag['content']):
            return twitter_tag['content']

        # Tentar variações (alguns sites usam name em vez de property)
        og_tag_alt = soup.find('meta', attrs={'name': 'og:image'})
        if og_tag_alt and og_tag_alt.get('content') and _is_valid_image_url(og_tag_alt['content']):
            return og_tag_alt['content']
    else:
        # Fallback regex
        patterns = [
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
        ]

        for pattern in patterns:
            match = re.search(pattern, html, re.IGNORECASE)
            if match and _is_valid_image_url(match.group(1)):
                return match.group(1)

    return None


def extract_first_image(html: str) -> Optional[str]:
    """
    Extrai URL da primeira imagem encontrada no HTML.

    Args:
        html: Conteúdo HTML

    Returns:
        URL da imagem ou None
    """
    if not html:
        return None

    if HAS_BS4:
        soup = BeautifulSoup(html, 'html.parser')
        img_tag = soup.find('img', src=True)
        if img_tag and _is_valid_image_url(img_tag['src']):
            return img_tag['src']
    else:
        # Fallback regex
        match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
        if match and _is_valid_image_url(match.group(1)):
            return match.group(1)

    return None


def extract_image_from_content(content: str, page_html: str = None) -> Optional[str]:
    """
    Extrai a melhor imagem disponível do conteúdo ou página.

    Ordem de prioridade:
    1. og:image da página
    2. twitter:image da página
    3. Primeira imagem no conteúdo

    Args:
        content: Conteúdo do artigo (pode conter HTML)
        page_html: HTML completo da página (opcional)

    Returns:
        URL da melhor imagem encontrada ou None
    """
    # Tentar extrair de meta tags primeiro (maior qualidade)
    if page_html:
        og_image = extract_og_image(page_html)
        if og_image:
            return og_image

    # Fallback para imagem no conteúdo
    if content:
        return extract_first_image(content)

    return None


def extract_text_content(html: str, max_length: int = None) -> str:
    """
    Extrai conteúdo textual principal de HTML.

    Args:
        html: Conteúdo HTML
        max_length: Tamanho máximo do texto (opcional)

    Returns:
        Texto extraído
    """
    text = clean_html(html)

    if max_length and len(text) > max_length:
        # Cortar no último espaço antes do limite
        text = text[:max_length].rsplit(' ', 1)[0] + '...'

    return text


def extract_links(html: str) -> List[dict]:
    """
    Extrai todos os links de um HTML.

    Args:
        html: Conteúdo HTML

    Returns:
        Lista de dicts com 'href' e 'text'
    """
    links = []

    if not html:
        return links

    if HAS_BS4:
        soup = BeautifulSoup(html, 'html.parser')
        for a_tag in soup.find_all('a', href=True):
            links.append({
                'href': a_tag['href'],
                'text': a_tag.get_text(strip=True)
            })
    else:
        # Fallback regex (básico)
        pattern = r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>([^<]*)</a>'
        for match in re.finditer(pattern, html, re.IGNORECASE):
            links.append({
                'href': match.group(1),
                'text': match.group(2).strip()
            })

    return links


# ============================================================
# TESTES
# ============================================================

if __name__ == "__main__":
    print(f"BeautifulSoup disponível: {HAS_BS4}\n")

    # Teste clean_html
    html_test = """
    <div class="article">
        <h1>Título do Artigo</h1>
        <p>Este é um <strong>parágrafo</strong> com <a href="#">link</a>.</p>
        <script>alert('malicious');</script>
    </div>
    """
    print("=== Teste clean_html ===")
    print(f"Input: {html_test[:50]}...")
    print(f"Output: {clean_html(html_test)}")
    print()

    # Teste extract_og_image
    page_html = """
    <html>
    <head>
        <meta property="og:image" content="https://example.com/image.jpg">
        <meta name="twitter:image" content="https://example.com/twitter.jpg">
    </head>
    </html>
    """
    print("=== Teste extract_og_image ===")
    print(f"og:image: {extract_og_image(page_html)}")
    print()

    # Teste extract_first_image
    content = '<p>Texto <img src="https://cdn.example.com/photo.png" alt="foto"> mais texto</p>'
    print("=== Teste extract_first_image ===")
    print(f"Imagem: {extract_first_image(content)}")
    print()

    # Teste extract_links
    links_html = '<a href="https://google.com">Google</a> e <a href="https://github.com">GitHub</a>'
    print("=== Teste extract_links ===")
    print(f"Links: {extract_links(links_html)}")
