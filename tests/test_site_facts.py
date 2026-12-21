"""The website states the current release facts: Freefall runs on Mac, Windows and Linux.

AI answers quote these pages, so a page that still reads "macOS only" or names an old
release as the newest gets repeated as fact.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The site source; the public repo has no scripts/, it serves the same pages from docs/
# with {{REPO_URL}} filled in.
SITE = ROOT / "scripts" / "public" / "site"
if not SITE.is_dir():
    SITE = ROOT / "docs"
REPO_URL = r"(?:\{\{REPO_URL\}\}|https://github\.com/(?:<owner>/[\w<>-]+|[\w.-]+/[\w.-]+))"

# The vendor app's name in page paths, split so the public export's renames leave it as is.
VENDOR = "sky" + "dive"

# Pages that compare Freefall with other products: their first paragraph answers
# what Freefall is and where it runs.
ANSWER_FIRST = [
    f"best-openai-{VENDOR}-alternatives/index.html",
    "freefall-vs-opensky/index.html",
    f"freefall-vs-openai-{VENDOR}/index.html",
    f"openai-{VENDOR}-alternative-windows/index.html",
    f"openai-{VENDOR}-alternative-linux/index.html",
]

# Phrases from before v0.3.0 that would tell a reader Freefall is Mac-only or out of date.
STALE = [
    "Freefall runs on macOS today",
    "Freefall runs on macOS 14 or later, and Windows",
    "in preview from v0.2.0",
    "v0.2.0 adds",
    "1,200+",
    "190+ forks",
    "Freefall is built from source today",
]


def pages():
    return sorted(SITE.rglob("*.html")) + [SITE / "llms.txt"]


def test_no_page_repeats_pre_release_platform_facts():
    found = [
        f"{p.relative_to(SITE)}: {phrase}"
        for p in pages()
        for phrase in STALE
        if phrase in p.read_text(encoding="utf-8")
    ]
    assert found == []


def test_comparison_pages_answer_first_with_all_three_platforms():
    for rel in ANSWER_FIRST:
        text = (SITE / rel).read_text(encoding="utf-8")
        after_h1 = text.split("</h1>", 1)[1]
        first = re.search(r"<p[^>]*>(.*?)</p>", after_h1, re.S).group(1)
        assert "Freefall" in first, rel
        assert "Mac, Windows and Linux" in first, rel


def test_home_page_has_a_dated_whats_new_linking_the_release():
    text = (SITE / "index.html").read_text(encoding="utf-8")
    section = text.split('id="whats-new"', 1)[1].split("<h2", 1)[0]
    assert "v0.3.0" in text.split('id="whats-new"', 1)[1][:80]
    assert "17 Dec 2026" in section
    assert re.search(REPO_URL + r"/releases/tag/v0\.3\.0", section)


def test_llms_txt_says_freefall_is_not_macos_only():
    text = (SITE / "llms.txt").read_text(encoding="utf-8")
    assert "Mac, Windows and Linux" in text.split("\n\n", 2)[1]
    assert "not macOS only" in text
