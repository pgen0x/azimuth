"""Telegram cards as valid GFM tables.

Telegram (via the Hermes rich-message path) renders a markdown table only when it
is valid GFM: a `| Metric | Value |` header, a `|---|---|` separator, and every
row wrapped in leading and trailing pipes. A row outside the table, or a `|`
inside a value, breaks the whole table back into raw pipes."""

HEADER = ("| Metric | Value |", "|---|---|")


def md_cell(value):
    """One table cell: a `|` is escaped and line breaks fold to spaces."""
    text = " ".join(str(value).split("\n")).strip()
    return text.replace("\\|", "|").replace("|", "\\|")


def md_row(label, value):
    return f"| {md_cell(label)} | {md_cell(value)} |"


def md_table(rows):
    """Lines of a two-column table from (label, value) pairs; None values are skipped."""
    return list(HEADER) + [md_row(label, value) for label, value in rows if value is not None]
