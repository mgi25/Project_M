import csv
import sqlite3
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timezone
import re

DB_PATH = "pricing_monitor.db"
CSV_PATH = "competitors.csv"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Products
    cur.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_name TEXT NOT NULL,
            my_price REAL NOT NULL
        )
    """)

    # Competitors linked to products
    cur.execute("""
        CREATE TABLE IF NOT EXISTS competitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            competitor_name TEXT NOT NULL,
            url TEXT NOT NULL,
            price_selector TEXT,
            availability_selector TEXT,
            last_status TEXT,       -- OK, ERROR_FETCH, NO_PRICE, OK_AI, AI_FAIL, NEW
            last_error TEXT,
            FOREIGN KEY(product_id) REFERENCES products(id)
        )
    """)

    # Snapshots of scraped prices
    cur.execute("""
        CREATE TABLE IF NOT EXISTS price_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competitor_id INTEGER NOT NULL,
            price REAL,
            in_stock INTEGER,
            captured_at TEXT NOT NULL,
            FOREIGN KEY(competitor_id) REFERENCES competitors(id)
        )
    """)

    conn.commit()
    return conn


def get_or_create_product(conn, product_name, my_price):
    cur = conn.cursor()
    cur.execute(
        "SELECT id, my_price FROM products WHERE product_name = ?",
        (product_name,),
    )
    row = cur.fetchone()
    if row:
        pid, existing_price = row
        if existing_price != my_price:
            cur.execute(
                "UPDATE products SET my_price = ? WHERE id = ?",
                (my_price, pid),
            )
            conn.commit()
        return pid

    cur.execute(
        "INSERT INTO products (product_name, my_price) VALUES (?, ?)",
        (product_name, my_price),
    )
    conn.commit()
    return cur.lastrowid


def create_competitor(conn, product_id, competitor_name, url,
                      price_selector, availability_selector):
    """Insert competitor with initial status NEW."""
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO competitors
            (product_id, competitor_name, url,
             price_selector, availability_selector,
             last_status, last_error)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (product_id, competitor_name, url,
         price_selector or None, availability_selector or None,
         "NEW", None),
    )
    conn.commit()
    return cur.lastrowid


def parse_price(text):
    """
    Extract numeric price from a currency string and ignore zeros/invalids.
    Examples: '₹ 1,299.00', 'Rs. 799', '$49.99'
    """
    if text is None:
        return None

    cleaned = re.sub(r"[^0-9.,]", "", text)
    cleaned = cleaned.replace(",", "")
    if cleaned.strip() == "":
        return None

    try:
        value = float(cleaned)
    except ValueError:
        return None

    # Ignore zero or negative values (often bogus like '₹0')
    if value <= 0:
        return None

    return value


def ai_extract_price(html: str):
    """
    Placeholder for future AI-based extraction.

    In the full product, this function will send a sanitized version
    of the product page HTML to an LLM or vision+text model and return
    (price, in_stock).

    For now, it returns (None, None) so we have the interface ready.
    """
    # TODO: integrate real AI model or API here.
    return None, None


def scrape_competitor(url, price_selector=None, availability_selector=None):
    """
    Fetch competitor page and extract (price, in_stock, status, error).

    status:
      - 'OK'       : price found with rule-based scraper
      - 'OK_AI'    : price found via AI fallback (ai_extract_price)
      - 'NO_PRICE' : page fetched but no price detected
      - 'ERROR_FETCH' : network / HTTP error
      - 'AI_FAIL'  : AI called but did not return a price
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (compatible; PriceMonitorBot/1.0; "
            "+https://example.com/bot)"
        )
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
    except Exception as e:
        print(f"[ERROR] Failed to fetch {url}: {e}")
        return None, None, "ERROR_FETCH", str(e)

    html = resp.text
    soup = BeautifulSoup(html, "html.parser")

    status = "OK"
    error = None

    # ---------------- PRICE ----------------
    price_text = None

    # 1) Try CSS selector if given
    if price_selector:
        el = soup.select_one(price_selector)
        if el:
            price_text = el.get_text(strip=True)

    # 2) Fallback: scan whole page for currency-like patterns
    price = None
    if not price_text:
        text = soup.get_text(" ", strip=True)

        pattern = r"(?:₹|Rs\.?|INR|\$|€)\s*[0-9][0-9,]*\.?[0-9]*"
        candidates = []

        for m in re.finditer(pattern, text):
            full_match = m.group(0)  # e.g. "₹ 1,299.00"
            val = parse_price(full_match)
            if val is not None and 50 <= val <= 100000:
                candidates.append(val)

        if candidates:
            # Choose the MAX candidate to avoid small coupon values
            price = max(candidates)
        else:
            price = None
    else:
        price = parse_price(price_text)

    # ---------------- AVAILABILITY ----------------
    in_stock = 1  # default assume in stock
    if availability_selector:
        el = soup.select_one(availability_selector)
        if el:
            avail_text = el.get_text(" ", strip=True).lower()
            if "out of stock" in avail_text or "sold out" in avail_text:
                in_stock = 0

    # ---------------- AI fallback if no price ----------------
    if price is None:
        ai_price, ai_stock = ai_extract_price(html)
        if ai_price is not None:
            price = ai_price
            if ai_stock is not None:
                in_stock = 1 if ai_stock else 0
            status = "OK_AI"
        else:
            status = "NO_PRICE"
            error = "No price detected by rules; AI not implemented."

    return price, in_stock, status, error


def load_csv_and_scrape(conn):
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            product_name = row["product_name"].strip()
            my_price = float(row["my_price"])
            competitor_name = row["competitor_name"].strip()
            url = row["competitor_url"].strip()
            price_selector = row.get("price_selector", "").strip() or None
            availability_selector = row.get("availability_selector", "").strip() or None

            product_id = get_or_create_product(conn, product_name, my_price)
            competitor_id = create_competitor(
                conn,
                product_id,
                competitor_name,
                url,
                price_selector,
                availability_selector,
            )

            print(f"\n[SCRAPE] {product_name} vs {competitor_name}")
            price, in_stock, status, error = scrape_competitor(
                url,
                price_selector,
                availability_selector,
            )
            if price is None:
                print(f"  Could not detect price. Status={status}")
                if error:
                    print(f"  Error: {error}")
            else:
                print(
                    f"  Competitor price: {price}  | "
                    f"In stock: {bool(in_stock)}  | Status={status}"
                )

            cur = conn.cursor()

            # Update competitor status
            cur.execute(
                """
                UPDATE competitors
                SET last_status = ?, last_error = ?
                WHERE id = ?
                """,
                (status, error, competitor_id),
            )

            # Store snapshot (price can be NULL)
            cur.execute(
                """
                INSERT INTO price_snapshots (competitor_id, price, in_stock, captured_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    competitor_id,
                    price,
                    in_stock,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()


def suggest_prices(conn):
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            p.id,
            p.product_name,
            p.my_price,
            MIN(ps.price),
            MAX(ps.price),
            AVG(ps.price)
        FROM products p
        JOIN competitors c ON c.product_id = p.id
        JOIN price_snapshots ps ON ps.competitor_id = c.id
        WHERE ps.price IS NOT NULL
        GROUP BY p.id, p.product_name, p.my_price
        """
    )
    rows = cur.fetchall()

    print("\n=== Suggestions ===")
    for pid, name, my_price, min_price, max_price, avg_price in rows:
        if min_price is None:
            continue

        if my_price < min_price * 0.9:
            action = "Increase price"
            detail = (
                f"You are ~{min_price - my_price:.2f} "
                f"below the cheapest competitor."
            )
        elif my_price > min_price * 1.05:
            action = "Decrease price"
            detail = (
                f"You are ~{my_price - min_price:.2f} "
                f"above the cheapest competitor."
            )
        else:
            action = "OK"
            detail = "Your price is within competitive range."

        print(
            f"- {name}: My price={my_price:.2f}, "
            f"competitor min={min_price:.2f}, "
            f"max={max_price:.2f}, avg={avg_price:.2f}"
        )
        print(f"  Suggestion: {action} – {detail}")


def main():
    conn = init_db()
    load_csv_and_scrape(conn)
    suggest_prices(conn)
    conn.close()


if __name__ == "__main__":
    main()
