# MediStock — Smart Medical Inventory Management System

MediStock is a web-based medical inventory management platform built with **Python, Flask, SQLite, HTML5, CSS3, and JavaScript**. Designed for pharmacies, clinics, and healthcare administrators, it provides real-time inventory tracking, low-stock alerts, expiry monitoring, stock movement audit trails, analytical reports, and CSV/PDF exports.

---

## Features

- **Secure Administrator Authentication**:
  - Registration with full name, unique username, unique email, and strong password validation.
  - Login using username or email with optional "Remember me" session persistence and show/hide password toggle.
  - Werkzeug password hashing (`scrypt`/`pbkdf2`), Flask-Login strong session protection, and Flask-WTF CSRF protection across all forms.
- **Inventory Dashboard**:
  - Live database-driven statistics: Total Medicines, Total Stock Units (with valuation), Low Stock Medicines, Expiring Soon, and Expired Medicines (clickable KPI cards to filter).
  - Interactive category and stock-status charts (Chart.js) plus stock-level progress meters.
  - Server-side search (by medicine name, manufacturer, batch number, or storage location), category/stock/expiry filters, column sorting, topbar quick search (`/` shortcut), and pagination.
  - Slide-over **Medicine Detail Drawer** showing full batch metadata, storage location, valuation, and per-medicine movement history.
  - **Quick Stock Adjustment Modal** (`+ Restock`, `- Dispense`, `= Set Exact`) directly from the dashboard with atomic audit logging.
  - **Bulk CSV Import** with downloadable sample template and full transactional validation.
  - Dedicated Low-Stock & Replenishment Overview and Expiry Tracking Overview panels.
  - Topbar notification dropdown listing active stock and expiry alerts.
- **Complete Medicine CRUD**:
  - Add medicines with category, manufacturer, batch number, quantity, packaging unit, reorder level, unit price, storage location, manufacturing date, expiry date, and storage notes.
  - Edit existing medicine details and record stock adjustments with audit notes.
  - Safe deletion with confirmation dialog that preserves historical stock movement logs.
- **Stock Movement History**:
  - Chronological audit trail tracking `Initial Stock`, `Stock Added`, `Stock Removed`, and `Stock Adjustment` events with previous/changed/new quantities, actor name, notes, and timestamps.
  - Search, movement-type filtering, pagination, and CSV/PDF export.
- **Reports & Analytics**:
  - Total Inventory Report, Category-wise Inventory Report, Low-Stock & Restock Order Report (with estimated restock cost), Expiry Report, Expired Medicine Report, and Stock Movement Report.
  - Print-friendly stylesheet (`Print Report`) plus working CSV and PDF exports.
- **Profile & Settings**:
  - Update administrator full name, username, and email; change password with current-password verification.
  - Configure personalized expiry warning window (days) and default reorder level.
  - Download a complete **JSON Inventory & Audit Backup**.

---

## Technology Stack

- **Backend**: Python 3, Flask, Flask-Login, Flask-WTF (CSRFProtect), Werkzeug
- **Database**: SQLite3 (local default) & **Amazon DynamoDB** (`boto3`, toggleable via `STORAGE_BACKEND=dynamodb`)
- **AWS Free-Tier Services**: Amazon DynamoDB, Amazon S3, Amazon SNS, AWS Lambda + Amazon EventBridge, Amazon EC2 + Gunicorn/Nginx, AWS IAM, Amazon CloudWatch Logs (`aws/template.yaml`)
- **Templating & Frontend**: Jinja2, HTML5, CSS3, Vanilla JavaScript, Chart.js
- **Exports**: Python `csv`, ReportLab (PDF generation), JSON backup
- **Testing**: Pytest

---

## Project Structure

```text
medistock/
├── app.py                  # Flask application factory, routes, validation, exports
├── config.py               # Environment-based & AWS Free-Tier configuration
├── database.py             # SQLite connection, schema creation, safe migrations
├── storage.py              # Dual-mode repository (SQLiteStore & DynamoDBStore)
├── aws_services.py         # Amazon S3 backup, SNS alert publishing, DynamoDB helper
├── email_alerts.py         # Optional local SMTP expiry email utility
├── wsgi.py                 # Production Gunicorn WSGI entry point for EC2
├── requirements.txt        # Python dependencies
├── .env.example            # Example environment variables
├── .gitignore              # Git ignore rules
├── README.md               # Project documentation
├── aws/
│   ├── template.yaml                  # AWS SAM/CloudFormation Free-Tier stack
│   ├── lambda_expiry_monitor.py       # Scheduled Lambda + EventBridge scanner
│   └── iam_least_privilege_policy.json# Least-privilege IAM policy
├── deploy/
│   ├── ec2_setup.sh                   # Ubuntu EC2 Free-Tier bootstrap script
│   ├── medistock.service              # Systemd Gunicorn service unit
│   └── nginx_medistock.conf           # Nginx reverse proxy configuration
├── static/
│   ├── css/
│   │   └── style.css       # White-and-green MediStock design system
│   └── js/
│       └── app.js          # Sidebar, notifications, password toggles, delete modal
├── templates/
│   ├── base.html           # Shared dashboard shell (sidebar, topbar, modals)
│   ├── login.html          # Administrator login page
│   ├── register.html       # Administrator registration page
│   ├── index.html          # Inventory dashboard
│   ├── add_medicine.html   # Add medicine form
│   ├── edit_medicine.html  # Edit medicine & stock adjustment form
│   ├── reports.html        # Reports & analytics page
│   ├── stock_movements.html# Stock movement audit history page
│   ├── profile.html        # Profile & password management page
│   ├── settings.html       # Monitoring threshold settings page
│   └── error.html          # Error page (403, 404, 500)
└── tests/
    └── test_medistock.py   # Automated pytest suite
```

---

## Installation & Setup

### 1. Create and Activate a Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure Environment Variables (Optional for Local Dev)

Copy `.env.example` to `.env` and set a private `SECRET_KEY`:

```powershell
Copy-Item .env.example .env
```

### 4. Initialize the SQLite Database

```bash
python database.py
```

*(Note: `app.py` also initializes and safely migrates `medistock.db` automatically on startup.)*

---

## Running the Application

Start the Flask development server:

```bash
python app.py
```

Or using Flask CLI:

```bash
flask --app app run
```

Then open your browser and visit:

```text
http://127.0.0.1:5000
```

Register a new administrator account on `/register` to access the dashboard.

---

## Running Automated Tests

Execute the full pytest suite from the project root:

```bash
python -m pytest -v
```

---

## AWS Free-Tier Cloud Deployment

MediStock runs **locally on SQLite by default** (`STORAGE_BACKEND=sqlite`) at zero cost, and includes full **AWS Free-Tier** support when configured via `.env`:

1. **Provision Serverless Stack (`aws/template.yaml`)**:
   - Deploys Free-Tier **Amazon DynamoDB** tables (`5 RCU / 5 WCU`), encrypted **Amazon S3** backup bucket, **Amazon SNS** email topic, daily **AWS Lambda + Amazon EventBridge** scanner (`aws/lambda_expiry_monitor.py`), and **Amazon CloudWatch** Log Group (`/aws/medistock/application`).
   ```bash
   sam deploy --guided --template-file aws/template.yaml
   ```
2. **Deploy Web App on Amazon EC2 (`t2.micro` / `t3.micro`)**:
   - Attach an IAM role using `aws/iam_least_privilege_policy.json`.
   - Run `bash deploy/ec2_setup.sh` to configure Python venv, Gunicorn (`wsgi.py`), systemd (`deploy/medistock.service`), and Nginx (`deploy/nginx_medistock.conf`).
   - Set `STORAGE_BACKEND=dynamodb`, `S3_BACKUP_BUCKET`, and `SNS_TOPIC_ARN` in `/opt/medistock/.env`.
