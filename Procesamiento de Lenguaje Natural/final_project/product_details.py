"""Product details (color, description and bullet points) for the search results.

The description and bullet point columns are too big to keep in memory, so they are copied once
into a SQLite database in `cache/`, cleaned up, and only the rows of the results are read.
"""

import html
import json
import re
import sqlite3

import pyarrow.parquet as pq

from search_engine import CACHE, PRODUCTS_PATH

DB_PATH = CACHE / "product_details.sqlite"

LINE_BREAK_TAG = re.compile(r"<\s*(?:br|/\s*(?:p|div|li|h\d))\s*/?\s*>|<\s*li\b[^>]*>", re.IGNORECASE)
TAG = re.compile(r"<\s*/?\s*(?:[a-zA-Z][^>]*)?>")  # also "</ b>" and the empty "</>"
CUT_TAG = re.compile(r"<\s*/?\s*[a-zA-Z]{0,10}\s*/?\s*$")  # long texts are cut, sometimes in the middle of a tag


def clean_lines(text):
    """Lines of plain text of a field that may have HTML (`<br>`, `<b>`, entities)."""
    if not text:
        return []
    text = html.unescape(text).replace("\ufeff", "").replace("\xa0", " ")  # first: some tags come encoded
    text = CUT_TAG.sub("", text)
    text = LINE_BREAK_TAG.sub("\n", text)
    text = TAG.sub(" ", text)
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return [line for line in lines if line]


def build_database():
    """Copy the Spanish products to SQLite, reading the parquet in batches to use little memory."""
    CACHE.mkdir(exist_ok=True)
    partial = DB_PATH.with_suffix(".partial")
    partial.unlink(missing_ok=True)

    parquet = pq.ParquetFile(PRODUCTS_PATH, pre_buffer=False, buffer_size=8 * 1024 * 1024)
    columns = ["product_id", "product_description", "product_bullet_point", "product_color", "product_locale"]
    with sqlite3.connect(partial) as connection:
        connection.execute(
            "CREATE TABLE details (row INTEGER PRIMARY KEY, product_id TEXT, color TEXT, description TEXT, bullet_points TEXT)"
        )
        row = 0  # position among the Spanish products, the same as in SearchEngine.products
        for batch in parquet.iter_batches(batch_size=20000, columns=columns):
            records = []
            for product in batch.to_pylist():
                if product["product_locale"] != "es":
                    continue
                color = (product["product_color"] or "").strip() or None
                description = "\n".join(clean_lines(product["product_description"])) or None
                bullet_points = clean_lines(product["product_bullet_point"])
                records.append((row, product["product_id"], color, description, json.dumps(bullet_points, ensure_ascii=False)))
                row += 1
            connection.executemany("INSERT INTO details VALUES (?, ?, ?, ?, ?)", records)
    partial.rename(DB_PATH)


class ProductDetails:
    def __init__(self):
        if not DB_PATH.exists():
            build_database()

    def get(self, rows):
        """Details of the products in the given rows of SearchEngine.products, by row."""
        rows = [int(row) for row in rows]
        if not rows:
            return {}
        placeholders = ",".join("?" * len(rows))
        with sqlite3.connect(DB_PATH) as connection:
            found = connection.execute(
                f"SELECT row, product_id, color, description, bullet_points FROM details WHERE row IN ({placeholders})",
                rows,
            ).fetchall()
        return {
            row: {"product_id": product_id, "color": color, "description": description, "bullet_points": json.loads(bullets)}
            for row, product_id, color, description, bullets in found
        }
