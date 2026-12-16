"""Application configuration for MediStock (Local SQLite & AWS Free-Tier Cloud)."""

import os
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


class Config:
    """Base configuration loaded from environment variables."""

    SECRET_KEY = os.environ.get(
        "SECRET_KEY",
        "medistock-local-dev-secret-change-in-production"
    )
    STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "sqlite").strip().lower()
    DATABASE_PATH = os.environ.get(
        "DATABASE_PATH",
        os.path.join(BASE_DIR, "medistock.db")
    )
    DEBUG = os.environ.get("FLASK_DEBUG", "False").lower() in ("1", "true", "yes")

    # AWS Free-Tier Integration Settings (credentials come from env / EC2 IAM Role)
    AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1").strip()
    AWS_ENDPOINT_URL = os.environ.get("AWS_ENDPOINT_URL", "").strip() or None
    DYNAMODB_USERS_TABLE = os.environ.get("DYNAMODB_USERS_TABLE", "medistock_users").strip()
    DYNAMODB_MEDICINES_TABLE = os.environ.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines").strip()
    DYNAMODB_MOVEMENTS_TABLE = os.environ.get("DYNAMODB_MOVEMENTS_TABLE", "medistock_stock_movements").strip()
    S3_BACKUP_BUCKET = os.environ.get("S3_BACKUP_BUCKET", "").strip()
    SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

    # Security & session hardening
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "False").lower() in ("1", "true", "yes")
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_DURATION = timedelta(days=14)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)

    # Pagination & monitoring defaults
    ITEMS_PER_PAGE = 10
    DEFAULT_EXPIRY_WARNING_DAYS = 30
    DEFAULT_REORDER_LEVEL = 10


class TestingConfig(Config):
    """Testing configuration for automated test runs."""

    TESTING = True
    STORAGE_BACKEND = "sqlite"
    WTF_CSRF_ENABLED = True
    DEBUG = False
