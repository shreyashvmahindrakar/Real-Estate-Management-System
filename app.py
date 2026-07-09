import os
import sqlite3
from pathlib import Path
from functools import wraps
import re

import pandas as pd
from flask import (
    Flask,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "property_management.db"

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "dev-secret-key-change-me")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS properties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            bhk INTEGER NOT NULL,
            furnishing_type TEXT NOT NULL,
            rent INTEGER NOT NULL,
            locality TEXT NOT NULL,
            description TEXT DEFAULT '',
            image_url TEXT DEFAULT '',
            parking INTEGER DEFAULT 0,
            pet_friendly INTEGER DEFAULT 0,
            floor_number INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Available',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL
        );
        """
    )
    db.execute(
        "INSERT OR IGNORE INTO admins (id, username, password) VALUES (1, 'admin', 'admin123')"
    )
    db.commit()


def _safe_int(value, default=0):
    try:
        if pd.isna(value):
            return default
        return int(value)
    except Exception:
        return default


def _safe_str(value, default=""):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return default
    return str(value).strip()


def _parse_bhk(value):
    text = _safe_str(value, "")
    match = re.search(r"(\d+)", text)
    if match:
        return int(match.group(1))
    return _safe_int(value, 1)


def _parse_money(value):
    text = _safe_str(value, "").lower().replace(",", "").replace(" ", "")
    if not text:
        return 0
    text = text.replace("rs.", "").replace("rs", "").replace("₹", "")
    match = re.match(r"^(\d+(\.\d+)?)([a-z]+)?$", text)
    if not match:
        return _safe_int(value, 0)
    amount = float(match.group(1))
    suffix = match.group(3) or ""
    if suffix == "k":
        amount *= 1000
    elif suffix == "l":
        amount *= 100000
    return int(amount)


def _normalize_furnishing(value):
    text = _safe_str(value, "").lower()
    if "fully" in text or text == "furnished":
        return "Furnished"
    if "semi" in text:
        return "Semi-Furnished"
    return "Unfurnished"


def _normalize_status(raw_status):
    status = _safe_str(raw_status, "Available").lower()
    if status in {"rented", "rented out", "unavailable"}:
        return "Rented"
    return "Available"


def import_from_xlsx_if_needed(force=False):
    db = get_db()
    current_count = db.execute("SELECT COUNT(*) as c FROM properties").fetchone()["c"]
    if current_count > 0 and not force:
        return

    candidates = list(BASE_DIR.glob("*.xlsx")) + list((BASE_DIR / "data").glob("*.xlsx"))
    if not candidates:
        return

    xlsx_path = candidates[0]
    workbook = pd.ExcelFile(xlsx_path)
    sheet_frames = []
    for sheet_name in workbook.sheet_names:
        current = pd.read_excel(xlsx_path, sheet_name=sheet_name)
        current = current.dropna(how="all")
        if not current.empty:
            sheet_frames.append(current)
    if not sheet_frames:
        return
    df = pd.concat(sheet_frames, ignore_index=True).drop_duplicates()
    columns = {col.lower().strip(): col for col in df.columns}

    def get_col(*names):
        for n in names:
            if n in columns:
                return columns[n]
        return None

    title_col = get_col("society", "title", "name")
    bhk_col = get_col("bhk")
    furnish_col = get_col("furnishing", "furnishing_type", "furnishing type", "furnishing ")
    rent_col = get_col("rent", "price", "rent ")
    locality_col = get_col("area", "locality", "location")
    desc_col = get_col("description", "desc")
    remarks_col = get_col("remarks")
    status_col = get_col("status")
    parking_col = get_col("covered parking", "parking")
    pet_col = get_col("pet_friendly", "pet friendly")
    floor_col = get_col("floor", "floor_number", "floor number")

    db.execute("DELETE FROM properties")

    rows_to_insert = []
    seen_keys = set()
    for _, row in df.iterrows():
        title = _safe_str(row.get(title_col), "Property Listing")
        bhk = _parse_bhk(row.get(bhk_col))
        furnishing = _normalize_furnishing(row.get(furnish_col))
        rent = _parse_money(row.get(rent_col))
        locality = _safe_str(row.get(locality_col), "Unknown")
        description = _safe_str(row.get(desc_col), "") or _safe_str(row.get(remarks_col), "")
        status = _normalize_status(row.get(status_col))
        parking_raw = _safe_str(row.get(parking_col), "")
        parking = 1 if parking_raw.isdigit() and int(parking_raw) > 0 else (1 if parking_raw.lower() in {"yes", "y"} else 0)
        pet_friendly = 1 if _safe_int(row.get(pet_col), 0) > 0 else 0
        floor_number = _parse_bhk(row.get(floor_col))

        # Drop fully broken rows but keep partial rows present in source dataset.
        if bhk <= 0 or not title or not locality:
            continue
        if bhk > 6:
            continue
        if rent < 0:
            rent = 0

        dedupe_key = (title.lower(), locality.lower(), bhk, rent)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        rows_to_insert.append(
            (
                title,
                bhk,
                furnishing,
                rent,
                locality,
                description,
                "",
                parking,
                pet_friendly,
                floor_number,
                status,
            )
        )

    db.executemany(
        """
        INSERT INTO properties
        (title, bhk, furnishing_type, rent, locality, description, image_url, parking, pet_friendly, floor_number, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows_to_insert,
    )
    db.commit()


def _property_payload_from_form():
    title = request.form.get("title", "").strip()
    locality = request.form.get("locality", "").strip()
    furnishing_type = request.form.get("furnishing_type", "").strip()
    status = request.form.get("status", "Available").strip()
    description = request.form.get("description", "").strip()

    try:
        bhk = int(request.form.get("bhk", "0"))
        rent = int(request.form.get("rent", "0"))
        floor_number = int(request.form.get("floor_number", "0") or 0)
    except ValueError:
        return None, "BHK, rent and floor must be valid numbers."

    if not title or not locality:
        return None, "Title and locality are required."
    if bhk <= 0 or bhk > 6:
        return None, "BHK must be between 1 and 6."
    if rent <= 0:
        return None, "Rent must be greater than 0."
    if furnishing_type not in {"Furnished", "Semi-Furnished", "Unfurnished"}:
        return None, "Invalid furnishing type."
    if status not in {"Available", "Rented"}:
        return None, "Invalid property status."

    payload = (
        title,
        bhk,
        furnishing_type,
        rent,
        locality,
        description,
        "",
        1 if request.form.get("parking") == "on" else 0,
        1 if request.form.get("pet_friendly") == "on" else 0,
        floor_number,
        status,
    )
    return payload, None


def require_admin(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)

    return wrapped


@app.route("/")
def index():
    db = get_db()
    filters = []
    params = []

    bhk = request.args.get("bhk", "").strip()
    furnishing = request.args.get("furnishing", "").strip()
    locality = request.args.get("locality", "").strip()
    rent_range = request.args.get("rent_range", "").strip()
    sort = request.args.get("sort", "").strip()

    filters.append("status = 'Available'")

    if bhk:
        filters.append("bhk = ?")
        params.append(int(bhk))
    if furnishing:
        filters.append("furnishing_type = ?")
        params.append(furnishing)
    if locality:
        filters.append("locality = ?")
        params.append(locality)
    if rent_range:
        min_rent, max_rent = rent_range.split("-")
        filters.append("rent BETWEEN ? AND ?")
        params.extend([int(min_rent), int(max_rent)])

    where_clause = " AND ".join(filters)
    order_by = "rent ASC" if sort == "low_to_high" else "rent DESC" if sort == "high_to_low" else "created_at DESC"

    properties = db.execute(
        f"SELECT * FROM properties WHERE {where_clause} ORDER BY {order_by}", params
    ).fetchall()

    localities = db.execute(
        "SELECT DISTINCT locality FROM properties WHERE status='Available' ORDER BY locality"
    ).fetchall()

    return render_template(
        "index.html",
        properties=properties,
        localities=[row["locality"] for row in localities],
        selected={"bhk": bhk, "furnishing": furnishing, "locality": locality, "rent_range": rent_range, "sort": sort},
    )


@app.route("/property/<int:property_id>")
def property_details(property_id):
    db = get_db()
    property_row = db.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
    if not property_row:
        return "Property not found", 404
    return render_template("property_details.html", property_row=property_row)


@app.route("/contact", methods=["POST"])
def contact():
    flash("Enquiry submitted. Admin will contact you soon.", "success")
    return redirect(request.referrer or url_for("index"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        db = get_db()
        admin = db.execute(
            "SELECT * FROM admins WHERE username = ? AND password = ?",
            (username, password),
        ).fetchone()
        if admin:
            session["admin_logged_in"] = True
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin credentials", "error")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
@require_admin
def admin_dashboard():
    db = get_db()

    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    bhk = request.args.get("bhk", "").strip()
    locality = request.args.get("locality", "").strip()
    sort = request.args.get("sort", "").strip()

    filters = []
    params = []
    if q:
        filters.append("(title LIKE ? OR locality LIKE ? OR description LIKE ?)")
        like_q = f"%{q}%"
        params.extend([like_q, like_q, like_q])
    if status in {"Available", "Rented"}:
        filters.append("status = ?")
        params.append(status)
    if bhk.isdigit():
        filters.append("bhk = ?")
        params.append(int(bhk))
    if locality:
        filters.append("locality = ?")
        params.append(locality)

    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
    if sort == "rent_low":
        order_by = "ORDER BY rent ASC"
    elif sort == "rent_high":
        order_by = "ORDER BY rent DESC"
    else:
        order_by = "ORDER BY created_at DESC"

    properties = db.execute(
        f"SELECT * FROM properties {where_clause} {order_by}",
        params,
    ).fetchall()

    all_properties = db.execute("SELECT status FROM properties").fetchall()
    total = len(all_properties)
    available = len([p for p in all_properties if p["status"] == "Available"])
    rented = total - available
    localities = db.execute("SELECT DISTINCT locality FROM properties ORDER BY locality").fetchall()

    return render_template(
        "admin_dashboard.html",
        properties=properties,
        stats={"total": total, "available": available, "rented": rented},
        localities=[row["locality"] for row in localities],
        selected={"q": q, "status": status, "bhk": bhk, "locality": locality, "sort": sort},
    )


@app.route("/admin/property/new", methods=["GET", "POST"])
@require_admin
def add_property():
    if request.method == "POST":
        payload, error = _property_payload_from_form()
        if error:
            flash(error, "error")
            return render_template("admin_property_form.html", property_row=None)
        db = get_db()
        db.execute(
            """
            INSERT INTO properties
            (title, bhk, furnishing_type, rent, locality, description, image_url, parking, pet_friendly, floor_number, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        db.commit()
        flash("Property added successfully.", "success")
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_property_form.html", property_row=None)


@app.route("/admin/property/<int:property_id>/edit", methods=["GET", "POST"])
@require_admin
def edit_property(property_id):
    db = get_db()
    property_row = db.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
    if not property_row:
        return "Property not found", 404

    if request.method == "POST":
        payload, error = _property_payload_from_form()
        if error:
            flash(error, "error")
            return render_template("admin_property_form.html", property_row=property_row)
        db.execute(
            """
            UPDATE properties
            SET title=?, bhk=?, furnishing_type=?, rent=?, locality=?, description=?, image_url=?, parking=?, pet_friendly=?, floor_number=?, status=?
            WHERE id=?
            """,
            payload + (property_id,),
        )
        db.commit()
        flash("Property updated successfully.", "success")
        return redirect(url_for("admin_dashboard"))

    return render_template("admin_property_form.html", property_row=property_row)


@app.route("/admin/property/<int:property_id>/delete", methods=["POST"])
@require_admin
def delete_property(property_id):
    db = get_db()
    db.execute("DELETE FROM properties WHERE id = ?", (property_id,))
    db.commit()
    flash("Property deleted.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/property/<int:property_id>/toggle-status", methods=["POST"])
@require_admin
def toggle_property_status(property_id):
    db = get_db()
    property_row = db.execute("SELECT status FROM properties WHERE id = ?", (property_id,)).fetchone()
    if not property_row:
        return "Property not found", 404

    new_status = "Rented" if property_row["status"] == "Available" else "Available"
    db.execute("UPDATE properties SET status = ? WHERE id = ?", (new_status, property_id))
    db.commit()
    flash(f"Property marked as {new_status}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/reload-data", methods=["POST"])
@require_admin
def admin_reload_data():
    import_from_xlsx_if_needed(force=True)
    flash("Data reloaded from Excel file.", "success")
    return redirect(url_for("admin_dashboard"))


with app.app_context():
    init_db()
    import_from_xlsx_if_needed()


if __name__ == "__main__":
    app.run(debug=True)
