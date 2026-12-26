"""Datas de RSS não podem misturar naive e aware — isso derrubava o feed inteiro."""

from datetime import timezone

from fetcher_cloud import entry_sort_key, parse_date


def test_parse_date_is_utc():
    naive = parse_date("2026-03-01T12:00:00")
    aware = parse_date("2026-03-01T15:00:00+03:00")
    assert naive.tzinfo is not None
    assert aware.tzinfo is not None
    assert aware.astimezone(timezone.utc).hour == 12


def test_sort_mixed_entries_does_not_crash_and_is_newest_first():
    entries = [
        {"title": "old", "published": "Mon, 01 Mar 2026 10:00:00 GMT"},
        {"title": "new", "updated": "2026-03-02T10:00:00+00:00"},
        {"title": "undated"},
    ]
    ordered = sorted(entries, key=entry_sort_key, reverse=True)
    assert [e["title"] for e in ordered] == ["new", "old", "undated"]
