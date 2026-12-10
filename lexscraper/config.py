import re
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

PLACEHOLDER = "PASTE_THE_FULL_START_URL_HERE"


@dataclass(frozen=True)
class SiteConfig:
    name: str
    start_url: str
    user_agent: str
    delay_seconds: float
    max_retries: int
    render_js: bool
    language: str
    date_field: str
    date_labels: dict
    document_id_regex: str
    next_page_words: list
    pdf_link_words: list
    stop_after_older: int
    max_pages: int
    output_dir: str
    manifest_path: str

    def check_live_ready(self) -> None:
        """Call this before a real run on the site."""
        if self.start_url == PLACEHOLDER or not self.start_url.startswith("http"):
            raise ValueError(
                "start_url in the config is still the placeholder. "
                "Put the full EUR-Lex start URL in config/eurlex_ecb.yaml."
            )


def load_config(path: str) -> SiteConfig:
    file = Path(path)
    if not file.exists():
        raise FileNotFoundError(f"Config file not found: {file}")

    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Config file is empty or not a YAML mapping: {file}")

    required = [f.name for f in fields(SiteConfig)]
    missing = [key for key in required if key not in data]
    if missing:
        raise ValueError(f"Config is missing keys: {', '.join(missing)}")

    if data["date_field"] not in data["date_labels"]:
        raise ValueError(
            f"date_field '{data['date_field']}' is not listed in date_labels"
        )
    if data["delay_seconds"] < 0 or data["max_retries"] < 0:
        raise ValueError("delay_seconds and max_retries must not be negative")

    try:
        re.compile(data["document_id_regex"])
    except re.error as error:
        raise ValueError(f"document_id_regex is not a valid regex: {error}")

    return SiteConfig(**{key: data[key] for key in required})