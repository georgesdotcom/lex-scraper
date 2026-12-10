import re
from dataclasses import dataclass
from datetime import date
from typing import Optional
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup

from .dates import extract_labelled_date


@dataclass
class ResultItem:
    doc_id: str
    url: str
    title: str
    doc_date: Optional[date]
    pdf_url: Optional[str]


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _clean(text: str) -> str:
    return " ".join(text.split())


def _usable(href) -> bool:
    return bool(href) and not href.startswith("#") and not href.lower().startswith("javascript")


def _doc_id(href: str, id_regex):
    match = id_regex.search(unquote(href))
    return match.group(1) if match else None


def _is_pdf_link(anchor, words) -> bool:
    href = unquote(anchor.get("href", "")).lower()
    text = _clean(anchor.get_text(" ")).lower()
    if "pdf" in (anchor.get("type") or "").lower():
        return True
    return any(w.lower() in href or text == w.lower() for w in words)


def _pick_pdf(anchors, base_url: str, cfg) -> Optional[str]:
    pdfs = [a for a in anchors if _usable(a.get("href")) and _is_pdf_link(a, cfg.pdf_link_words)]
    if not pdfs:
        return None
    language = re.compile(rf"(?<![A-Za-z]){re.escape(cfg.language)}(?![A-Za-z])", re.IGNORECASE)
    preferred = [a for a in pdfs if language.search(unquote(a["href"]))]
    chosen = (preferred or pdfs)[0]
    return urljoin(base_url, chosen["href"])


def _container(anchor, id_regex):
    """Climb from a result link to the smallest block that holds only that one
    document, so the date we read belongs to that document and no other."""
    best = anchor
    for parent in anchor.parents:
        if parent.name in (None, "[document]", "html", "body"):
            break
        ids = {_doc_id(a["href"], id_regex) for a in parent.find_all("a", href=True)}
        ids.discard(None)
        if len(ids) > 1:
            break
        best = parent
    return best


def extract_results(html: str, base_url: str, cfg) -> list:
    """Return one ResultItem per document found on a results page.
    doc_date is None when no labelled date is next to the result; the caller
    then reads the date from the document page itself."""
    soup = _soup(html)
    id_regex = re.compile(cfg.document_id_regex)
    labels = cfg.date_labels[cfg.date_field]

    anchors_by_id = {}
    for anchor in soup.find_all("a", href=True):
        if not _usable(anchor["href"]):
            continue
        doc_id = _doc_id(anchor["href"], id_regex)
        if doc_id:
            anchors_by_id.setdefault(doc_id, []).append(anchor)

    items = []
    for doc_id, anchors in anchors_by_id.items():
        page_links = [a for a in anchors if not _is_pdf_link(a, cfg.pdf_link_words)]
        main = (page_links or anchors)[0]
        box = _container(main, id_regex)
        text = _clean(box.get_text(" "))
        items.append(
            ResultItem(
                doc_id=doc_id,
                url=urljoin(base_url, main["href"]),
                title=_clean(main.get_text(" ")),
                doc_date=extract_labelled_date(text, labels),
                pdf_url=_pick_pdf(box.find_all("a", href=True), base_url, cfg),
            )
        )
    return items


def _disabled(anchor) -> bool:
    for node in (anchor, anchor.parent):
        if node is not None and "disabled" in " ".join(node.get("class") or []).lower():
            return True
    return False


def find_next_page(html: str, base_url: str, cfg) -> Optional[str]:
    """Find the link to the next results page, or None on the last page."""
    soup = _soup(html)
    words = {w.lower() for w in cfg.next_page_words}
    for anchor in soup.find_all("a", href=True):
        if not _usable(anchor["href"]) or _disabled(anchor):
            continue
        rel = [r.lower() for r in (anchor.get("rel") or [])]
        labels = [_clean(anchor.get_text(" ")), anchor.get("aria-label", ""), anchor.get("title", "")]
        if "next" in rel or any(label.strip().lower() in words for label in labels if label):
            return urljoin(base_url, anchor["href"])
    return None


def find_pdf_link(html: str, base_url: str, cfg) -> Optional[str]:
    """Find the PDF link on a document page."""
    soup = _soup(html)
    return _pick_pdf(soup.find_all("a", href=True), base_url, cfg)