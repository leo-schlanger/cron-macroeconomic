"""save_blog_post with repeated titles (SQLite branch, UNIQUE slugs enforced)."""

import sqlite3

import pytest

import database_blog as db

PT = "Banco central chinês fixa taxa de referência do yuan acima das projeções e injeta liquidez"
EN = "Chinese central bank sets yuan reference rate above estimates and injects liquidity"
SLUG_PT = "banco-central-chines-fixa-taxa-de-referencia-do-yuan-acima-das-projecoes-e-injeta-liquidez"
SLUG_EN = "chinese-central-bank-sets-yuan-reference-rate-above-estimates-and-injects-liquidity"


@pytest.fixture
def blog(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATABASE_URL", None)
    monkeypatch.setattr(db, "LOCAL_DB_PATH", tmp_path / "news.db")
    db.init_blog_tables()

    def rows():
        con = sqlite3.connect(tmp_path / "news.db")
        try:
            return con.execute("SELECT id, news_id, slug_pt, slug_en FROM blog_posts ORDER BY id").fetchall()
        finally:
            con.close()
    return rows


def save(news_id, title_pt=PT, title_en=EN):
    return db.save_blog_post(
        news_id=news_id, title_pt=title_pt, content_pt="c", title_en=title_en, content_en="c",
        summary_pt="s", summary_en="s", image_url=None, source_url="u", source_name="FT",
        category="central_banks", tags=[], priority_score=7.0)


def test_same_title_from_another_news_gets_a_stable_suffix(blog):
    first, second = save(10), save(20)
    assert blog() == [(first, 10, SLUG_PT, SLUG_EN),
                      (second, 20, f"{SLUG_PT}-20", f"{SLUG_EN}-20")]


@pytest.mark.parametrize("title_pt, title_en, slug_pt, slug_en", [
    (PT, "Other", f"{SLUG_PT}-20", "other"),       # 2026-12-30: slug_pt
    ("Outro", EN, "outro", f"{SLUG_EN}-20"),       # 2026-11-16: slug_en
])
def test_only_the_colliding_language_changes(blog, title_pt, title_en, slug_pt, slug_en):
    save(10)
    save(20, title_pt, title_en)
    assert blog()[1][2:] == (slug_pt, slug_en)


def test_same_news_is_not_duplicated(blog):
    first = save(10)
    assert save(10) == first
    assert save(10, "Outro título", "Another title") == first
    assert len(blog()) == 1


def test_titles_that_only_differ_after_the_100_char_cut(blog):
    long_pt, long_en = "a" * 85 + " " + "b" * 14, "c" * 100
    save(10, long_pt + " x", long_en + " x")
    save(3487841, long_pt + " y", long_en + " y")
    _, _, slug_pt, slug_en = blog()[1]
    assert slug_pt.endswith("-3487841") and slug_en.endswith("-3487841")
    assert max(len(slug_pt), len(slug_en)) <= 100


def test_titles_without_latin_letters(blog):
    save(10, "日本", "中国")
    save(20, "韩国", "台湾")
    assert blog()[1][2:] == ("20", "20")
