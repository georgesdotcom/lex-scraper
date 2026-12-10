import dataclasses
import json
from datetime import date

import httpx
import pytest
import yaml

from lexscraper.config import load_config
from lexscraper.dates import extract_labelled_date, find_dates, parse_target_date
from lexscraper.discover import extract_results, find_next_page
from lexscraper.fetch import ChallengeError, FetchError, PoliteFetcher, RobotsBlocked
from lexscraper.manifest import Manifest, ManifestError, sha256_bytes
from lexscraper.run import run

BASE = "https://example.test"
TARGET = date(2026, 9, 18)

CONFIG_TEXT = {
    "name": "test_site",
    "start_url": BASE + "/search?page=1",
    "user_agent": "Test-Scraper/1.0 (contact: test@example.com)",
    "delay_seconds": 0,
    "max_retries": 2,
    "render_js": False,
    "language": "EN",
    "date_field": "date_of_document",
    "date_labels": {"date_of_document": ["Date of document"]},
    "document_id_regex": "CELEX(?::|%3A)([0-9A-Z()_-]+)",
    "next_page_words": ["next", "next page", ">"],
    "pdf_link_words": ["pdf"],
    "stop_after_older": 3,
    "max_pages": 20,
    "output_dir": "downloads",
    "manifest_path": "downloads/manifest.json",
}


@pytest.fixture
def cfg(tmp_path):
    data = dict(CONFIG_TEXT)
    data["output_dir"] = str(tmp_path / "downloads")
    data["manifest_path"] = str(tmp_path / "downloads" / "manifest.json")
    path = tmp_path / "site.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(str(path))


class FakeSite:
    """A tiny pretend website. It records every address that is requested."""

    def __init__(self, robots="User-agent: *\nAllow: /"):
        self.pages = {"/robots.txt": (200, robots)}
        self.hits = []

    def add(self, path, body, status=200):
        self.pages[path] = (status, body)

    def handler(self, request):
        path = request.url.raw_path.decode()
        self.hits.append(path)
        status, body = self.pages.get(path, (404, "not found"))
        if isinstance(body, str):
            body = body.encode()
        return httpx.Response(status, content=body)

    def fetcher(self, cfg):
        return PoliteFetcher(cfg, transport=httpx.MockTransport(self.handler), sleep=lambda s: None)

    def hits_for(self, prefix):
        return [h for h in self.hits if h.startswith(prefix)]


def result(doc_id, day, pdf=True):
    html = f"<li><a href='/doc/{doc_id}?uri=CELEX:{doc_id}'>Title {doc_id}</a>"
    if day:
        html += f" Date of document: {day}"
    if pdf:
        html += f" <a href='/pdf/{doc_id}?uri=CELEX:{doc_id}'>PDF</a>"
    return html + "</li>"


def page(*results, next_page=None):
    html = "<ul>" + "".join(results) + "</ul>"
    if next_page:
        html += f"<a rel='next' href='{next_page}'>Next</a>"
    return html


def add_pdfs(site, *doc_ids):
    for doc_id in doc_ids:
        site.add(f"/pdf/{doc_id}?uri=CELEX:{doc_id}", b"%PDF-1.4 content of " + doc_id.encode())


# ---------- dates ----------

def test_target_date_accepts_iso_and_rejects_other_formats():
    assert parse_target_date("2026-09-18") == TARGET
    for bad in ["18-09-2026", "2026-13-01", "yesterday", ""]:
        with pytest.raises(ValueError):
            parse_target_date(bad)


def test_find_dates_reads_day_first_and_skips_invalid_dates():
    text = "Date of document: 18/09/2026 and 5 March 2025, Sep 3, 2024 and 31/02/2026"
    assert find_dates(text) == [date(2026, 9, 18), date(2025, 3, 5), date(2024, 9, 3)]


def test_labelled_date_picks_the_right_label():
    text = "Date of publication: 20/09/2026 Date of document: 18/09/2026"
    assert extract_labelled_date(text, ["Date of document"]) == TARGET


# ---------- config ----------

def test_config_missing_key_names_the_key(tmp_path):
    data = dict(CONFIG_TEXT)
    del data["delay_seconds"]
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="delay_seconds"):
        load_config(str(path))


def test_placeholder_start_url_is_refused(cfg):
    placeholder = dataclasses.replace(cfg, start_url="PASTE_THE_FULL_START_URL_HERE")
    with pytest.raises(ValueError, match="placeholder"):
        placeholder.check_live_ready()
    cfg.check_live_ready()


# ---------- manifest ----------

def test_manifest_remembers_documents_and_hashes(tmp_path):
    path = str(tmp_path / "m.json")
    digest = sha256_bytes(b"abc")
    manifest = Manifest(path)
    assert not manifest.has_document("A") and not manifest.has_hash(digest)
    manifest.record("A", "2026-09-18", "http://x", "a.pdf", digest, 3)
    again = Manifest(path)
    assert again.has_document("A") and again.has_hash(digest) and len(again) == 1


def test_damaged_manifest_is_reported_and_not_overwritten(tmp_path):
    path = tmp_path / "m.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ManifestError):
        Manifest(str(path))
    assert path.read_text(encoding="utf-8") == "{not json"


# ---------- discovery ----------

def test_discovery_keeps_each_date_with_its_own_document(cfg):
    html = page(result("32026D0001", "18/09/2026"), result("32026D0002", "17/09/2026", pdf=False), next_page="/search?page=2")
    items = extract_results(html, BASE + "/search?page=1", cfg)
    assert [(i.doc_id, i.doc_date) for i in items] == [
        ("32026D0001", date(2026, 9, 18)),
        ("32026D0002", date(2026, 9, 17)),
    ]
    assert items[0].pdf_url == BASE + "/pdf/32026D0001?uri=CELEX:32026D0001"
    assert items[1].pdf_url is None
    assert find_next_page(html, BASE + "/search?page=1", cfg) == BASE + "/search?page=2"


def test_last_page_has_no_next_link(cfg):
    assert find_next_page(page(result("32026D0001", "18/09/2026")), BASE, cfg) is None


# ---------- fetcher ----------

def test_robots_txt_blocks_the_scraper(cfg):
    site = FakeSite(robots="User-agent: *\nDisallow: /")
    with site.fetcher(cfg) as fetcher:
        with pytest.raises(RobotsBlocked):
            fetcher.get(BASE + "/search?page=1")
    assert site.hits == ["/robots.txt"]


def test_503_is_retried_then_succeeds(cfg):
    site = FakeSite()
    answers = [(503, "busy"), (503, "busy"), (200, "ok")]
    original = site.handler

    def flaky(request):
        if request.url.path == "/search":
            site.hits.append("/search")
            status, body = answers.pop(0)
            return httpx.Response(status, content=body.encode())
        return original(request)

    with PoliteFetcher(cfg, transport=httpx.MockTransport(flaky), sleep=lambda s: None) as fetcher:
        assert fetcher.get(BASE + "/search").text == "ok"
    assert site.hits.count("/search") == 3


def test_gives_up_after_the_retry_limit_with_a_clear_error(cfg):
    site = FakeSite()
    site.add("/search", "busy", status=503)
    with site.fetcher(cfg) as fetcher:
        with pytest.raises(FetchError, match="Giving up"):
            fetcher.get(BASE + "/search")
    assert site.hits.count("/search") == cfg.max_retries + 1


def test_404_is_not_retried(cfg):
    site = FakeSite()
    with site.fetcher(cfg) as fetcher:
        with pytest.raises(FetchError, match="404"):
            fetcher.get(BASE + "/missing")
    assert site.hits.count("/missing") == 1


def test_empty_202_page_is_named_as_a_bot_check(cfg):
    site = FakeSite()
    site.add("/search", "", status=202)
    with site.fetcher(cfg) as fetcher:
        with pytest.raises(ChallengeError):
            fetcher.get(BASE + "/search")


# ---------- full runs ----------

def build_site(cfg):
    site = FakeSite()
    site.add("/search?page=1", page(
        result("32026D0001", "18/09/2026"),
        result("32026D0002", "18/09/2026"),
        result("32026D0003", "17/09/2026"),
        next_page="/search?page=2",
    ))
    site.add("/search?page=2", page(
        result("32026D0004", "17/09/2026"),
        result("32026D0005", "16/09/2026"),
        next_page="/search?page=3",
    ))
    site.add("/search?page=3", page(result("32026D0006", "15/09/2026")))
    add_pdfs(site, "32026D0001", "32026D0002", "32026D0003", "32026D0004", "32026D0005", "32026D0006")
    return site


def test_only_documents_of_the_target_date_are_downloaded(cfg, tmp_path):
    site = build_site(cfg)
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    saved = sorted(p.name for p in (tmp_path / "downloads").rglob("*.pdf"))
    assert saved == ["2026-09-18_32026D0001.pdf", "2026-09-18_32026D0002.pdf"]
    assert stats["downloaded"] == 2 and stats["failed"] == 0
    assert len(site.hits_for("/pdf/")) == 2


def test_second_run_downloads_nothing(cfg):
    site = build_site(cfg)
    run(cfg, TARGET, fetcher=site.fetcher(cfg))
    pdf_requests_after_first = len(site.hits_for("/pdf/"))
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 0 and stats["already_had"] == 2
    assert len(site.hits_for("/pdf/")) == pdf_requests_after_first


def test_same_file_under_another_id_is_not_stored_twice(cfg, tmp_path):
    site = FakeSite()
    site.add("/search?page=1", page(result("32026D0001", "18/09/2026"), result("32026D0002", "18/09/2026")))
    same = b"%PDF-1.4 identical content"
    site.add("/pdf/32026D0001?uri=CELEX:32026D0001", same)
    site.add("/pdf/32026D0002?uri=CELEX:32026D0002", same)
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 1 and stats["already_had"] == 1
    assert len(list((tmp_path / "downloads").rglob("*.pdf"))) == 1


def test_stops_early_after_enough_older_documents(cfg):
    site = FakeSite()
    site.add("/search?page=1", page(
        result("32026D0001", "18/09/2026"),
        result("32026D0002", "17/09/2026"),
        result("32026D0003", "16/09/2026"),
        result("32026D0004", "15/09/2026"),
        next_page="/search?page=2",
    ))
    site.add("/search?page=2", page(result("32026D0005", "14/09/2026")))
    add_pdfs(site, "32026D0001")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 1
    assert "/search?page=2" not in site.hits


def test_newer_documents_are_skipped_and_do_not_trigger_the_early_stop(cfg):
    site = FakeSite()
    site.add("/search?page=1", page(
        result("32026D0009", "20/09/2026"),
        result("32026D0008", "19/09/2026"),
        result("32026D0001", "18/09/2026"),
    ))
    add_pdfs(site, "32026D0001")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 1 and stats["other_dates"] == 2


def test_one_failed_pdf_does_not_stop_the_run(cfg, tmp_path):
    site = FakeSite()
    site.add("/search?page=1", page(result("32026D0001", "18/09/2026"), result("32026D0002", "18/09/2026")))
    add_pdfs(site, "32026D0002")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["failed"] == 1 and stats["downloaded"] == 1
    assert not Manifest(cfg.manifest_path).has_document("32026D0001")
    assert Manifest(cfg.manifest_path).has_document("32026D0002")


def test_a_file_that_is_not_a_pdf_is_rejected(cfg, tmp_path):
    site = FakeSite()
    site.add("/search?page=1", page(result("32026D0001", "18/09/2026")))
    site.add("/pdf/32026D0001?uri=CELEX:32026D0001", "<html>login page</html>")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["failed"] == 1 and stats["downloaded"] == 0
    assert list((tmp_path / "downloads").rglob("*.pdf")) == []


def test_date_missing_in_results_is_read_from_the_document_page(cfg):
    site = FakeSite()
    site.add("/search?page=1", page(result("32026D0001", None, pdf=False)))
    site.add("/doc/32026D0001?uri=CELEX:32026D0001",
             "<p>Date of document: 18/09/2026</p><a href='/pdf/32026D0001?uri=CELEX:32026D0001'>PDF</a>")
    add_pdfs(site, "32026D0001")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 1


def test_unknown_date_is_skipped_never_guessed(cfg):
    site = FakeSite()
    site.add("/search?page=1", page(result("32026D0001", None)))
    site.add("/doc/32026D0001?uri=CELEX:32026D0001", "<p>No date here</p>")
    add_pdfs(site, "32026D0001")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["unknown_date"] == 1 and stats["downloaded"] == 0
    assert site.hits_for("/pdf/") == []


def test_dry_run_saves_and_records_nothing(cfg, tmp_path):
    site = build_site(cfg)
    stats = run(cfg, TARGET, dry_run=True, fetcher=site.fetcher(cfg))
    assert stats["downloaded"] == 0 and stats["on_date"] == 2
    assert site.hits_for("/pdf/") == []
    assert not (tmp_path / "downloads" / "manifest.json").exists()


def test_a_failing_results_page_is_counted_and_does_not_crash(cfg):
    site = FakeSite()
    site.add("/search?page=1", "down", status=503)
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["failed"] == 1 and stats["downloaded"] == 0


def test_robots_block_stops_the_whole_run_quietly(cfg):
    site = FakeSite(robots="User-agent: *\nDisallow: /")
    stats = run(cfg, TARGET, fetcher=site.fetcher(cfg))
    assert stats["failed"] == 1 and stats["downloaded"] == 0
    assert site.hits == ["/robots.txt"]


def test_manifest_file_is_valid_json_with_hashes(cfg):
    site = build_site(cfg)
    run(cfg, TARGET, fetcher=site.fetcher(cfg))
    data = json.loads(open(cfg.manifest_path, encoding="utf-8").read())
    assert set(data["documents"]) == {"32026D0001", "32026D0002"}
    assert all(len(entry["sha256"]) == 64 for entry in data["documents"].values())