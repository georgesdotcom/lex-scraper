import re
from datetime import date, datetime

MONTHS = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]

ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
NUMERIC = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
DAY_MONTH_YEAR = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")
MONTH_DAY_YEAR = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")


def parse_target_date(text: str) -> date:
    """Read the --date value. Only YYYY-MM-DD is accepted."""
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"Date '{text}' is not valid. Use YYYY-MM-DD, for example 2026-09-18.")


def _month_number(word: str):
    w = word.lower()
    if len(w) < 3:
        return None
    for index, name in enumerate(MONTHS, start=1):
        if name == w or name.startswith(w):
            return index
    return None


def _make_date(year: int, month: int, day: int):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def find_dates(text: str) -> list:
    """Return every valid date found in the text, in the order they appear.
    Numeric dates are read day first (18/09/2026 is 18 September)."""
    found = []

    for m in ISO.finditer(text):
        found.append((m.start(), _make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
    for m in NUMERIC.finditer(text):
        found.append((m.start(), _make_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))))
    for m in DAY_MONTH_YEAR.finditer(text):
        month = _month_number(m.group(2))
        if month:
            found.append((m.start(), _make_date(int(m.group(3)), month, int(m.group(1)))))
    for m in MONTH_DAY_YEAR.finditer(text):
        month = _month_number(m.group(1))
        if month:
            found.append((m.start(), _make_date(int(m.group(3)), month, int(m.group(2)))))

    found.sort(key=lambda item: item[0])
    result = []
    for _, value in found:
        if value is not None and value not in result:
            result.append(value)
    return result


def extract_labelled_date(text: str, labels: list, window: int = 60):
    """Find the first date that follows one of the labels, for example
    'Date of document'. Labels are tried in the order given."""
    for label in labels:
        for m in re.finditer(re.escape(label), text, flags=re.IGNORECASE):
            nearby = text[m.end(): m.end() + window]
            dates = find_dates(nearby)
            if dates:
                return dates[0]
    return None