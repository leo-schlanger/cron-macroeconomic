"""
Deduplicação sem IA.

Cascata usada por agregadores (Media Cloud, GetNewsAPI) e adaptada ao
tamanho deste cron (centenas de manchetes, não milhões):

1. URL canónico (tracking fora) — duplicata exacta de link.
2. Hash do título normalizado — mesma manchete, outra pontuação ou sufixo
   de veículo (" - Reuters").
3. Jaccard só se os números da manchete não discordam. 25 pb e 50 pb são
   notícias diferentes; SimHash em manchete curta funde-as (o benchmark de
   2025 da GetNewsAPI diz o mesmo). MinHash/LSH não compensa abaixo de ~1k
   itens por janela.

Números ficam no texto normalizado. A versão antiga apagava-os, e
"alta de 25 pb" e "alta de 50 pb" caíam no mesmo hash.
"""
import re
import hashlib
from typing import Optional, List, Set

# Stopwords comuns em inglês e português (para normalização)
STOPWORDS = {
    # English
    'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
    'of', 'with', 'by', 'from', 'as', 'is', 'was', 'are', 'were', 'been',
    'be', 'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would',
    'could', 'should', 'may', 'might', 'must', 'shall', 'can', 'need',
    'it', 'its', 'this', 'that', 'these', 'those', 'i', 'you', 'he',
    'she', 'we', 'they', 'what', 'which', 'who', 'whom', 'when', 'where',
    'why', 'how', 'all', 'each', 'every', 'both', 'few', 'more', 'most',
    'other', 'some', 'such', 'no', 'not', 'only', 'own', 'same', 'so',
    'than', 'too', 'very', 'just', 'also', 'now', 'here', 'there',
    'says', 'said', 'report', 'reports', 'according', 'new', 'news',
    # Portuguese
    'o', 'a', 'os', 'as', 'um', 'uma', 'uns', 'umas', 'de', 'da', 'do',
    'das', 'dos', 'em', 'na', 'no', 'nas', 'nos', 'por', 'para', 'com',
    'sem', 'sob', 'sobre', 'entre', 'e', 'ou', 'mas', 'se', 'que',
    'qual', 'quais', 'como', 'quando', 'onde', 'porque', 'isso', 'isto',
    'esse', 'essa', 'este', 'esta', 'aquele', 'aquela', 'ser', 'estar',
    'ter', 'haver', 'fazer', 'dizer', 'disse', 'diz', 'vai', 'vão',
    'pode', 'podem', 'deve', 'devem', 'segundo', 'ainda', 'mais', 'menos',
    'muito', 'pouco', 'bem', 'mal', 'já', 'ainda', 'sempre', 'nunca',
    'notícia', 'notícias', 'novo', 'nova', 'novos', 'novas'
}

# Sufixo " - Reuters" / " | CNBC". Só cai se a cauda for um veículo conhecido.
# "Fed corta - mercados reagem" fica intacto.
_OUTLETS = {
    "reuters", "bloomberg", "cnbc", "financial times", "ft", "wsj",
    "wall street journal", "the economist", "marketwatch", "yahoo finance",
    "coindesk", "cointelegraph", "the block", "decrypt", "bbc", "bbc news",
    "the guardian", "guardian", "nikkei", "nikkei asia", "al jazeera",
    "associated press", "ap", "investing.com", "oilprice", "seeking alpha",
    "blockworks", "bitcoin magazine", "cryptoslate", "politico", "politico eu",
    "dw", "dw business", "handelsblatt", "euronews", "mint", "economic times",
    "south china morning post", "scmp", "valor", "valor econômico",
}
_SUFFIX = re.compile(r"\s+[-–—|]\s+(.+)$")
_NUM = re.compile(r"\d+(?:\.\d+)?%?")


def strip_publisher_suffix(text: str) -> str:
    """Tira ' - Nome do veículo' do fim do título. O resto fica."""
    if not text:
        return ""
    match = _SUFFIX.search(text.strip())
    if not match:
        return text
    tail = match.group(1).strip().lower()
    tail = re.sub(r"^(the|www\.)\s+", "", tail)
    if tail in _OUTLETS:
        return text.strip()[:match.start()].rstrip()
    return text


def number_tokens(text: str) -> set:
    """Números da manchete, sem o sinal de percentagem (5% e 5 contam igual)."""
    return {raw.lower().rstrip("%") for raw in _NUM.findall(text or "")}


def normalize_text(text: str) -> str:
    """
    Normaliza texto para comparação.
    - Tira sufixo de veículo
    - Minúsculas, sem URL, sem pontuação
    - Guarda números, decimais (0.25 → 0d25) e percentagens (5% → 5pct)
    - Tira stopwords e palavras de 1–2 letras que não tenham dígito
    - Ordena as palavras (a ordem da frase não importa)
    """
    if not text:
        return ""

    text = strip_publisher_suffix(text).lower()
    text = re.sub(r'https?://\S+', '', text)
    text = text.replace('\u00a0', ' ')
    text = re.sub(
        r'(\d+(?:\.\d+)?)\s*(%|percent)(?!\w)',
        lambda m: m.group(1).replace('.', 'd') + 'pct',
        text,
    )
    text = re.sub(r'(\d)\.(\d+)', r'\1d\2', text)
    text = re.sub(r'[^\w\s]', ' ', text)

    words = []
    for word in text.split():
        if any(ch.isdigit() for ch in word):
            words.append(word)
        elif word not in STOPWORDS and len(word) > 2:
            words.append(word)

    words.sort()
    return ' '.join(words)


def generate_title_hash(title: str) -> str:
    """
    Gera hash MD5 do título normalizado.
    Usado para detectar títulos duplicados/similares.
    """
    normalized = normalize_text(title)
    return hashlib.md5(normalized.encode('utf-8')).hexdigest()[:16]


def generate_content_fingerprint(title: str, description: str) -> str:
    """
    Gera fingerprint combinando título e descrição.
    Mais preciso que apenas o título.
    """
    combined = f"{title} {description}"
    words = normalize_text(combined).split()

    # As mais longas distinguem a notícia. split()[:10] depois do sort
    # alfabético pegava "and"-vizinhos, não o conteúdo.
    distinctive = sorted(words, key=lambda w: (-len(w), w))[:10]
    distinctive.sort()

    return hashlib.md5(' '.join(distinctive).encode('utf-8')).hexdigest()[:16]


def extract_key_entities(text: str) -> Set[str]:
    """
    Extrai entidades-chave do texto (números, nomes próprios, siglas).
    Útil para comparar se notícias são sobre o mesmo assunto.
    """
    entities = set()

    # Números com contexto (ex: "5%", "$100", "2024")
    numbers = re.findall(r'\$?\d+(?:\.\d+)?%?', text)
    entities.update(numbers)

    # Siglas (2-5 letras maiúsculas)
    acronyms = re.findall(r'\b[A-Z]{2,5}\b', text)
    entities.update(acronyms)

    # Palavras capitalizadas (possíveis nomes próprios)
    # Ignora início de frase
    proper_nouns = re.findall(r'(?<!^)(?<!\. )[A-Z][a-z]+', text)
    entities.update(proper_nouns)

    return entities


def calculate_similarity_score(title1: str, title2: str,
                               desc1: str = "", desc2: str = "") -> float:
    """
    Calcula score de similaridade entre duas notícias (0.0 a 1.0).
    Sem usar IA - baseado em palavras em comum.
    """
    # Normalizar textos
    words1 = set(normalize_text(f"{title1} {desc1}").split())
    words2 = set(normalize_text(f"{title2} {desc2}").split())

    if not words1 or not words2:
        return 0.0

    # Jaccard similarity
    intersection = len(words1 & words2)
    union = len(words1 | words2)

    jaccard = intersection / union if union > 0 else 0.0

    # Boost se entidades-chave coincidem
    entities1 = extract_key_entities(f"{title1} {desc1}")
    entities2 = extract_key_entities(f"{title2} {desc2}")

    if entities1 and entities2:
        entity_overlap = len(entities1 & entities2) / max(len(entities1), len(entities2))
        # Entidades têm peso maior
        return (jaccard * 0.4) + (entity_overlap * 0.6)

    return jaccard


def _similarity_precomputed(words, entities, other_words, other_entities) -> float:
    if not words or not other_words:
        return 0.0
    union = len(words | other_words)
    jaccard = len(words & other_words) / union if union else 0.0
    if entities and other_entities:
        overlap = len(entities & other_entities) / max(len(entities), len(other_entities))
        return (jaccard * 0.4) + (overlap * 0.6)
    return jaccard


class DedupIndex:
    """Índice da janela recente. Hash e tokens calculados uma vez por notícia.

    O fetch antigo renormalizava as ~300 manchetes a cada item novo.
    """

    def __init__(self, rows: Optional[List[dict]] = None):
        self.by_hash: dict = {}
        self.by_link: dict = {}
        self.rows: list = []
        for row in rows or []:
            self.add(row)

    def __len__(self) -> int:
        return len(self.rows)

    def add(self, row: dict) -> Optional[int]:
        from html_parser import canonicalize_url

        title = row.get('title') or ''
        description = row.get('description') or ''
        link = canonicalize_url(row.get('link') or '')
        digest = generate_title_hash(title)
        if digest in self.by_hash:
            rec = self.by_hash[digest]
            if link:
                self.by_link.setdefault(link, rec)
            return rec['id']
        if link and link in self.by_link:
            return self.by_link[link]['id']
        blob = f"{title} {description}"
        rec = {
            'id': row.get('id'),
            'title': title,
            'numbers': number_tokens(title),
            'words': frozenset(normalize_text(blob).split()),
            'entities': extract_key_entities(blob),
        }
        self.rows.append(rec)
        self.by_hash[digest] = rec
        if link:
            self.by_link[link] = rec
        return None

    def duplicate_of(self, title: str, description: str = '', link: str = '',
                     threshold: float = 0.6) -> Optional[int]:
        from html_parser import canonicalize_url

        canonical = canonicalize_url(link) if link else ''
        if canonical and canonical in self.by_link:
            return self.by_link[canonical]['id']
        digest = generate_title_hash(title)
        hit = self.by_hash.get(digest)
        if hit is not None:
            return hit['id']

        blob = f"{title} {description}"
        words = set(normalize_text(blob).split())
        if not words:
            return None
        entities = extract_key_entities(blob)
        incoming = number_tokens(title)
        best_id = None
        best = 0.0
        for rec in self.rows:
            # Os dois lados trazem número e os conjuntos diferem: outra notícia.
            if incoming and rec['numbers'] and incoming != rec['numbers']:
                continue
            score = _similarity_precomputed(words, entities, rec['words'], rec['entities'])
            if score >= threshold and score > best:
                best = score
                best_id = rec['id']
        return best_id


def is_duplicate(new_title: str, new_desc: str,
                 existing_titles: List[dict],
                 threshold: float = 0.6) -> Optional[int]:
    """
    Verifica se uma notícia é duplicata de alguma existente.

    Args:
        new_title: Título da nova notícia
        new_desc: Descrição da nova notícia
        existing_titles: Lista de dicts com 'id', 'title', 'description', 'link' opcional
        threshold: Limiar de similaridade (0.6 = 60% similar)

    Returns:
        ID da notícia duplicada ou None se não for duplicata
    """
    return DedupIndex(existing_titles).duplicate_of(
        new_title, new_desc, threshold=threshold
    )


def get_recent_titles_for_dedup(conn, hours: int = 24) -> List[dict]:
    """
    Busca títulos recentes para verificação de duplicatas.
    Otimizado para reduzir egress: busca apenas id e title, limite reduzido.
    Nota: A conexão é gerenciada pelo chamador.
    """
    from database_supabase import is_postgres

    cursor = conn.cursor()

    # Otimização: busca apenas title (não description) e limite menor
    if is_postgres():
        cursor.execute("""
            SELECT id, title, link
            FROM news
            WHERE fetched_at > NOW() - INTERVAL '1 hour' * %s
            ORDER BY fetched_at DESC
            LIMIT 300
        """, (hours,))
    else:
        cursor.execute("""
            SELECT id, title, link
            FROM news
            WHERE fetched_at > datetime('now', ?)
            ORDER BY fetched_at DESC
            LIMIT 300
        """, (f'-{hours} hours',))

    rows = cursor.fetchall()

    # description fica vazia de propósito: a coluna é grande e o hash usa o título.
    if rows:
        return [{'id': row[0], 'title': row[1], 'link': row[2] or '', 'description': ''}
                for row in rows]

    return []


# ============================================================
# Funções para deduplicação no processamento de blog
# ============================================================

def group_similar_news(news_list: List[dict], threshold: float = 0.5) -> List[List[dict]]:
    """
    Agrupa notícias similares.
    Retorna lista de grupos, onde cada grupo são notícias sobre o mesmo assunto.
    """
    if not news_list:
        return []

    groups = []
    used = set()

    for i, news1 in enumerate(news_list):
        if i in used:
            continue

        group = [news1]
        used.add(i)

        for j, news2 in enumerate(news_list[i+1:], start=i+1):
            if j in used:
                continue

            similarity = calculate_similarity_score(
                news1['title'], news2['title'],
                news1.get('description', ''), news2.get('description', '')
            )
            n1 = number_tokens(news1.get('title') or '')
            n2 = number_tokens(news2.get('title') or '')
            if n1 and n2 and n1 != n2:
                similarity = 0.0

            if similarity >= threshold:
                group.append(news2)
                used.add(j)

        groups.append(group)

    return groups


def select_best_from_group(group: List[dict]) -> dict:
    """
    Seleciona a melhor notícia de um grupo de similares.
    Critérios: maior priority_score, depois maior conteúdo.
    """
    if len(group) == 1:
        return group[0]

    # Ordenar por priority_score (desc), depois por tamanho do conteúdo (desc)
    sorted_group = sorted(
        group,
        key=lambda x: (
            x.get('priority_score', 0),
            len(x.get('content', '') or ''),
            len(x.get('description', '') or '')
        ),
        reverse=True
    )

    return sorted_group[0]


def deduplicate_news_for_blog(news_list: List[dict]) -> List[dict]:
    """
    Remove duplicatas de uma lista de notícias para processamento de blog.
    Mantém apenas a melhor versão de cada notícia similar.
    """
    if not news_list:
        return []

    # Agrupar similares
    groups = group_similar_news(news_list, threshold=0.5)

    # Selecionar melhor de cada grupo
    deduplicated = [select_best_from_group(group) for group in groups]

    print(f"[Dedup] {len(news_list)} notícias → {len(deduplicated)} únicas ({len(news_list) - len(deduplicated)} duplicatas removidas)")

    return deduplicated


# ============================================================
# Testes
# ============================================================

if __name__ == "__main__":
    # Teste de normalização
    print("=== Teste de Normalização ===")
    t1 = "Fed Raises Interest Rates by 0.25%"
    t2 = "Federal Reserve increases interest rates by 0.25 percent"

    print(f"Título 1: {t1}")
    print(f"Normalizado: {normalize_text(t1)}")
    print(f"Hash: {generate_title_hash(t1)}")
    print()
    print(f"Título 2: {t2}")
    print(f"Normalizado: {normalize_text(t2)}")
    print(f"Hash: {generate_title_hash(t2)}")
    print()

    # Teste de similaridade
    print("=== Teste de Similaridade ===")
    similarity = calculate_similarity_score(t1, t2)
    print(f"Similaridade: {similarity:.2%}")
    print()

    # Teste com notícias diferentes
    t3 = "Bitcoin drops 10% amid market uncertainty"
    print(f"Título 3: {t3}")
    sim_1_3 = calculate_similarity_score(t1, t3)
    print(f"Similaridade T1-T3: {sim_1_3:.2%}")
