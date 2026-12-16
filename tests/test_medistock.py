"""Comprehensive test suite for MediStock."""

import re
from datetime import date, timedelta
import pytest

from app import create_app
from config import TestingConfig
from database import get_connection


@pytest.fixture
def client(tmp_path):
    """Create a fresh Flask test client backed by an isolated SQLite database."""
    db_file = tmp_path / "test_medistock.db"

    class LocalTestConfig(TestingConfig):
        DATABASE_PATH = str(db_file)
        SECRET_KEY = "test-secret-key-for-medistock"

    app = create_app(LocalTestConfig)
    with app.test_client() as test_client:
        yield test_client


def _extract_csrf(html_bytes):
    """Extract CSRF token from rendered HTML form."""
    match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
    assert match, "CSRF token not found in form HTML"
    return match.group(1).decode("utf-8")


def _register_user(
    client,
    *,
    full_name="Dr. Ayesha Khan",
    username="ayesha_admin",
    email="ayesha@clinic.com",
    password="Password123",
    confirm_password=None,
):
    page = client.get("/register")
    token = _extract_csrf(page.data)
    return client.post(
        "/register",
        data={
            "csrf_token": token,
            "full_name": full_name,
            "username": username,
            "email": email,
            "password": password,
            "confirm_password": confirm_password if confirm_password is not None else password,
        },
        follow_redirects=True,
    )


def _login_user(client, identifier="ayesha@clinic.com", password="Password123"):
    page = client.get("/login")
    token = _extract_csrf(page.data)
    return client.post(
        "/login",
        data={
            "csrf_token": token,
            "identifier": identifier,
            "password": password,
        },
        follow_redirects=True,
    )


def _add_medicine(
    client,
    *,
    name="Paracetamol 500mg",
    category="Tablet",
    manufacturer="Cipla",
    batch_number="PCM001",
    quantity="50",
    reorder_level="10",
    unit_price="2.50",
    manufacturing_date=None,
    expiry_date=None,
    description="Fever & pain relief",
):
    page = client.get("/add-medicine")
    token = _extract_csrf(page.data)
    exp = expiry_date or (date.today() + timedelta(days=180)).isoformat()
    mfg = manufacturing_date or (date.today() - timedelta(days=30)).isoformat()
    return client.post(
        "/add-medicine",
        data={
            "csrf_token": token,
            "name": name,
            "category": category,
            "manufacturer": manufacturer,
            "batch_number": batch_number,
            "quantity": quantity,
            "reorder_level": reorder_level,
            "unit_price": unit_price,
            "manufacturing_date": mfg,
            "expiry_date": exp,
            "description": description,
        },
        follow_redirects=True,
    )


def test_authentication_and_csrf_protection(client):
    # Protected routes require authentication
    resp = client.get("/dashboard", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]

    # CSRF protection blocks POST without token
    csrf_resp = client.post("/register", data={"username": "bad"}, follow_redirects=False)
    assert csrf_resp.status_code == 302

    # Valid registration
    reg_resp = _register_user(client)
    assert b"Registration successful" in reg_resp.data

    # Duplicate email & duplicate username rejected
    dup_email = _register_user(client, username="other_user", email="ayesha@clinic.com")
    assert b"already registered" in dup_email.data

    dup_user = _register_user(client, username="ayesha_admin", email="other@clinic.com")
    assert b"already taken" in dup_user.data

    # Invalid login rejected
    bad_login = _login_user(client, identifier="ayesha_admin", password="WrongPassword1")
    assert b"Invalid username/email or password" in bad_login.data

    # Login by username succeeds
    good_login = _login_user(client, identifier="ayesha_admin", password="Password123")
    assert b"Inventory Overview" in good_login.data

    # Logout clears session
    dash_html = good_login.data
    token = _extract_csrf(dash_html)
    logout_resp = client.post("/logout", data={"csrf_token": token}, follow_redirects=True)
    assert b"logged out" in logout_resp.data
    assert client.get("/dashboard", follow_redirects=False).status_code == 302


def test_sidebar_omits_removed_links(client):
    _register_user(client)
    resp = _login_user(client)
    html = resp.data.decode("utf-8")

    # Verify required nav items exist
    assert "Dashboard" in html
    assert "Reports &amp; Analytics" in html
    assert "Stock Movement History" in html
    assert "Profile &amp; Settings" in html
    assert "Settings" in html

    # Verify the four removed sidebar links are NOT present in <nav>
    nav_section = html.split('<nav class="nav-menu"')[1].split("</nav>")[0]
    assert "Low Stock Alerts" not in nav_section
    assert "Expiry Tracking" not in nav_section
    assert ">Medicines<" not in nav_section
    assert ">Inventory<" not in nav_section


def test_medicine_crud_search_filter_and_history_preservation(client):
    _register_user(client)
    _login_user(client)

    # Validation rejects negative quantity & past expiry on add
    bad_qty = _add_medicine(client, quantity="-5")
    assert b"Quantity cannot be negative" in bad_qty.data

    past_exp = (date.today() - timedelta(days=2)).isoformat()
    bad_exp = _add_medicine(client, expiry_date=past_exp)
    assert b"Expiry date cannot be in the past" in bad_exp.data

    # Add 3 distinct medicines
    soon_exp = (date.today() + timedelta(days=10)).isoformat()
    far_exp = (date.today() + timedelta(days=200)).isoformat()

    _add_medicine(client, name="Amoxicillin 250mg", category="Capsule", manufacturer="Sun Pharma", batch_number="AMX10", quantity="8", reorder_level="10", expiry_date=soon_exp)
    _add_medicine(client, name="Cough Syrup DX", category="Syrup", manufacturer="Abbott", batch_number="SYR22", quantity="0", reorder_level="5", expiry_date=far_exp)
    resp = _add_medicine(client, name="Paracetamol 500mg", category="Tablet", manufacturer="Cipla", batch_number="PCM01", quantity="100", reorder_level="20", expiry_date=far_exp)

    html = resp.data.decode("utf-8")
    assert "Amoxicillin 250mg" in html
    assert "Cough Syrup DX" in html
    assert "Paracetamol 500mg" in html

    # Verify dynamic dashboard statistics
    assert 'id="statTotalMedicines">3<' in html
    assert 'id="statTotalUnits">108<' in html
    assert 'id="statLowStock">1<' in html
    assert 'id="statExpiringSoon">1<' in html

    # Server-side search by manufacturer & filter by stock status
    search_resp = client.get("/dashboard?q=Abbott")
    assert b"Cough Syrup DX" in search_resp.data
    assert b"Paracetamol 500mg" not in search_resp.data

    low_resp = client.get("/dashboard?stock_status=low_stock")
    assert b"Amoxicillin 250mg" in low_resp.data
    assert b"Paracetamol 500mg" not in low_resp.data

    # Edit medicine quantity -> creates Stock Added audit row
    edit_page = client.get("/edit-medicine/1")
    token = _extract_csrf(edit_page.data)
    edit_resp = client.post(
        "/edit-medicine/1",
        data={
            "csrf_token": token,
            "name": "Amoxicillin 250mg",
            "category": "Capsule",
            "manufacturer": "Sun Pharma",
            "batch_number": "AMX10",
            "quantity": "25",
            "reorder_level": "10",
            "unit_price": "4.50",
            "manufacturing_date": "",
            "expiry_date": soon_exp,
            "movement_type": "auto",
            "notes": "Supplier restock",
            "description": "Updated stock",
        },
        follow_redirects=True,
    )
    assert b"updated successfully" in edit_resp.data

    # Delete medicine -> preserves historical stock movements!
    del_token = _extract_csrf(edit_resp.data)
    del_resp = client.post(
        "/delete-medicine/1",
        data={"csrf_token": del_token},
        follow_redirects=True,
    )
    assert b"stock history preserved" in del_resp.data

    movements_resp = client.get("/stock-movements")
    mov_html = movements_resp.data.decode("utf-8")
    assert "Amoxicillin 250mg" in mov_html
    assert "Initial Stock" in mov_html
    assert "Stock Added" in mov_html
    assert "Stock Removed" in mov_html
    assert "Supplier restock" in mov_html


def test_reports_and_csv_pdf_exports(client):
    _register_user(client)
    _login_user(client)

    # Empty exports work gracefully
    empty_csv = client.get("/export-csv")
    assert empty_csv.status_code == 200
    assert "text/csv" in empty_csv.content_type

    empty_pdf = client.get("/export-pdf")
    assert empty_pdf.status_code == 200
    assert empty_pdf.data.startswith(b"%PDF")

    # Add medicine and verify reports & exports contain real data
    _add_medicine(client, name="Azithromycin 500mg", category="Tablet", batch_number="AZI09", quantity="5", reorder_level="15")
    rep_resp = client.get("/reports")
    assert b"Azithromycin 500mg" in rep_resp.data
    assert b"Category-wise Inventory Report" in rep_resp.data
    assert b"Low-Stock &amp; Restock Order Report" in rep_resp.data

    inv_csv = client.get("/export-csv?report=inventory")
    assert b"Azithromycin 500mg" in inv_csv.data

    low_csv = client.get("/export-csv?report=low_stock")
    assert b"Azithromycin 500mg" in low_csv.data

    mov_csv = client.get("/export-movements-csv")
    assert b"Azithromycin 500mg" in mov_csv.data

    mov_pdf = client.get("/export-movements-pdf")
    assert mov_pdf.status_code == 200
    assert mov_pdf.data.startswith(b"%PDF")


def test_profile_password_settings_and_authorization_isolation(client):
    # User 1 creates a medicine
    _register_user(client, username="user_one", email="u1@clinic.com")
    _login_user(client, identifier="u1@clinic.com")
    _add_medicine(client, name="User1 Secret Med", batch_number="U1B1")

    # Update settings
    settings_page = client.get("/settings")
    s_token = _extract_csrf(settings_page.data)
    s_resp = client.post(
        "/settings",
        data={"csrf_token": s_token, "expiry_warning_days": "45", "default_reorder_level": "15"},
        follow_redirects=True,
    )
    assert b"Monitoring settings saved" in s_resp.data

    # Update profile & password
    profile_page = client.get("/profile")
    p_token = _extract_csrf(profile_page.data)
    p_resp = client.post(
        "/profile",
        data={
            "csrf_token": p_token,
            "full_name": "Updated Admin",
            "username": "user_one",
            "email": "u1@clinic.com",
        },
        follow_redirects=True,
    )
    assert b"Profile updated successfully" in p_resp.data

    pw_token = _extract_csrf(p_resp.data)
    pw_resp = client.post(
        "/change-password",
        data={
            "csrf_token": pw_token,
            "current_password": "Password123",
            "new_password": "NewPassword456",
            "confirm_password": "NewPassword456",
        },
        follow_redirects=True,
    )
    assert b"Password changed successfully" in pw_resp.data

    # Logout and register User 2; verify User 2 cannot access User 1's medicine
    out_token = _extract_csrf(pw_resp.data)
    client.post("/logout", data={"csrf_token": out_token}, follow_redirects=True)

    _register_user(client, full_name="User Two", username="user_two", email="u2@clinic.com")
    _login_user(client, identifier="user_two", password="Password123")

    edit_u1 = client.get("/edit-medicine/1", follow_redirects=True)
    assert b"Medicine record not found" in edit_u1.data
    assert b"User1 Secret Med" not in edit_u1.data


def test_expired_medicine_classification_and_pagination(client):
    _register_user(client)
    _login_user(client)

    # Add 11 medicines so pagination (10 per page) activates
    for idx in range(1, 12):
        _add_medicine(
            client,
            name=f"BatchMed {idx:02d}",
            batch_number=f"BM{idx:02d}",
            quantity="25",
            reorder_level="10",
        )

    page1 = client.get("/dashboard")
    assert b"Page 1 of 2" in page1.data
    page2 = client.get("/dashboard?page=2")
    assert b"Page 2 of 2" in page2.data

    # Simulate an expired medicine directly in the DB (e.g. aged inventory)
    # and verify Dashboard + Reports classify it as Expired (never Valid)
    past_exp = (date.today() - timedelta(days=5)).isoformat()
    edit_page = client.get("/edit-medicine/1")
    token = _extract_csrf(edit_page.data)
    client.post(
        "/edit-medicine/1",
        data={
            "csrf_token": token,
            "name": "BatchMed 01",
            "category": "Tablet",
            "manufacturer": "Cipla",
            "batch_number": "BM01",
            "quantity": "12",
            "reorder_level": "10",
            "unit_price": "2.50",
            "manufacturing_date": "",
            "expiry_date": past_exp,
            "movement_type": "Stock Adjustment",
            "notes": "Audit count adjustment",
            "description": "",
        },
        follow_redirects=True,
    )

    dash_html = client.get("/dashboard?expiry_status=expired").data.decode("utf-8")
    assert 'id="statExpired">1<' in dash_html
    assert "BatchMed 01" in dash_html

    rep_html = client.get("/reports").data.decode("utf-8")
    assert "Expired Medicine Report" in rep_html
    assert "Stock Adjustment" in rep_html


def test_quick_adjust_detail_api_csv_import_sorting_and_json_backup(client):
    import io
    import json

    _register_user(client)
    _login_user(client)

    # 1. Download CSV import template
    tpl_resp = client.get("/import-template-csv")
    assert tpl_resp.status_code == 200
    assert b"storage_location" in tpl_resp.data

    # 2. Invalid CSV aborts transaction cleanly (negative quantity on row 2)
    future_exp = (date.today() + timedelta(days=120)).isoformat()
    bad_csv = (
        "name,category,manufacturer,batch_number,quantity,reorder_level,unit_price,unit,storage_location,manufacturing_date,expiry_date,description\n"
        f"GoodMed,Tablet,Cipla,GM01,15,5,10.00,Strips,Shelf A-1,,{future_exp},Valid row\n"
        f"BadMed,Tablet,Cipla,BM01,-3,5,10.00,Strips,Shelf A-2,,{future_exp},Invalid negative qty\n"
    ).encode("utf-8")
    dash_html = client.get("/dashboard").data
    token = _extract_csrf(dash_html)
    bad_import = client.post(
        "/import-csv",
        data={"csrf_token": token, "csv_file": (io.BytesIO(bad_csv), "bad.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Import aborted on CSV row 3" in bad_import.data
    assert b"GoodMed" not in bad_import.data

    # 3. Valid CSV imports atomically
    good_csv = (
        "name,category,manufacturer,batch_number,quantity,reorder_level,unit_price,unit,storage_location,manufacturing_date,expiry_date,description\n"
        f"Vitamin D3,Capsule,Sun Pharma,VD01,40,10,12.00,Capsules,Shelf B-3,,{future_exp},Supplement\n"
        f"Insulin Pen,Injection,Novo,INS01,5,10,450.00,Vials,Cold Room 2-8C,,{future_exp},Refrigerated\n"
    ).encode("utf-8")
    good_import = client.post(
        "/import-csv",
        data={"csrf_token": token, "csv_file": (io.BytesIO(good_csv), "medicines.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Successfully imported 2 medicine record(s)" in good_import.data
    assert b"Cold Room 2-8C" in good_import.data

    # 4. Search by storage location & sort by quantity ascending
    sorted_resp = client.get("/dashboard?sort=quantity&dir=asc")
    html = sorted_resp.data.decode("utf-8")
    assert html.index("Insulin Pen") < html.index("Vitamin D3")

    shelf_resp = client.get("/dashboard?q=Cold+Room")
    assert b"Insulin Pen" in shelf_resp.data
    assert b"Vitamin D3" not in shelf_resp.data

    # 5. Quick Stock Adjustment (add, over-dispense blocked, dispense, set exact)
    adj_token = _extract_csrf(good_import.data)
    add_resp = client.post(
        "/adjust-stock/1",
        data={"csrf_token": adj_token, "action_type": "add", "amount": "10", "notes": "Supplier restock"},
        follow_redirects=True,
    )
    assert b"40 \xe2\x86\x92 50" in add_resp.data

    over_dispense = client.post(
        "/adjust-stock/1",
        data={"csrf_token": adj_token, "action_type": "remove", "amount": "999", "notes": "Too much"},
        follow_redirects=True,
    )
    assert b"Cannot dispense 999 units" in over_dispense.data

    set_resp = client.post(
        "/adjust-stock/1",
        data={"csrf_token": adj_token, "action_type": "set", "amount": "32", "notes": "Physical count"},
        follow_redirects=True,
    )
    assert b"50 \xe2\x86\x92 32" in set_resp.data

    # 6. Medicine Detail JSON API
    detail_resp = client.get("/api/medicine/1")
    assert detail_resp.status_code == 200
    detail_json = detail_resp.get_json()
    assert detail_json["medicine"]["name"] == "Vitamin D3"
    assert detail_json["medicine"]["quantity"] == 32
    assert detail_json["medicine"]["storage_location"] == "Shelf B-3"
    assert len(detail_json["movements"]) >= 3

    # 7. JSON Backup Export (excludes password_hash)
    backup_resp = client.get("/export-backup-json")
    assert backup_resp.status_code == 200
    backup_data = json.loads(backup_resp.data.decode("utf-8"))
    assert len(backup_data["medicines"]) == 2
    assert len(backup_data["stock_movements"]) >= 4
    assert "password_hash" not in backup_data["administrator"]


