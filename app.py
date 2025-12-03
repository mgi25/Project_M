import sqlite3
from datetime import datetime, timezone

from flask import Flask, render_template, request, redirect, url_for, abort

from scraper import scrape_competitor, DB_PATH  # reuse scraper logic

from io import StringIO
import csv
from flask import Flask, render_template, request, redirect, url_for, abort, Response


app = Flask(__name__)


# ---------- Helpers ----------

def get_suggestions():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            p.product_name,
            p.my_price,
            MIN(ps.price),
            MAX(ps.price),
            AVG(ps.price)
        FROM products p
        JOIN competitors c ON c.product_id = p.id
        JOIN price_snapshots ps ON ps.competitor_id = c.id
        WHERE ps.price IS NOT NULL
        GROUP BY p.product_name, p.my_price
        """
    )
    rows = cur.fetchall()
    conn.close()

    suggestions = []
    for name, my_price, min_price, max_price, avg_price in rows:
        if min_price is None:
            continue

        if my_price < min_price * 0.9:
            action = "Increase price"
            color = "green"
            detail = (
                f"You are ~{min_price - my_price:.2f} "
                f"below the cheapest competitor."
            )
        elif my_price > min_price * 1.05:
            action = "Decrease price"
            color = "red"
            detail = (
                f"You are ~{my_price - min_price:.2f} "
                f"above the cheapest competitor."
            )
        else:
            action = "OK"
            color = "gray"
            detail = "Your price is within competitive range."

        suggestions.append(
            {
                "product_name": name,
                "my_price": my_price,
                "min_price": min_price,
                "max_price": max_price,
                "avg_price": avg_price,
                "action": action,
                "detail": detail,
                "color": color,
            }
        )

    return suggestions


def get_products():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            p.id,
            p.product_name,
            p.my_price,
            COUNT(c.id) AS competitor_count
        FROM products p
        LEFT JOIN competitors c ON c.product_id = p.id
        GROUP BY p.id, p.product_name, p.my_price
        ORDER BY p.product_name
        """
    )
    rows = cur.fetchall()
    conn.close()

    return [
        {
            "id": pid,
            "product_name": name,
            "my_price": my_price,
            "competitor_count": competitor_count,
        }
        for pid, name, my_price, competitor_count in rows
    ]


def get_product_and_competitors(product_id: int):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute(
        "SELECT id, product_name, my_price FROM products WHERE id = ?",
        (product_id,),
    )
    row = cur.fetchone()
    if not row:
        conn.close()
        return None, []

    pid, name, my_price = row
    product = {"id": pid, "product_name": name, "my_price": my_price}

    # latest snapshot per competitor + status
    cur.execute(
        """
        SELECT
            c.id,
            c.competitor_name,
            c.url,
            ps.price,
            ps.in_stock,
            ps.captured_at,
            c.last_status,
            c.last_error
        FROM competitors c
        LEFT JOIN price_snapshots ps
          ON ps.id = (
              SELECT ps2.id
              FROM price_snapshots ps2
              WHERE ps2.competitor_id = c.id
              ORDER BY ps2.captured_at DESC
              LIMIT 1
          )
        WHERE c.product_id = ?
        ORDER BY c.id
        """,
        (product_id,),
    )
    rows = cur.fetchall()
    conn.close()

    competitors = []
    for cid, cname, url, price, in_stock, captured_at, last_status, last_error in rows:
        competitors.append(
            {
                "id": cid,
                "competitor_name": cname,
                "url": url,
                "price": price,
                "in_stock": in_stock,
                "captured_at": captured_at,
                "last_status": last_status,
                "last_error": last_error,
            }
        )

    return product, competitors


def rescrape_competitors_for_product(product_id: int):
    """Scrape all competitors for one product and store new snapshots + status."""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute(
        "SELECT id, url FROM competitors WHERE product_id = ?",
        (product_id,),
    )
    rows = cur.fetchall()

    for competitor_id, url in rows:
        price, in_stock, status, error = scrape_competitor(url, None, None)

        # update status
        cur.execute(
            """
            UPDATE competitors
            SET last_status = ?, last_error = ?
            WHERE id = ?
            """,
            (status, error, competitor_id),
        )

        # snapshot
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


def discover_competitors_from_image(product: dict, image_bytes: bytes):
    """
    AI stub: given a product and its image, return a list of suggested competitors.

    In the real version we will:
      - run a vision model on the image,
      - combine with product name/brand/color,
      - search the web / marketplaces,
      - return real URLs with confidence scores.

    For now, we just return 2 fake suggestions based on the product name.
    """
    base = product["product_name"].replace(" ", "-").lower()
    return [
        {
            "name": f"{product['product_name']} – AI Guess Store A",
            "url": f"https://example.com/{base}-ai-guess-a",
        },
        {
            "name": f"{product['product_name']} – AI Guess Store B",
            "url": f"https://example.org/{base}-ai-guess-b",
        },
    ]


# ---------- Routes ----------

@app.route("/")
def dashboard():
    suggestions = get_suggestions()
    return render_template("dashboard.html", suggestions=suggestions)


@app.route("/products")
def products():
    products = get_products()
    return render_template("products.html", products=products)


@app.route("/products/<int:product_id>")
def product_detail(product_id):
    product, competitors = get_product_and_competitors(product_id)
    if product is None:
        abort(404)
    return render_template(
        "product_competitors.html",
        product=product,
        competitors=competitors,
    )


@app.route("/products/<int:product_id>/add-competitor", methods=["POST"])
def add_competitor(product_id):
    name = request.form.get("competitor_name", "").strip()
    url = request.form.get("competitor_url", "").strip()

    if not name or not url:
        return redirect(url_for("product_detail", product_id=product_id))

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Insert competitor with NEW status
    cur.execute(
        """
        INSERT INTO competitors
            (product_id, competitor_name, url,
             price_selector, availability_selector,
             last_status, last_error)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (product_id, name, url, None, None, "NEW", None),
    )
    competitor_id = cur.lastrowid

    # Immediate scrape for the new competitor
    price, in_stock, status, error = scrape_competitor(url, None, None)

    # update status
    cur.execute(
        """
        UPDATE competitors
        SET last_status = ?, last_error = ?
        WHERE id = ?
        """,
        (status, error, competitor_id),
    )

    # snapshot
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

    return redirect(url_for("product_detail", product_id=product_id))


@app.route("/products/<int:product_id>/rescrape", methods=["POST"])
def rescrape_product(product_id):
    rescrape_competitors_for_product(product_id)
    return redirect(url_for("product_detail", product_id=product_id))


@app.route("/rescrape-all", methods=["POST"])
def rescrape_all():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT product_id FROM competitors")
    product_ids = [row[0] for row in cur.fetchall()]
    conn.close()

    for pid in product_ids:
        rescrape_competitors_for_product(pid)

    return redirect(url_for("dashboard"))


# ---------- New: discover from image ----------

@app.route("/products/<int:product_id>/discover", methods=["GET", "POST"])
def discover_product_competitors(product_id):
    product, competitors = get_product_and_competitors(product_id)
    if product is None:
        abort(404)

    suggestions = []
    error_msg = None

    if request.method == "POST":
        file = request.files.get("image")
        if not file or file.filename == "":
            error_msg = "Please upload an image file."
        else:
            image_bytes = file.read()
            suggestions = discover_competitors_from_image(product, image_bytes)

    return render_template(
        "discover_competitors.html",
        product=product,
        competitors=competitors,
        suggestions=suggestions,
        error_msg=error_msg,
    )


@app.route("/products/<int:product_id>/discover/save", methods=["POST"])
def save_discovered_competitors(product_id):
    product, _ = get_product_and_competitors(product_id)
    if product is None:
        abort(404)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    selected_indices = request.form.getlist("selected")

    for idx in selected_indices:
        name = request.form.get(f"name_{idx}", "").strip()
        url = request.form.get(f"url_{idx}", "").strip()
        if not name or not url:
            continue

        # Insert competitor with NEW status
        cur.execute(
            """
            INSERT INTO competitors
                (product_id, competitor_name, url,
                 price_selector, availability_selector,
                 last_status, last_error)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (product_id, name, url, None, None, "NEW", None),
        )
        competitor_id = cur.lastrowid

        # Scrape immediately
        price, in_stock, status, error = scrape_competitor(url, None, None)

        cur.execute(
            """
            UPDATE competitors
            SET last_status = ?, last_error = ?
            WHERE id = ?
            """,
            (status, error, competitor_id),
        )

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

    return redirect(url_for("product_detail", product_id=product_id))

@app.route("/export-suggestions")
def export_suggestions():
    suggestions = get_suggestions()

    output = StringIO()
    writer = csv.writer(output)

    # header row
    writer.writerow([
        "product_name",
        "my_price",
        "min_competitor",
        "max_competitor",
        "avg_competitor",
        "action",
        "detail",
    ])

    # data rows
    for s in suggestions:
        writer.writerow([
            s["product_name"],
            f"{s['my_price']:.2f}",
            f"{s['min_price']:.2f}",
            f"{s['max_price']:.2f}",
            f"{s['avg_price']:.2f}",
            s["action"],
            s["detail"],
        ])

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=pricing_suggestions.csv"
        },
    )

if __name__ == "__main__":
    app.run(debug=True)
