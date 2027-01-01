import json

import pytest

from agency.work_page import checked_page, checked_pages, multi_page_requested


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html><head><title>"
        + title
        + "</title></head><body><h1>"
        + title
        + "</h1>"
        + body
        + "</body></html>"
    )


def test_checked_pages_accepts_links_between_reviewed_pages() -> None:
    pages = {
        "index.html": _page("Home", '<a href="about.html#details">About</a>'),
        "about.html": _page("About", '<a href="index.html">Home</a>'),
    }

    assert checked_pages(json.dumps(pages), brief="Build a 2-page website") == pages


def test_checked_pages_accepts_json_markdown_fence() -> None:
    pages = {
        "index.html": _page("Home", '<a href="about.html">About</a>'),
        "about.html": _page("About", '<a href="index.html">Home</a>'),
    }

    assert (
        checked_pages("```json\n" + json.dumps(pages) + "\n```", brief="Build a 2-page website")
        == pages
    )


@pytest.mark.parametrize(
    "pages",
    [
        {"about.html": _page("About", "About")},
        {"index.html": _page("Home", '<a href="https://example.com">External</a>')},
        {"index.html": _page("Home", '<a href="../index.html">Traversal</a>')},
        {"index.html": _page("Home", '<a href="missing.html">Missing</a>')},
        {"index.html": _page("Home", "<script>alert(1)</script>")},
        {"../index.html": _page("Home", "Home"), "about.html": _page("About", "About")},
        {"index.html": None, "about.html": _page("About", "About")},
    ],
)
def test_checked_pages_rejects_unsafe_or_incomplete_bundles(pages) -> None:
    with pytest.raises(ValueError):
        checked_pages(json.dumps(pages), brief="Build a 2-page website")


def test_single_page_gate_still_rejects_page_links() -> None:
    with pytest.raises(ValueError, match="External or active content"):
        checked_page(_page("Home", '<a href="about.html">About</a>'))


def test_multi_page_requested_distinguishes_explicit_sites() -> None:
    assert multi_page_requested("Build The Agency 5-page website")
    assert multi_page_requested("Build a five-page website")
    assert multi_page_requested("Create a website with three pages")
    assert multi_page_requested("Create a multi-page website")
    assert not multi_page_requested("Build a landing page")
    assert not multi_page_requested("Review a proposed 5-page website")
