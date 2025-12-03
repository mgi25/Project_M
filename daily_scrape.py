# daily_scrape.py
import sqlite3
from datetime import datetime, timezone

from scraper import scrape_competitor, DB_PATH


def rescrape_all():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Get all competitors
    cur.execute("SELECT id, url FROM competitors")
    competitors = cur.fetchall()

    print(f"Found {len(competitors)} competitors")

    for competitor_id, url in competitors:
        print(f"[RESCRAPE] {competitor_id} -> {url}")
        price, in_stock = scrape_competitor(url, None, None)

        print(f"  Price: {price}  | In stock: {in_stock}")

        cur.execute(
            """
            INSERT INTO price_snapshots
                (competitor_id, price, in_stock, captured_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                competitor_id,
                price,
                1 if in_stock else 0,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    conn.commit()
    conn.close()
    print("Done.")


if __name__ == "__main__":
    rescrape_all()
