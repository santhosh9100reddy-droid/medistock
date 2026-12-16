"""MediStock - Smart Medical Inventory Management System (Flask + SQLite / AWS)."""

import csv
import io
import json
import logging
import math
import re
from datetime import date, datetime, timedelta
from io import BytesIO
from urllib.parse import urlsplit

from flask import (
    Flask,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_wtf.csrf import CSRFError, CSRFProtect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from werkzeug.security import check_password_hash, generate_password_hash

from alert_scheduler import start_background_scheduler
from aws_services import (
    build_alert_digest,
    get_aws_status,
    publish_sns_alert,
    upload_bytes_to_s3,
)
from config import Config
from email_alerts import is_smtp_configured, send_digest_email
from storage import get_store

logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_REGEX = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")

STANDARD_CATEGORIES = [
    "Tablet",
    "Capsule",
    "Syrup",
    "Injection",
    "Ointment",
    "Drops",
    "Inhaler",
    "Other",
]

STANDARD_UNITS = [
    "Units",
    "Tablets",
    "Capsules",
    "Strips",
    "Bottles",
    "Vials",
    "Tubes",
    "Boxes",
    "Inhalers",
]

MOVEMENT_TYPES = [
    "Initial Stock",
    "Stock Added",
    "Stock Removed",
    "Stock Adjustment",
]


class User(UserMixin):
    """Authenticated administrator user model for Flask-Login."""

    def __init__(
        self,
        user_id,
        full_name,
        username,
        email,
        password_hash,
        expiry_warning_days=30,
        default_reorder_level=10,
        auto_email_alerts=0,
        created_at=None,
        updated_at=None,
    ):
        self.id = str(user_id)
        self.full_name = full_name or username
        self.username = username
        self.email = email
        self.password_hash = password_hash
        self.expiry_warning_days = int(expiry_warning_days) if expiry_warning_days is not None else 30
        self.default_reorder_level = int(default_reorder_level) if default_reorder_level is not None else 10
        self.auto_email_alerts = bool(int(auto_email_alerts or 0))
        self.created_at = created_at
        self.updated_at = updated_at

    @property
    def initials(self):
        """Return 1-2 uppercase initials for user avatar display."""
        display = (self.full_name or self.username or "A").strip()
        parts = [p for p in display.split() if p]
        if len(parts) >= 2:
            return (parts[0][0] + parts[1][0]).upper()
        return display[:2].upper()


def _dict_to_user(row):
    """Convert a user dictionary into a User instance."""
    if not row:
        return None
    return User(
        user_id=row["id"],
        full_name=row.get("full_name") or row["username"],
        username=row["username"],
        email=row["email"],
        password_hash=row["password_hash"],
        expiry_warning_days=row.get("expiry_warning_days", 30),
        default_reorder_level=row.get("default_reorder_level", 10),
        auto_email_alerts=row.get("auto_email_alerts", 0),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _is_safe_redirect_url(target):
    """Verify redirect targets are local relative URLs to prevent open redirects."""
    if not target:
        return False
    parsed = urlsplit(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def _validate_password_strength(password):
    """Validate minimum password security criteria."""
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        return "Password must include at least one letter and one number."
    return None


def classify_medicine(row, warning_days=30, today=None):
    """Enrich a medicine record with dynamic stock and expiry classifications."""
    today = today or date.today()
    warning_cutoff = today + timedelta(days=warning_days)

    item = dict(row)
    qty = int(item.get("quantity", 0))
    reorder = int(item.get("reorder_level", 10))
    price = float(item.get("unit_price", 0.0) or 0.0)

    if qty == 0:
        stock_status = "Out of Stock"
        stock_badge = "out"
        stock_key = "out_of_stock"
    elif qty <= reorder:
        stock_status = "Low Stock"
        stock_badge = "low"
        stock_key = "low_stock"
    else:
        stock_status = "In Stock"
        stock_badge = "in-stock"
        stock_key = "in_stock"

    try:
        exp_date = date.fromisoformat(item["expiry_date"])
        days_to_expiry = (exp_date - today).days
        if exp_date < today:
            expiry_status = "Expired"
            expiry_badge = "expired"
            expiry_key = "expired"
        elif exp_date <= warning_cutoff:
            expiry_status = "Expiring Soon"
            expiry_badge = "expiring"
            expiry_key = "expiring_soon"
        else:
            expiry_status = "Valid"
            expiry_badge = "valid"
            expiry_key = "valid"
    except (ValueError, TypeError):
        days_to_expiry = None
        expiry_status = "Unknown"
        expiry_badge = "neutral"
        expiry_key = "unknown"

    suggested_replenishment = max((reorder * 2) - qty, reorder) if qty <= reorder else 0
    stock_ratio = min(100, int((qty / max(reorder * 2, 1)) * 100)) if qty > 0 else 0

    item["stock_status"] = stock_status
    item["stock_badge"] = stock_badge
    item["stock_key"] = stock_key
    item["expiry_status"] = expiry_status
    item["expiry_badge"] = expiry_badge
    item["expiry_key"] = expiry_key
    item["days_to_expiry"] = days_to_expiry
    item["suggested_replenishment"] = suggested_replenishment
    item["restock_cost"] = round(suggested_replenishment * price, 2)
    item["stock_ratio"] = stock_ratio
    item["total_value"] = round(qty * price, 2)
    return item


def _parse_and_validate_medicine(form, require_non_expired=True):
    """Validate medicine creation/update form data and return (cleaned_data, error_message)."""
    name = form.get("name", "").strip()
    category = form.get("category", "").strip()
    manufacturer = form.get("manufacturer", "").strip()
    batch_number = form.get("batch_number", "").strip()
    quantity_raw = form.get("quantity", "").strip()
    reorder_raw = form.get("reorder_level", "").strip()
    unit_price_raw = form.get("unit_price", "0").strip() or "0"
    unit = form.get("unit", "Units").strip() or "Units"
    storage_location = form.get("storage_location", "").strip()
    manufacturing_date_raw = form.get("manufacturing_date", "").strip()
    expiry_date_raw = form.get("expiry_date", "").strip()
    description = form.get("description", "").strip()

    cleaned = {
        "name": name,
        "category": category,
        "manufacturer": manufacturer,
        "batch_number": batch_number,
        "quantity": quantity_raw,
        "reorder_level": reorder_raw,
        "unit_price": unit_price_raw,
        "unit": unit,
        "storage_location": storage_location,
        "manufacturing_date": manufacturing_date_raw,
        "expiry_date": expiry_date_raw,
        "description": description,
    }

    if not name or not category or not batch_number or not expiry_date_raw:
        return cleaned, "Medicine name, category, batch number, and expiry date are required."

    if len(name) > 120 or len(batch_number) > 60 or len(manufacturer) > 120 or len(unit) > 30 or len(storage_location) > 80:
        return cleaned, "One or more text fields exceed the maximum allowed length."

    try:
        quantity = int(quantity_raw)
        if quantity < 0:
            return cleaned, "Quantity cannot be negative."
    except (ValueError, TypeError):
        return cleaned, "Quantity must be a valid whole number."

    try:
        reorder_level = int(reorder_raw)
        if reorder_level < 0:
            return cleaned, "Reorder level cannot be negative."
    except (ValueError, TypeError):
        return cleaned, "Reorder level must be a valid whole number."

    try:
        unit_price = round(float(unit_price_raw), 2)
        if unit_price < 0:
            return cleaned, "Unit price cannot be negative."
    except (ValueError, TypeError):
        return cleaned, "Unit price must be a valid numeric amount."

    try:
        expiry_dt = date.fromisoformat(expiry_date_raw)
    except (ValueError, TypeError):
        return cleaned, "Please provide a valid expiry date."

    today = date.today()
    if require_non_expired and expiry_dt < today:
        return cleaned, "Expiry date cannot be in the past when adding a new medicine."

    manufacturing_dt = None
    if manufacturing_date_raw:
        try:
            manufacturing_dt = date.fromisoformat(manufacturing_date_raw)
        except (ValueError, TypeError):
            return cleaned, "Please provide a valid manufacturing date."

        if manufacturing_dt > today:
            return cleaned, "Manufacturing date cannot be in the future."
        if manufacturing_dt > expiry_dt:
            return cleaned, "Manufacturing date must be earlier than or equal to the expiry date."

    cleaned.update({
        "quantity": quantity,
        "reorder_level": reorder_level,
        "unit_price": unit_price,
        "manufacturing_date": manufacturing_dt.isoformat() if manufacturing_dt else None,
        "expiry_date": expiry_dt.isoformat(),
    })
    return cleaned, None


def build_csv_response(filename, headers, rows):
    """Generate a UTF-8 CSV download response with BOM for Excel compatibility."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)

    csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
    response = make_response(csv_bytes)
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    return response


def build_pdf_response(filename, title, subtitle, headers, rows, empty_message):
    """Generate a styled MediStock landscape PDF report download response."""
    pdf_buffer = BytesIO()
    document = SimpleDocTemplate(
        pdf_buffer,
        pagesize=landscape(A4),
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
    )

    styles = getSampleStyleSheet()
    elements = [
        Paragraph(f"MediStock - {title}", styles["Title"]),
        Paragraph(subtitle, styles["Normal"]),
        Spacer(1, 14),
    ]

    table_data = [headers]
    if rows:
        table_data.extend([[str(cell) for cell in row] for row in rows])
    else:
        empty_row = [empty_message] + [""] * (len(headers) - 1)
        table_data.append(empty_row)

    table = Table(table_data, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#138A55")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("PADDING", (0, 0), (-1, -1), 6),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                (
                    "ROWBACKGROUNDS",
                    (0, 1),
                    (-1, -1),
                    [colors.white, colors.HexColor("#F4FAF6")],
                ),
            ]
        )
    )
    elements.append(table)
    document.build(elements)

    response = make_response(pdf_buffer.getvalue())
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Content-Type"] = "application/pdf"
    return response


def create_app(config_object=Config, custom_store=None):
    """Application factory for MediStock (supports SQLite and Amazon DynamoDB)."""
    app = Flask(__name__)
    app.config.from_object(config_object)

    CSRFProtect(app)
    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "Please log in to access MediStock."
    login_manager.login_message_category = "warning"
    login_manager.session_protection = "strong"

    store = custom_store or get_store(app.config)
    app.extensions["medistock_store"] = store
    start_background_scheduler(app, store, classify_medicine)

    @login_manager.user_loader
    def load_user(user_id):
        row = store.get_user_by_id(user_id)
        return _dict_to_user(row)

    @app.context_processor
    def inject_layout_context():
        """Provide real alert counts and brand defaults to the shared base layout."""
        context = {
            "current_year": date.today().year,
            "alert_count": 0,
            "notification_items": [],
        }
        if current_user.is_authenticated:
            rows = store.list_medicines(current_user.id, sort_by="expiry_date", sort_dir="asc")
            today = date.today()
            warning_days = current_user.expiry_warning_days
            notifications = []
            for row in rows:
                item = classify_medicine(row, warning_days=warning_days, today=today)
                if item["expiry_key"] == "expired":
                    notifications.append({
                        "type": "danger",
                        "title": f"{item['name']} expired",
                        "detail": f"Batch {item['batch_number']} · Expired {item['expiry_date']}",
                        "medicine_id": item["id"],
                    })
                elif item["expiry_key"] == "expiring_soon":
                    notifications.append({
                        "type": "warning",
                        "title": f"{item['name']} expiring in {item['days_to_expiry']}d",
                        "detail": f"Batch {item['batch_number']} · Exp {item['expiry_date']}",
                        "medicine_id": item["id"],
                    })
                if item["stock_key"] in ("out_of_stock", "low_stock"):
                    notifications.append({
                        "type": "danger" if item["stock_key"] == "out_of_stock" else "warning",
                        "title": f"{item['name']} ({item['stock_status']})",
                        "detail": f"Qty: {item['quantity']} / Reorder: {item['reorder_level']}",
                        "medicine_id": item["id"],
                    })

            context["alert_count"] = len(notifications)
            context["notification_items"] = notifications[:8]
        return context

    # ------------------------------------------------------------------
    # Authentication Routes
    # ------------------------------------------------------------------
    @app.route("/")
    def home():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        return redirect(url_for("login"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        form_data = {"full_name": "", "username": "", "email": ""}
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            form_data = {"full_name": full_name, "username": username, "email": email}

            if not full_name or not username or not email or not password or not confirm_password:
                flash("Please complete all required registration fields.", "error")
                return render_template("register.html", form_data=form_data)

            if not USERNAME_REGEX.match(username):
                flash(
                    "Username must be 3-30 characters and contain only letters, numbers, dots, underscores, or hyphens.",
                    "error",
                )
                return render_template("register.html", form_data=form_data)

            if not EMAIL_REGEX.match(email):
                flash("Please enter a valid email address.", "error")
                return render_template("register.html", form_data=form_data)

            password_error = _validate_password_strength(password)
            if password_error:
                flash(password_error, "error")
                return render_template("register.html", form_data=form_data)

            if password != confirm_password:
                flash("Password and confirm password do not match.", "error")
                return render_template("register.html", form_data=form_data)

            try:
                existing_user = store.find_duplicate_user(username, email)
                if existing_user:
                    if existing_user["email"].lower() == email:
                        flash("This email address is already registered.", "error")
                    else:
                        flash("This username is already taken.", "error")
                    return render_template("register.html", form_data=form_data)

                password_hash = generate_password_hash(password)
                store.create_user(full_name, username, email, password_hash)
                flash("Registration successful! You can now log in.", "success")
                return redirect(url_for("login"))
            except Exception as err:
                logger.exception("Error during registration: %s", err)
                flash("Unable to create account right now. Please try again.", "error")

        return render_template("register.html", form_data=form_data)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        identifier = ""
        if request.method == "POST":
            identifier = request.form.get("identifier", "").strip()
            password = request.form.get("password", "")
            remember_me = request.form.get("remember_me") == "on"

            if not identifier or not password:
                flash("Please enter both your username/email and password.", "error")
                return render_template("login.html", identifier=identifier)

            row = store.get_user_by_identifier(identifier)
            if row and check_password_hash(row["password_hash"], password):
                account = _dict_to_user(row)
                login_user(account, remember=remember_me)
                next_url = request.args.get("next")
                if _is_safe_redirect_url(next_url):
                    return redirect(next_url)
                return redirect(url_for("dashboard"))

            flash("Invalid username/email or password.", "error")

        return render_template("login.html", identifier=identifier)

    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        logout_user()
        flash("You have been logged out securely.", "success")
        return redirect(url_for("login"))

    # ------------------------------------------------------------------
    # Dashboard & Medicine Management
    # ------------------------------------------------------------------
    @app.route("/dashboard")
    @login_required
    def dashboard():
        search_query = request.args.get("q", "").strip()
        category_filter = request.args.get("category", "").strip()
        stock_filter = request.args.get("stock_status", "all").strip()
        expiry_filter = request.args.get("expiry_status", "all").strip()
        sort_by = request.args.get("sort", "updated_at").strip()
        sort_dir = request.args.get("dir", "desc").strip().lower()
        if sort_by not in ("updated_at", "name", "quantity", "expiry_date", "unit_price"):
            sort_by = "updated_at"
        if sort_dir not in ("asc", "desc"):
            sort_dir = "desc"
        try:
            page = max(1, int(request.args.get("page", 1)))
        except (ValueError, TypeError):
            page = 1

        all_rows = store.list_medicines(current_user.id)
        filtered_rows = store.list_medicines(
            current_user.id,
            search_query=search_query,
            category=category_filter,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )

        today = date.today()
        warning_days = current_user.expiry_warning_days

        all_classified = [classify_medicine(r, warning_days=warning_days, today=today) for r in all_rows]
        total_medicines = len(all_classified)
        total_stock_units = sum(item["quantity"] for item in all_classified)
        total_inventory_value = round(sum(item["total_value"] for item in all_classified), 2)

        in_stock_items = [m for m in all_classified if m["stock_key"] == "in_stock"]
        low_stock_items = [m for m in all_classified if m["stock_key"] == "low_stock"]
        out_of_stock_items = [m for m in all_classified if m["stock_key"] == "out_of_stock"]
        attention_stock_items = sorted(
            low_stock_items + out_of_stock_items,
            key=lambda x: (x["quantity"], x["name"].lower()),
        )

        expiring_soon_items = sorted(
            [m for m in all_classified if m["expiry_key"] == "expiring_soon"],
            key=lambda x: x["expiry_date"],
        )
        expired_items = sorted(
            [m for m in all_classified if m["expiry_key"] == "expired"],
            key=lambda x: x["expiry_date"],
        )
        valid_items = [m for m in all_classified if m["expiry_key"] == "valid"]

        category_totals = {}
        available_categories = set(STANDARD_CATEGORIES)
        for item in all_classified:
            cat = item["category"]
            available_categories.add(cat)
            category_totals[cat] = category_totals.get(cat, 0) + item["quantity"]

        category_labels = sorted(category_totals.keys())
        category_quantities = [category_totals[k] for k in category_labels]

        filtered_classified = [classify_medicine(r, warning_days=warning_days, today=today) for r in filtered_rows]
        if stock_filter in ("in_stock", "low_stock", "out_of_stock"):
            filtered_classified = [m for m in filtered_classified if m["stock_key"] == stock_filter]
        if expiry_filter in ("valid", "expiring_soon", "expired"):
            filtered_classified = [m for m in filtered_classified if m["expiry_key"] == expiry_filter]

        per_page = app.config.get("ITEMS_PER_PAGE", 10)
        total_filtered = len(filtered_classified)
        total_pages = max(1, math.ceil(total_filtered / per_page))
        page = min(page, total_pages)
        start = (page - 1) * per_page
        paginated_medicines = filtered_classified[start : start + per_page]

        return render_template(
            "index.html",
            medicines=paginated_medicines,
            total_medicines=total_medicines,
            total_stock_units=total_stock_units,
            total_inventory_value=total_inventory_value,
            low_stock_count=len(low_stock_items),
            out_of_stock_count=len(out_of_stock_items),
            expiring_soon_count=len(expiring_soon_items),
            expired_count=len(expired_items),
            valid_count=len(valid_items),
            attention_stock_items=attention_stock_items,
            expiring_soon_items=expiring_soon_items,
            expired_items=expired_items,
            category_labels=category_labels,
            category_quantities=category_quantities,
            stock_dist_counts=[len(in_stock_items), len(low_stock_items), len(out_of_stock_items)],
            available_categories=sorted(available_categories),
            search_query=search_query,
            category_filter=category_filter,
            stock_filter=stock_filter,
            expiry_filter=expiry_filter,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            total_pages=total_pages,
            total_filtered=total_filtered,
            warning_days=warning_days,
        )

    @app.route("/add-medicine", methods=["GET", "POST"])
    @login_required
    def add_medicine():
        form_data = {
            "name": "",
            "category": "Tablet",
            "manufacturer": "",
            "batch_number": "",
            "quantity": "",
            "reorder_level": current_user.default_reorder_level,
            "unit_price": "0.00",
            "unit": "Units",
            "storage_location": "",
            "manufacturing_date": "",
            "expiry_date": "",
            "description": "",
        }

        if request.method == "POST":
            cleaned, error = _parse_and_validate_medicine(request.form, require_non_expired=True)
            if error:
                flash(error, "error")
                return render_template(
                    "add_medicine.html",
                    form_data=cleaned,
                    categories=STANDARD_CATEGORIES,
                    units=STANDARD_UNITS,
                )

            try:
                store.create_medicine(current_user.id, cleaned)
                flash(f"Medicine '{cleaned['name']}' added successfully!", "success")
                return redirect(url_for("dashboard"))
            except Exception as err:
                logger.exception("Error adding medicine: %s", err)
                flash("Could not save medicine due to a database error.", "error")
                return render_template(
                    "add_medicine.html",
                    form_data=cleaned,
                    categories=STANDARD_CATEGORIES,
                    units=STANDARD_UNITS,
                )

        return render_template(
            "add_medicine.html",
            form_data=form_data,
            categories=STANDARD_CATEGORIES,
            units=STANDARD_UNITS,
        )

    @app.route("/edit-medicine/<medicine_id>", methods=["GET", "POST"])
    @login_required
    def edit_medicine(medicine_id):
        medicine = store.get_medicine(current_user.id, medicine_id)
        if not medicine:
            flash("Medicine record not found.", "error")
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            cleaned, error = _parse_and_validate_medicine(request.form, require_non_expired=False)
            movement_choice = request.form.get("movement_type", "auto").strip()
            notes = request.form.get("notes", "").strip()

            if error:
                flash(error, "error")
                cleaned["id"] = medicine_id
                return render_template(
                    "edit_medicine.html",
                    medicine=cleaned,
                    categories=STANDARD_CATEGORIES,
                    units=STANDARD_UNITS,
                    notes=notes,
                )

            try:
                store.update_medicine(
                    current_user.id,
                    medicine_id,
                    cleaned,
                    movement_choice=movement_choice,
                    notes=notes,
                )
                flash(f"Medicine '{cleaned['name']}' updated successfully!", "success")
                return redirect(url_for("dashboard"))
            except Exception as err:
                logger.exception("Error updating medicine %s: %s", medicine_id, err)
                flash("Unable to update medicine record.", "error")
                return redirect(url_for("dashboard"))

        return render_template(
            "edit_medicine.html",
            medicine=medicine,
            categories=STANDARD_CATEGORIES,
            units=STANDARD_UNITS,
            notes="",
        )

    @app.route("/api/medicine/<medicine_id>")
    @login_required
    def get_medicine_detail(medicine_id):
        """Return JSON medicine details and recent movements for the dashboard drawer."""
        row = store.get_medicine(current_user.id, medicine_id)
        if not row:
            return jsonify({"error": "Medicine not found"}), 404

        movements = store.get_medicine_movements(current_user.id, medicine_id, limit=6)
        classified = classify_medicine(row, warning_days=current_user.expiry_warning_days)
        return jsonify({"medicine": classified, "movements": movements})

    @app.route("/adjust-stock/<medicine_id>", methods=["POST"])
    @login_required
    def adjust_stock(medicine_id):
        """Perform an atomic quick stock adjustment (add, dispense, or set exact count)."""
        action_type = request.form.get("action_type", "").strip()
        amount_raw = request.form.get("amount", "").strip()
        notes = request.form.get("notes", "").strip()

        try:
            amount = int(amount_raw)
            if amount < 0:
                raise ValueError
        except (ValueError, TypeError):
            flash("Please enter a valid non-negative whole number for stock adjustment.", "error")
            return redirect(url_for("dashboard"))

        medicine = store.get_medicine(current_user.id, medicine_id)
        if not medicine:
            flash("Medicine record not found.", "error")
            return redirect(url_for("dashboard"))

        prev_qty = int(medicine["quantity"])
        if action_type == "add":
            if amount == 0:
                flash("Quantity to add must be greater than zero.", "warning")
                return redirect(url_for("dashboard"))
            new_qty = prev_qty + amount
            movement_type = "Stock Added"
            default_note = "Quick restock from dashboard"
        elif action_type == "remove":
            if amount == 0:
                flash("Quantity to dispense must be greater than zero.", "warning")
                return redirect(url_for("dashboard"))
            new_qty = prev_qty - amount
            if new_qty < 0:
                flash(f"Cannot dispense {amount} units; only {prev_qty} units available.", "error")
                return redirect(url_for("dashboard"))
            movement_type = "Stock Removed"
            default_note = "Quick stock dispense from dashboard"
        elif action_type == "set":
            new_qty = amount
            movement_type = "Stock Adjustment"
            default_note = "Exact stock count reconciliation"
        else:
            flash("Invalid stock adjustment action.", "error")
            return redirect(url_for("dashboard"))

        if new_qty == prev_qty:
            flash("Stock quantity did not change.", "warning")
            return redirect(url_for("dashboard"))

        try:
            store.adjust_medicine_stock(
                current_user.id,
                medicine_id,
                new_qty,
                movement_type,
                notes or default_note,
            )
            flash(f"Stock updated for '{medicine['name']}': {prev_qty} → {new_qty}.", "success")
        except Exception as err:
            logger.exception("Error adjusting stock for medicine %s: %s", medicine_id, err)
            flash("Unable to adjust stock due to a database error.", "error")

        return redirect(url_for("dashboard"))

    @app.route("/import-template-csv")
    @login_required
    def import_template_csv():
        """Download a ready-to-fill CSV template for bulk importing medicines."""
        headers = [
            "name",
            "category",
            "manufacturer",
            "batch_number",
            "quantity",
            "reorder_level",
            "unit_price",
            "unit",
            "storage_location",
            "manufacturing_date",
            "expiry_date",
            "description",
        ]
        future_exp = (date.today() + timedelta(days=365)).isoformat()
        mfg_date = date.today().isoformat()
        sample_rows = [
            [
                "Paracetamol 500mg",
                "Tablet",
                "Cipla Ltd.",
                "PCM-2026-A",
                120,
                25,
                2.50,
                "Strips",
                "Shelf A-1",
                mfg_date,
                future_exp,
                "Analgesic and antipyretic tablets",
            ]
        ]
        return build_csv_response("medistock_import_template.csv", headers, sample_rows)

    @app.route("/import-csv", methods=["POST"])
    @login_required
    def import_csv():
        """Validate and bulk-import medicines from an uploaded CSV file inside a transaction."""
        uploaded = request.files.get("csv_file")
        if not uploaded or not uploaded.filename:
            flash("Please choose a CSV file to import.", "error")
            return redirect(url_for("dashboard"))

        if not uploaded.filename.lower().endswith(".csv"):
            flash("Invalid file format. Please upload a .csv file.", "error")
            return redirect(url_for("dashboard"))

        raw_bytes = uploaded.read(2 * 1024 * 1024 + 1)
        if len(raw_bytes) > 2 * 1024 * 1024:
            flash("CSV file is too large (maximum 2 MB).", "error")
            return redirect(url_for("dashboard"))

        try:
            text_content = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("CSV file must be UTF-8 encoded.", "error")
            return redirect(url_for("dashboard"))

        reader = csv.DictReader(io.StringIO(text_content))
        if not reader.fieldnames:
            flash("CSV file is empty or missing column headers.", "error")
            return redirect(url_for("dashboard"))

        required_cols = {"name", "category", "batch_number", "quantity", "expiry_date"}
        normalized_fields = {f.strip().lower() for f in reader.fieldnames if f}
        missing_cols = required_cols - normalized_fields
        if missing_cols:
            flash(f"CSV is missing required columns: {', '.join(sorted(missing_cols))}.", "error")
            return redirect(url_for("dashboard"))

        parsed_rows = []
        for row_num, raw_row in enumerate(reader, start=2):
            norm_row = {
                (k.strip().lower() if k else ""): (v.strip() if v else "")
                for k, v in raw_row.items()
            }
            if not any(norm_row.values()):
                continue
            if not norm_row.get("reorder_level"):
                norm_row["reorder_level"] = str(current_user.default_reorder_level)
            cleaned, err = _parse_and_validate_medicine(norm_row, require_non_expired=True)
            if err:
                flash(f"Import aborted on CSV row {row_num}: {err}", "error")
                return redirect(url_for("dashboard"))
            parsed_rows.append(cleaned)

        if not parsed_rows:
            flash("No medicine rows were found in the uploaded CSV file.", "warning")
            return redirect(url_for("dashboard"))

        try:
            count = store.bulk_create_medicines(current_user.id, parsed_rows)
            flash(f"Successfully imported {count} medicine record(s) from CSV!", "success")
        except Exception as err:
            logger.exception("Error during CSV import: %s", err)
            flash("CSV import failed due to a database error.", "error")

        return redirect(url_for("dashboard"))

    @app.route("/delete-medicine/<medicine_id>", methods=["POST"])
    @login_required
    def delete_medicine(medicine_id):
        try:
            deleted = store.delete_medicine(current_user.id, medicine_id)
            if not deleted:
                flash("Medicine record not found.", "error")
            else:
                flash(
                    f"Medicine '{deleted['name']}' deleted safely; stock history preserved.",
                    "success",
                )
        except Exception as err:
            logger.exception("Error deleting medicine %s: %s", medicine_id, err)
            flash("Unable to delete medicine record.", "error")

        return redirect(url_for("dashboard"))

    # ------------------------------------------------------------------
    # Stock Movement History & Exports
    # ------------------------------------------------------------------
    @app.route("/stock-movements")
    @login_required
    def stock_movements():
        search_query = request.args.get("q", "").strip()
        movement_type = request.args.get("movement_type", "").strip()
        try:
            page = max(1, int(request.args.get("page", 1)))
        except (ValueError, TypeError):
            page = 1

        all_movements = store.list_movements(current_user.id, search_query, movement_type)
        per_page = app.config.get("ITEMS_PER_PAGE", 10)
        total_items = len(all_movements)
        total_pages = max(1, math.ceil(total_items / per_page))
        page = min(page, total_pages)
        start = (page - 1) * per_page
        paginated = all_movements[start : start + per_page]

        return render_template(
            "stock_movements.html",
            movements=paginated,
            movement_types=MOVEMENT_TYPES,
            search_query=search_query,
            movement_type=movement_type,
            page=page,
            total_pages=total_pages,
            total_items=total_items,
        )

    @app.route("/export-movements-csv")
    @login_required
    def export_movements_csv():
        search_query = request.args.get("q", "").strip()
        movement_type = request.args.get("movement_type", "").strip()
        movements = store.list_movements(current_user.id, search_query, movement_type)

        headers = [
            "Medicine Name",
            "Batch Number",
            "Movement Type",
            "Previous Qty",
            "Qty Changed",
            "New Qty",
            "Performed By",
            "Notes",
            "Date & Time",
        ]
        rows = [
            [
                m["medicine_name"],
                m["batch_number"],
                m["movement_type"],
                m["previous_quantity"],
                m["quantity_changed"],
                m["new_quantity"],
                m["actor_name"],
                m.get("notes") or "",
                m.get("created_at") or "",
            ]
            for m in movements
        ]
        filename = f"medistock_stock_movements_{date.today().isoformat()}.csv"
        return build_csv_response(filename, headers, rows)

    @app.route("/export-movements-pdf")
    @login_required
    def export_movements_pdf():
        search_query = request.args.get("q", "").strip()
        movement_type = request.args.get("movement_type", "").strip()
        movements = store.list_movements(current_user.id, search_query, movement_type)

        headers = [
            "Medicine",
            "Batch",
            "Type",
            "Prev",
            "Changed",
            "New",
            "User",
            "Date & Time",
        ]
        rows = [
            [
                m["medicine_name"],
                m["batch_number"],
                m["movement_type"],
                m["previous_quantity"],
                m["quantity_changed"],
                m["new_quantity"],
                m["actor_name"],
                m.get("created_at") or "",
            ]
            for m in movements
        ]
        filename = f"medistock_stock_movements_{date.today().isoformat()}.pdf"
        subtitle = f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M')} by {current_user.full_name}"
        return build_pdf_response(
            filename,
            "Stock Movement History",
            subtitle,
            headers,
            rows,
            "No stock movement records found.",
        )

    # ------------------------------------------------------------------
    # Reports & Analytics
    # ------------------------------------------------------------------
    def _build_report_context():
        rows, category_rows, movement_summary, recent_movements = store.get_report_aggregates(
            current_user.id, limit_recent=10
        )

        today = date.today()
        warning_days = current_user.expiry_warning_days
        medicines = [classify_medicine(r, warning_days=warning_days, today=today) for r in rows]

        in_stock = [m for m in medicines if m["stock_key"] == "in_stock"]
        low_stock = [m for m in medicines if m["stock_key"] == "low_stock"]
        out_of_stock = [m for m in medicines if m["stock_key"] == "out_of_stock"]
        low_and_out = sorted(low_stock + out_of_stock, key=lambda x: (x["quantity"], x["name"].lower()))

        expiring_soon = sorted(
            [m for m in medicines if m["expiry_key"] == "expiring_soon"],
            key=lambda x: x["expiry_date"],
        )
        expired = sorted(
            [m for m in medicines if m["expiry_key"] == "expired"],
            key=lambda x: x["expiry_date"],
        )
        valid_stock = [m for m in medicines if m["expiry_key"] == "valid"]

        return {
            "medicines": medicines,
            "category_stock": category_rows,
            "category_labels": [r["category"] for r in category_rows],
            "category_quantities": [r["total_quantity"] for r in category_rows],
            "total_medicines": len(medicines),
            "total_stock": sum(m["quantity"] for m in medicines),
            "total_value": round(sum(m["total_value"] for m in medicines), 2),
            "in_stock_count": len(in_stock),
            "low_stock_count": len(low_stock),
            "out_of_stock_count": len(out_of_stock),
            "low_and_out": low_and_out,
            "total_restock_cost": round(sum(m["restock_cost"] for m in low_and_out), 2),
            "safe_stock_count": len(valid_stock),
            "expiring_soon_count": len(expiring_soon),
            "expired_count": len(expired),
            "expiring_soon": expiring_soon,
            "expired": expired,
            "movement_summary": movement_summary,
            "recent_movements": recent_movements,
            "warning_days": warning_days,
        }

    @app.route("/reports")
    @login_required
    def reports():
        ctx = _build_report_context()
        return render_template("reports.html", **ctx)

    def _get_export_dataset(report_type, ctx):
        """Return (title, filename_prefix, headers, rows, empty_message) for report exports."""
        if report_type == "low_stock":
            headers = ["Medicine Name", "Batch", "Category", "Current Qty", "Reorder Level", "Status", "Suggested Restock", "Est. Cost"]
            rows = [
                [
                    m["name"],
                    m["batch_number"],
                    m["category"],
                    f"{m['quantity']} {m.get('unit', 'Units')}",
                    m["reorder_level"],
                    m["stock_status"],
                    m["suggested_replenishment"],
                    f"{m['restock_cost']:.2f}",
                ]
                for m in ctx["low_and_out"]
            ]
            return "Low & Out of Stock Restock Report", "medistock_low_stock_report", headers, rows, "No low-stock or out-of-stock medicines."

        if report_type == "expiring":
            headers = ["Medicine Name", "Batch", "Category", "Quantity", "Expiry Date", "Days Remaining"]
            rows = [
                [
                    m["name"],
                    m["batch_number"],
                    m["category"],
                    m["quantity"],
                    m["expiry_date"],
                    m["days_to_expiry"],
                ]
                for m in ctx["expiring_soon"]
            ]
            return "Expiring Soon Report", "medistock_expiring_soon_report", headers, rows, "No medicines expiring soon."

        if report_type == "expired":
            headers = ["Medicine Name", "Batch", "Category", "Quantity", "Expiry Date", "Days Overdue"]
            rows = [
                [
                    m["name"],
                    m["batch_number"],
                    m["category"],
                    m["quantity"],
                    m["expiry_date"],
                    abs(m["days_to_expiry"]) if m["days_to_expiry"] is not None else "",
                ]
                for m in ctx["expired"]
            ]
            return "Expired Medicines Report", "medistock_expired_report", headers, rows, "No expired medicines."

        headers = ["Medicine Name", "Batch", "Category", "Manufacturer", "Qty", "Reorder", "Unit Price", "Expiry Date", "Stock Status", "Expiry Status"]
        rows = [
            [
                m["name"],
                m["batch_number"],
                m["category"],
                m.get("manufacturer") or "-",
                m["quantity"],
                m["reorder_level"],
                f"{m['unit_price']:.2f}",
                m["expiry_date"],
                m["stock_status"],
                m["expiry_status"],
            ]
            for m in ctx["medicines"]
        ]
        return "Total Inventory Report", "medistock_inventory_report", headers, rows, "No medicines in inventory."

    @app.route("/export-csv")
    @login_required
    def export_csv():
        report_type = request.args.get("report", "inventory").strip()
        ctx = _build_report_context()
        _, prefix, headers, rows, _ = _get_export_dataset(report_type, ctx)
        return build_csv_response(f"{prefix}_{date.today().isoformat()}.csv", headers, rows)

    @app.route("/export-pdf")
    @login_required
    def export_pdf():
        report_type = request.args.get("report", "inventory").strip()
        ctx = _build_report_context()
        title, prefix, headers, rows, empty_msg = _get_export_dataset(report_type, ctx)
        subtitle = f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M')} by {current_user.full_name}"
        return build_pdf_response(
            f"{prefix}_{date.today().isoformat()}.pdf",
            title,
            subtitle,
            headers,
            rows,
            empty_msg,
        )

    # ------------------------------------------------------------------
    # Profile, Settings & AWS Cloud Actions
    # ------------------------------------------------------------------
    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()

            if not full_name or not username or not email:
                flash("Full name, username, and email are required.", "error")
                return redirect(url_for("profile"))

            if not USERNAME_REGEX.match(username):
                flash(
                    "Username must be 3-30 characters and contain only letters, numbers, dots, underscores, or hyphens.",
                    "error",
                )
                return redirect(url_for("profile"))

            if not EMAIL_REGEX.match(email):
                flash("Please enter a valid email address.", "error")
                return redirect(url_for("profile"))

            duplicate = store.find_duplicate_user(username, email, exclude_user_id=current_user.id)
            if duplicate:
                if duplicate["email"].lower() == email:
                    flash("This email address is already used by another account.", "error")
                else:
                    flash("This username is already taken.", "error")
                return redirect(url_for("profile"))

            try:
                store.update_user_profile(current_user.id, full_name, username, email)
                flash("Profile updated successfully!", "success")
            except Exception as err:
                logger.exception("Error updating profile: %s", err)
                flash("Unable to update profile.", "error")
            return redirect(url_for("profile"))

        user_row = store.get_user_by_id(current_user.id)
        return render_template("profile.html", user=user_row)

    @app.route("/change-password", methods=["GET", "POST"])
    @login_required
    def change_password():
        if request.method == "POST":
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")

            user_row = store.get_user_by_id(current_user.id)
            if not user_row or not check_password_hash(user_row["password_hash"], current_password):
                flash("Current password is incorrect.", "error")
                return redirect(url_for("profile"))

            pw_err = _validate_password_strength(new_password)
            if pw_err:
                flash(pw_err, "error")
                return redirect(url_for("profile"))

            if new_password != confirm_password:
                flash("New password and confirmation do not match.", "error")
                return redirect(url_for("profile"))

            if check_password_hash(user_row["password_hash"], new_password):
                flash("New password must be different from your current password.", "error")
                return redirect(url_for("profile"))

            store.update_user_password(current_user.id, generate_password_hash(new_password))
            flash("Password changed successfully!", "success")
            return redirect(url_for("profile"))

        return redirect(url_for("profile"))

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        if request.method == "POST":
            warning_days_raw = request.form.get("expiry_warning_days", "30").strip()
            reorder_raw = request.form.get("default_reorder_level", "10").strip()
            auto_email_alerts = request.form.get("auto_email_alerts") == "on"

            try:
                warning_days = int(warning_days_raw)
                if not (1 <= warning_days <= 365):
                    raise ValueError
            except ValueError:
                flash("Expiry warning threshold must be between 1 and 365 days.", "error")
                return redirect(url_for("settings"))

            try:
                default_reorder = int(reorder_raw)
                if not (0 <= default_reorder <= 10000):
                    raise ValueError
            except ValueError:
                flash("Default reorder level must be between 0 and 10,000 units.", "error")
                return redirect(url_for("settings"))

            try:
                store.update_user_settings(
                    current_user.id, warning_days, default_reorder, auto_email_alerts
                )
                flash("Monitoring settings saved successfully!", "success")
            except Exception as err:
                logger.exception("Error updating settings: %s", err)
                flash("Unable to save settings.", "error")
            return redirect(url_for("settings"))

        user_row = store.get_user_by_id(current_user.id)
        aws_status = get_aws_status(app.config)
        return render_template(
            "settings.html",
            user=user_row,
            aws_status=aws_status,
            smtp_configured=is_smtp_configured(),
        )

    def _build_backup_payload():
        medicines, movements = store.export_user_backup(current_user.id)
        return {
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "storage_backend": store.backend_name,
            "administrator": {
                "full_name": current_user.full_name,
                "username": current_user.username,
                "email": current_user.email,
                "expiry_warning_days": current_user.expiry_warning_days,
                "default_reorder_level": current_user.default_reorder_level,
            },
            "medicines": medicines,
            "stock_movements": movements,
        }

    @app.route("/export-backup-json")
    @login_required
    def export_backup_json():
        """Download full inventory and movement history for the current administrator as JSON."""
        payload = _build_backup_payload()
        response = make_response(json.dumps(payload, indent=2))
        response.headers["Content-Disposition"] = (
            f"attachment; filename=medistock_backup_{date.today().isoformat()}.json"
        )
        response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    @app.route("/aws/sync-backup", methods=["POST"])
    @login_required
    def aws_sync_backup():
        """Upload an encrypted JSON inventory snapshot to Amazon S3."""
        payload = _build_backup_payload()
        data_bytes = json.dumps(payload, indent=2).encode("utf-8")
        key = f"backups/{current_user.username}/medistock_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        ok, detail = upload_bytes_to_s3(data_bytes, key, "application/json", app.config)
        if ok:
            flash(f"Backup uploaded securely to Amazon S3 ({detail}).", "success")
        else:
            flash(detail, "warning")
        return redirect(url_for("settings"))

    @app.route("/aws/send-alerts", methods=["POST"])
    @login_required
    def aws_send_alerts():
        """Dispatch current low-stock and expiry alert digest via Amazon SNS (or SMTP fallback)."""
        rows = store.list_medicines(current_user.id)
        classified = [classify_medicine(r, warning_days=current_user.expiry_warning_days) for r in rows]
        digest_text, flagged_count = build_alert_digest(
            classified, current_user.expiry_warning_days, current_user.full_name
        )

        if flagged_count == 0:
            flash("No low-stock, expiring-soon, or expired medicines require an alert right now.", "success")
            return redirect(url_for("settings"))

        subject = f"MediStock Alert: {flagged_count} item(s) require attention"
        if app.config.get("SNS_TOPIC_ARN"):
            ok, detail = publish_sns_alert(subject, digest_text, app.config)
            if ok:
                flash(f"Alert digest published to Amazon SNS (Message ID: {detail}).", "success")
            else:
                flash(detail, "error")
            return redirect(url_for("settings"))

        # Local SMTP digest fallback when SNS is not configured
        if is_smtp_configured():
            ok, detail = send_digest_email(current_user.email, subject, digest_text)
            if ok:
                flash(f"Alert digest email sent via SMTP to {current_user.email}.", "success")
            else:
                flash(detail, "error")
        else:
            flash(
                "No alert channel configured yet. Add EMAIL_ADDRESS + EMAIL_APP_PASSWORD (for Gmail SMTP) or SNS_TOPIC_ARN (for Amazon SNS) in your .env file.",
                "warning",
            )
        return redirect(url_for("settings"))

    # ------------------------------------------------------------------
    # Health Check & Error Handlers
    # ------------------------------------------------------------------
    @app.route("/health")
    def health():
        try:
            store.health_check()
            return {
                "status": "success",
                "backend": store.backend_name,
                "message": f"MediStock application and {store.backend_name} storage are healthy.",
            }
        except Exception:
            return {"status": "error", "message": "Storage health check failed."}, 500

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        flash("Your form session expired or was invalid. Please try submitting again.", "error")
        referrer = request.referrer
        if referrer and urlsplit(referrer).netloc == request.host:
            return redirect(referrer)
        return redirect(url_for("dashboard" if current_user.is_authenticated else "login"))

    @app.errorhandler(403)
    def forbidden_error(error):
        return render_template("error.html", code=403, title="Access Forbidden", message="You do not have permission to perform this action."), 403

    @app.errorhandler(404)
    def not_found_error(error):
        return render_template("error.html", code=404, title="Page Not Found", message="The requested page could not be found."), 404

    @app.errorhandler(500)
    def internal_error(error):
        logger.exception("Unhandled server error: %s", error)
        return render_template("error.html", code=500, title="Server Error", message="An unexpected error occurred. Please try again shortly."), 500

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=app.config.get("DEBUG", False))
