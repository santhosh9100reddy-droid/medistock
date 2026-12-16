"""SQLite database connection, initialization, and safe schema migrations for MediStock."""

import sqlite3
from config import Config


def get_connection(db_path=None):
    """Return a SQLite connection with Row factory and foreign key enforcement enabled."""
    target_path = db_path or Config.DATABASE_PATH
    connection = sqlite3.connect(target_path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _get_table_columns(connection, table_name):
    """Return a set of existing column names for a given SQLite table."""
    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row["name"] for row in rows}


def _safe_add_column(connection, table_name, column_name, column_def):
    """Add a column to an existing table only if it is not already present."""
    existing = _get_table_columns(connection, table_name)
    if column_name not in existing:
        connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def}")


def initialize_database(db_path=None):
    """Create tables and indexes if absent, and safely migrate legacy columns."""
    connection = get_connection(db_path)

    try:
        with connection:
            # 1. Users table
            connection.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL DEFAULT '',
                    username TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    expiry_warning_days INTEGER NOT NULL DEFAULT 30,
                    default_reorder_level INTEGER NOT NULL DEFAULT 10,
                    auto_email_alerts INTEGER NOT NULL DEFAULT 0,
                    last_alert_sent_at TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Safe migrations for legacy users table
            _safe_add_column(connection, "users", "full_name", "TEXT NOT NULL DEFAULT ''")
            _safe_add_column(connection, "users", "expiry_warning_days", "INTEGER NOT NULL DEFAULT 30")
            _safe_add_column(connection, "users", "default_reorder_level", "INTEGER NOT NULL DEFAULT 10")
            _safe_add_column(connection, "users", "auto_email_alerts", "INTEGER NOT NULL DEFAULT 0")
            _safe_add_column(connection, "users", "last_alert_sent_at", "TEXT")
            _safe_add_column(connection, "users", "created_at", "TIMESTAMP")
            _safe_add_column(connection, "users", "updated_at", "TIMESTAMP")

            # 2. Medicines table
            connection.execute("""
                CREATE TABLE IF NOT EXISTS medicines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    manufacturer TEXT NOT NULL DEFAULT '',
                    batch_number TEXT NOT NULL DEFAULT 'UNASSIGNED',
                    quantity INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
                    reorder_level INTEGER NOT NULL DEFAULT 10 CHECK (reorder_level >= 0),
                    unit_price REAL NOT NULL DEFAULT 0.0 CHECK (unit_price >= 0),
                    unit TEXT NOT NULL DEFAULT 'Units',
                    storage_location TEXT DEFAULT '',
                    manufacturing_date TEXT,
                    expiry_date TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
            """)

            # Safe migrations for legacy medicines table
            _safe_add_column(connection, "medicines", "manufacturer", "TEXT NOT NULL DEFAULT ''")
            _safe_add_column(connection, "medicines", "batch_number", "TEXT NOT NULL DEFAULT 'UNASSIGNED'")
            _safe_add_column(connection, "medicines", "reorder_level", "INTEGER NOT NULL DEFAULT 10")
            _safe_add_column(connection, "medicines", "unit_price", "REAL NOT NULL DEFAULT 0.0")
            _safe_add_column(connection, "medicines", "unit", "TEXT NOT NULL DEFAULT 'Units'")
            _safe_add_column(connection, "medicines", "storage_location", "TEXT DEFAULT ''")
            _safe_add_column(connection, "medicines", "manufacturing_date", "TEXT")
            _safe_add_column(connection, "medicines", "description", "TEXT DEFAULT ''")
            _safe_add_column(connection, "medicines", "created_at", "TIMESTAMP")
            _safe_add_column(connection, "medicines", "updated_at", "TIMESTAMP")

            # 3. Stock movements audit trail table
            connection.execute("""
                CREATE TABLE IF NOT EXISTS stock_movements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    medicine_id INTEGER,
                    user_id INTEGER NOT NULL,
                    medicine_name TEXT NOT NULL,
                    batch_number TEXT NOT NULL DEFAULT 'UNASSIGNED',
                    movement_type TEXT NOT NULL,
                    quantity_changed INTEGER NOT NULL,
                    previous_quantity INTEGER NOT NULL,
                    new_quantity INTEGER NOT NULL,
                    notes TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE SET NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
            """)

            # Safe migrations for legacy stock_movements table if present
            _safe_add_column(connection, "stock_movements", "quantity_changed", "INTEGER NOT NULL DEFAULT 0")
            _safe_add_column(connection, "stock_movements", "notes", "TEXT DEFAULT ''")
            _safe_add_column(connection, "stock_movements", "created_at", "TIMESTAMP")

            # Backfill legacy movement_quantity / movement_date if present
            sm_cols = _get_table_columns(connection, "stock_movements")
            if "movement_quantity" in sm_cols and "quantity_changed" in sm_cols:
                connection.execute("""
                    UPDATE stock_movements
                    SET quantity_changed = movement_quantity
                    WHERE quantity_changed = 0 AND movement_quantity != 0
                """)
            if "movement_date" in sm_cols and "created_at" in sm_cols:
                connection.execute("""
                    UPDATE stock_movements
                    SET created_at = movement_date
                    WHERE created_at IS NULL AND movement_date IS NOT NULL
                """)

            # 4. Indexes for performance
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_medicines_user_id ON medicines(user_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_medicines_category ON medicines(user_id, category)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_medicines_expiry ON medicines(user_id, expiry_date)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_stock_movements_user_date ON stock_movements(user_id, created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_stock_movements_medicine_id ON stock_movements(medicine_id)"
            )
    finally:
        connection.close()


if __name__ == "__main__":
    initialize_database()
    print("MediStock database initialized successfully!")
