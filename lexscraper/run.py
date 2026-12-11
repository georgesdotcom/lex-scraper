import argparse
import logging
import os
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup

from .config import load_config
from .dates import extract_labelled_date, parse_target_date
from .discover import extract_results, find_next_page, find_pdf_link
from .fetch import FetchError, PoliteFetcher
from .manifest import Manifest, ManifestError, sha256_bytes

log = logging.getLogger("lexscraper")


def _page_date(html, cfg):
    text = BeautifulSoup(html, "lxml").get_text(" ")
    return extract_labelled_date(text, cfg.date_labels[cfg.date_field])


def _save_pdf(cfg, doc_date, doc_id, content):
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", doc_id)
    folder = Path(cfg.output_dir) / doc_date.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / f"{doc_date.isoformat()}_{safe_id}.pdf"
    part = final.with_suffix(".pdf.part")
    part.write_bytes(content)
    os.replace(part, final)
    return final


def _handle(item, cfg, target, dry_run, fetcher, manifest, stats):
    """Decide what to do with one result. Returns 'older', 'newer', 'match'
    or 'unknown' so the caller can apply the early stop."""
    detail_html = None
    doc_date = item.doc_date
    if doc_date is None:
        detail_html = fetcher.get(item.url).text
        doc_date = _page_date(detail_html, cfg)
    if doc_date is None:
        stats["unknown_date"] += 1
        log.warning("No date found for %s, skipped (never guessed)", item.doc_id)
        return "unknown"

    if doc_date != target:
        stats["other_dates"] += 1
        return "older" if doc_date < target else "newer"

    stats["on_date"] += 1
    if manifest.has_document(item.doc_id):
        stats["already_had"] += 1
        log.info("Already downloaded: %s", item.doc_id)
        return "match"

    pdf_url = item.pdf_url
    if pdf_url is None:
        if detail_html is None:
            detail_html = fetcher.get(item.url).text
        pdf_url = find_pdf_link(detail_html, item.url, cfg)
    if pdf_url is None:
        raise FetchError(f"No PDF link found for {item.doc_id}")

    if dry_run:
        log.info("Would download %s from %s", item.doc_id, pdf_url)
        return "match"

    content = fetcher.get_pdf(pdf_url)
    digest = sha256_bytes(content)
    if manifest.has_hash(digest):
        stats["already_had"] += 1
        log.info("Same file content already stored, skipped %s", item.doc_id)
        return "match"

    path = _save_pdf(cfg, doc_date, item.doc_id, content)
    manifest.record(item.doc_id, doc_date.isoformat(), pdf_url, str(path), digest, len(content))
    stats["downloaded"] += 1
    log.info("Downloaded %s (%d bytes)", item.doc_id, len(content))
    return "match"


def _crawl(cfg, target, dry_run, fetcher, manifest, stats):
    """Walk the results pages. The start URL is expected to list the newest
    documents first, so once stop_after_older documents in a row are older
    than the target date, nothing later can match and we stop."""
    url = cfg.start_url
    visited = set()
    older_in_a_row = 0

    while url and url not in visited and stats["pages"] < cfg.max_pages:
        visited.add(url)
        stats["pages"] += 1
        try:
            page = fetcher.get(url)
        except FetchError as error:
            log.error("Results page failed, stopping: %s", error)
            stats["failed"] += 1
            return

        for item in extract_results(page.text, url, cfg):
            stats["scanned"] += 1
            try:
                verdict = _handle(item, cfg, target, dry_run, fetcher, manifest, stats)
            except Exception as error:
                log.error("Failed on %s: %s", item.doc_id, error)
                stats["failed"] += 1
                continue

            if verdict == "older":
                older_in_a_row += 1
                if older_in_a_row >= cfg.stop_after_older:
                    log.info("Stopping early: %d older documents in a row", older_in_a_row)
                    return
            elif verdict in ("newer", "match"):
                older_in_a_row = 0

        url = find_next_page(page.text, url, cfg)


def make_fetcher(cfg):
    """A plain polite downloader, or a real browser when the site needs one."""
    if cfg.render_js:
        from .browser import BrowserFetcher
        return BrowserFetcher(cfg)
    return PoliteFetcher(cfg)


def run(cfg, target, dry_run=False, fetcher=None):
    manifest = Manifest(cfg.manifest_path)
    stats = {
        "pages": 0, "scanned": 0, "on_date": 0, "downloaded": 0,
        "already_had": 0, "other_dates": 0, "unknown_date": 0, "failed": 0,
    }
    own_fetcher = fetcher is None
    if own_fetcher:
        fetcher = make_fetcher(cfg)
    try:
        _crawl(cfg, target, dry_run, fetcher, manifest, stats)
    finally:
        if own_fetcher:
            fetcher.close()
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description="Download the EUR-Lex PDFs released on one date.")
    parser.add_argument("--date", required=True, help="Release date, YYYY-MM-DD")
    parser.add_argument("--config", default="config/eurlex_ecb.yaml", help="Path to the YAML config")
    parser.add_argument("--dry-run", action="store_true", help="List what would be downloaded, save nothing")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
        target = parse_target_date(args.date)
        cfg.check_live_ready()
        stats = run(cfg, target, dry_run=args.dry_run)
    except (ValueError, FileNotFoundError, ManifestError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(
        f"Summary for {target}: pages {stats['pages']}, scanned {stats['scanned']}, "
        f"on that date {stats['on_date']}, downloaded {stats['downloaded']}, "
        f"already had {stats['already_had']}, other dates {stats['other_dates']}, "
        f"date unknown {stats['unknown_date']}, failed {stats['failed']}"
    )
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())