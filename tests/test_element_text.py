"""Text normalization on changed accessibility tables."""

from types import SimpleNamespace

import pytest

from freefall import elements


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, None),
        (42, None),
        ("", None),
        ("    ", None),
        ("  Café   検索  ✅  ", "Café 検索 ✅"),
        ("Se\u200b\u200dnd\u00ad", "Send"),
        ("\u2066A\u2069\tB\r\nC\x00D\u00a0E\u2028F", "A B C D E F"),
        ("  " * 200 + "x" * 199 + "   next", "x" * 199 + " "),
        ("\u200b" * 200 + "y" * 201, "y" * 200),
    ],
)
def test_clean_text_normalizes_before_capping(text, expected):
    assert elements._clean_text(text) == expected


def test_category_lookups_only_for_nonprintable_characters(monkeypatch):
    category = elements.unicodedata.category
    checked = []

    def record(ch):
        checked.append(ch)
        return category(ch)

    monkeypatch.setattr(elements, "unicodedata", SimpleNamespace(category=record))
    control = dict(n=7, role="AXButton", title="  Résumé   画面 ", x=10, y=12, w=20, h=8)
    mixed = dict(control, n=9, title="Se\u200bnd\nnow")
    table = elements.parse_table(dict(table="t1", frame_seq=2, frame=[80, 60], elements=[control, mixed]))
    assert table.lines() == ['#7 button "Résumé 画面" @20,16', '#9 button "Send now" @20,16']
    assert len(checked) <= 2
    assert all(not ch.isprintable() for ch in checked)
