"""Dual-mode persistence layer for MediStock: Local SQLite and Amazon DynamoDB."""

import uuid
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from database import get_connection, initialize_database


def _now_iso():
    """Return current UTC timestamp formatted cleanly for sorting and display."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _to_dynamo(obj):
    """Recursively convert floats to Decimal and strip None/empty issues for DynamoDB."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _to_dynamo(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_to_dynamo(v) for v in obj]
    return obj


def _from_dynamo(obj):
    """Recursively convert DynamoDB Decimal numbers back to Python int/float."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: _from_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_from_dynamo(v) for v in obj]
    return obj


class SQLiteStore:
    """SQLite-backed inventory store for local and offline deployments."""

    backend_name = "sqlite"

    def __init__(self, db_path):
        self.db_path = db_path
        initialize_database(self.db_path)

    def _conn(self):
        return get_connection(self.db_path)

    def health_check(self):
        conn = self._conn()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()

    # -- Users ---------------------------------------------------------
    def get_user_by_id(self, user_id):
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_user_by_identifier(self, identifier):
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE LOWER(email) = LOWER(?) OR LOWER(username) = LOWER(?)",
                (identifier, identifier),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def find_duplicate_user(self, username, email, exclude_user_id=None):
        conn = self._conn()
        try:
            if exclude_user_id is not None:
                row = conn.execute(
                    "SELECT username, email FROM users "
                    "WHERE (LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)) AND id != ?",
                    (username, email, exclude_user_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT username, email FROM users "
                    "WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)",
                    (username, email),
                ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def create_user(self, full_name, username, email, password_hash):
        conn = self._conn()
        try:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO users (full_name, username, email, password_hash) VALUES (?, ?, ?, ?)",
                    (full_name, username, email, password_hash),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
                return dict(row)
        finally:
            conn.close()

    def update_user_profile(self, user_id, full_name, username, email):
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE users SET full_name = ?, username = ?, email = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (full_name, username, email, user_id),
                )
        finally:
            conn.close()

    def update_user_password(self, user_id, password_hash):
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (password_hash, user_id),
                )
        finally:
            conn.close()

    def update_user_settings(self, user_id, expiry_warning_days, default_reorder_level, auto_email_alerts=0):
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE users SET expiry_warning_days = ?, default_reorder_level = ?, "
                    "auto_email_alerts = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (expiry_warning_days, default_reorder_level, int(bool(auto_email_alerts)), user_id),
                )
        finally:
            conn.close()

    def list_all_users(self):
        conn = self._conn()
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM users").fetchall()]
        finally:
            conn.close()

    def mark_alert_sent(self, user_id, timestamp_str):
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "UPDATE users SET last_alert_sent_at = ? WHERE id = ?",
                    (timestamp_str, user_id),
                )
        finally:
            conn.close()

    # -- Medicines -----------------------------------------------------
    def _insert_movement(self, conn, *, medicine_id, user_id, medicine_name, batch_number,
                         movement_type, quantity_changed, previous_quantity, new_quantity, notes=""):
        conn.execute(
            """
            INSERT INTO stock_movements (
                medicine_id, user_id, medicine_name, batch_number,
                movement_type, quantity_changed, previous_quantity,
                new_quantity, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                medicine_id,
                user_id,
                medicine_name,
                batch_number,
                movement_type,
                quantity_changed,
                previous_quantity,
                new_quantity,
                notes,
            ),
        )

    def list_medicines(self, user_id, search_query="", category="", sort_by="updated_at", sort_dir="desc"):
        conn = self._conn()
        try:
            sql = "SELECT * FROM medicines WHERE user_id = ?"
            params = [user_id]

            if search_query:
                like_term = f"%{search_query}%"
                sql += (
                    " AND (LOWER(name) LIKE LOWER(?) OR LOWER(manufacturer) LIKE LOWER(?) "
                    "OR LOWER(batch_number) LIKE LOWER(?) OR LOWER(storage_location) LIKE LOWER(?))"
                )
                params.extend([like_term, like_term, like_term, like_term])

            if category:
                sql += " AND LOWER(category) = LOWER(?)"
                params.append(category)

            order_col = {
                "updated_at": "updated_at",
                "name": "LOWER(name)",
                "quantity": "quantity",
                "expiry_date": "expiry_date",
                "unit_price": "unit_price",
            }.get(sort_by, "updated_at")
            direction = "ASC" if sort_dir == "asc" else "DESC"
            sql += f" ORDER BY {order_col} {direction}, id DESC"
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def get_medicine(self, user_id, medicine_id):
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM medicines WHERE id = ? AND user_id = ?",
                (medicine_id, user_id),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def create_medicine(self, user_id, data, notes="Initial medicine inventory entry"):
        conn = self._conn()
        try:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO medicines (
                        user_id, name, category, manufacturer, batch_number,
                        quantity, reorder_level, unit_price, unit, storage_location,
                        manufacturing_date, expiry_date, description
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        data["name"],
                        data["category"],
                        data["manufacturer"],
                        data["batch_number"],
                        data["quantity"],
                        data["reorder_level"],
                        data["unit_price"],
                        data["unit"],
                        data["storage_location"],
                        data["manufacturing_date"],
                        data["expiry_date"],
                        data["description"],
                    ),
                )
                med_id = cursor.lastrowid
                self._insert_movement(
                    conn,
                    medicine_id=med_id,
                    user_id=user_id,
                    medicine_name=data["name"],
                    batch_number=data["batch_number"],
                    movement_type="Initial Stock",
                    quantity_changed=data["quantity"],
                    previous_quantity=0,
                    new_quantity=data["quantity"],
                    notes=notes,
                )
                row = conn.execute("SELECT * FROM medicines WHERE id = ?", (med_id,)).fetchone()
                return dict(row)
        finally:
            conn.close()

    def bulk_create_medicines(self, user_id, items_list):
        conn = self._conn()
        try:
            with conn:
                for data in items_list:
                    cursor = conn.execute(
                        """
                        INSERT INTO medicines (
                            user_id, name, category, manufacturer, batch_number,
                            quantity, reorder_level, unit_price, unit, storage_location,
                            manufacturing_date, expiry_date, description
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user_id,
                            data["name"],
                            data["category"],
                            data["manufacturer"],
                            data["batch_number"],
                            data["quantity"],
                            data["reorder_level"],
                            data["unit_price"],
                            data["unit"],
                            data["storage_location"],
                            data["manufacturing_date"],
                            data["expiry_date"],
                            data["description"],
                        ),
                    )
                    self._insert_movement(
                        conn,
                        medicine_id=cursor.lastrowid,
                        user_id=user_id,
                        medicine_name=data["name"],
                        batch_number=data["batch_number"],
                        movement_type="Initial Stock",
                        quantity_changed=data["quantity"],
                        previous_quantity=0,
                        new_quantity=data["quantity"],
                        notes="Bulk CSV import",
                    )
            return len(items_list)
        finally:
            conn.close()

    def update_medicine(self, user_id, medicine_id, data, movement_choice="auto", notes=""):
        conn = self._conn()
        try:
            medicine = conn.execute(
                "SELECT * FROM medicines WHERE id = ? AND user_id = ?",
                (medicine_id, user_id),
            ).fetchone()
            if not medicine:
                return None

            previous_quantity = int(medicine["quantity"])
            new_quantity = int(data["quantity"])

            with conn:
                conn.execute(
                    """
                    UPDATE medicines
                    SET name = ?, category = ?, manufacturer = ?, batch_number = ?,
                        quantity = ?, reorder_level = ?, unit_price = ?, unit = ?,
                        storage_location = ?, manufacturing_date = ?, expiry_date = ?,
                        description = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        data["name"],
                        data["category"],
                        data["manufacturer"],
                        data["batch_number"],
                        new_quantity,
                        data["reorder_level"],
                        data["unit_price"],
                        data["unit"],
                        data["storage_location"],
                        data["manufacturing_date"],
                        data["expiry_date"],
                        data["description"],
                        medicine_id,
                        user_id,
                    ),
                )

                if new_quantity != previous_quantity:
                    if movement_choice in ("Stock Added", "Stock Removed", "Stock Adjustment"):
                        movement_type = movement_choice
                    elif new_quantity > previous_quantity:
                        movement_type = "Stock Added"
                    else:
                        movement_type = "Stock Removed"

                    self._insert_movement(
                        conn,
                        medicine_id=medicine_id,
                        user_id=user_id,
                        medicine_name=data["name"],
                        batch_number=data["batch_number"],
                        movement_type=movement_type,
                        quantity_changed=abs(new_quantity - previous_quantity),
                        previous_quantity=previous_quantity,
                        new_quantity=new_quantity,
                        notes=notes or "Updated via medicine editor",
                    )
            return self.get_medicine(user_id, medicine_id)
        finally:
            conn.close()

    def adjust_medicine_stock(self, user_id, medicine_id, new_qty, movement_type, notes):
        conn = self._conn()
        try:
            medicine = conn.execute(
                "SELECT * FROM medicines WHERE id = ? AND user_id = ?",
                (medicine_id, user_id),
            ).fetchone()
            if not medicine:
                return None

            prev_qty = int(medicine["quantity"])
            with conn:
                conn.execute(
                    "UPDATE medicines SET quantity = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
                    (new_qty, medicine_id, user_id),
                )
                self._insert_movement(
                    conn,
                    medicine_id=medicine_id,
                    user_id=user_id,
                    medicine_name=medicine["name"],
                    batch_number=medicine["batch_number"],
                    movement_type=movement_type,
                    quantity_changed=abs(new_qty - prev_qty),
                    previous_quantity=prev_qty,
                    new_quantity=new_qty,
                    notes=notes,
                )
            return prev_qty, new_qty, medicine["name"]
        finally:
            conn.close()

    def delete_medicine(self, user_id, medicine_id):
        conn = self._conn()
        try:
            medicine = conn.execute(
                "SELECT * FROM medicines WHERE id = ? AND user_id = ?",
                (medicine_id, user_id),
            ).fetchone()
            if not medicine:
                return None

            with conn:
                self._insert_movement(
                    conn,
                    medicine_id=medicine["id"],
                    user_id=user_id,
                    medicine_name=medicine["name"],
                    batch_number=medicine["batch_number"],
                    movement_type="Stock Removed",
                    quantity_changed=int(medicine["quantity"]),
                    previous_quantity=int(medicine["quantity"]),
                    new_quantity=0,
                    notes="Medicine record deleted from inventory",
                )
                conn.execute(
                    "DELETE FROM medicines WHERE id = ? AND user_id = ?",
                    (medicine_id, user_id),
                )
            return dict(medicine)
        finally:
            conn.close()

    # -- Movements & Reports -------------------------------------------
    def list_movements(self, user_id, search_query="", movement_type=""):
        conn = self._conn()
        try:
            sql = """
                SELECT sm.*,
                       COALESCE(NULLIF(u.full_name, ''), u.username) AS actor_name
                FROM stock_movements sm
                JOIN users u ON sm.user_id = u.id
                WHERE sm.user_id = ?
            """
            params = [user_id]
            if search_query:
                like_term = f"%{search_query}%"
                sql += (
                    " AND (LOWER(sm.medicine_name) LIKE LOWER(?) "
                    "OR LOWER(sm.batch_number) LIKE LOWER(?) "
                    "OR LOWER(sm.notes) LIKE LOWER(?))"
                )
                params.extend([like_term, like_term, like_term])
            if movement_type:
                sql += " AND sm.movement_type = ?"
                params.append(movement_type)
            sql += " ORDER BY sm.created_at DESC, sm.id DESC"
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def get_medicine_movements(self, user_id, medicine_id, limit=6):
        conn = self._conn()
        try:
            rows = conn.execute(
                """
                SELECT movement_type, previous_quantity, quantity_changed, new_quantity, notes, created_at
                FROM stock_movements
                WHERE medicine_id = ? AND user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (medicine_id, user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_report_aggregates(self, user_id, limit_recent=10):
        conn = self._conn()
        try:
            medicines = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM medicines WHERE user_id = ? ORDER BY name ASC",
                    (user_id,),
                ).fetchall()
            ]
            category_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT category,
                           COUNT(*) AS medicine_count,
                           COALESCE(SUM(quantity), 0) AS total_quantity,
                           COALESCE(SUM(quantity * unit_price), 0) AS total_value
                    FROM medicines
                    WHERE user_id = ?
                    GROUP BY category
                    ORDER BY category ASC
                    """,
                    (user_id,),
                ).fetchall()
            ]
            movement_summary = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT movement_type, COUNT(*) AS entry_count, COALESCE(SUM(quantity_changed), 0) AS total_units
                    FROM stock_movements
                    WHERE user_id = ?
                    GROUP BY movement_type
                    """,
                    (user_id,),
                ).fetchall()
            ]
            recent_movements = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT sm.*, COALESCE(NULLIF(u.full_name, ''), u.username) AS actor_name
                    FROM stock_movements sm
                    JOIN users u ON sm.user_id = u.id
                    WHERE sm.user_id = ?
                    ORDER BY sm.created_at DESC, sm.id DESC
                    LIMIT ?
                    """,
                    (user_id, limit_recent),
                ).fetchall()
            ]
            return medicines, category_rows, movement_summary, recent_movements
        finally:
            conn.close()

    def export_user_backup(self, user_id):
        conn = self._conn()
        try:
            medicines = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, category, manufacturer, batch_number, quantity, reorder_level, "
                    "unit_price, unit, storage_location, manufacturing_date, expiry_date, description, "
                    "created_at, updated_at FROM medicines WHERE user_id = ? ORDER BY id ASC",
                    (user_id,),
                ).fetchall()
            ]
            movements = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, medicine_id, medicine_name, batch_number, movement_type, "
                    "quantity_changed, previous_quantity, new_quantity, notes, created_at "
                    "FROM stock_movements WHERE user_id = ? ORDER BY id ASC",
                    (user_id,),
                ).fetchall()
            ]
            return medicines, movements
        finally:
            conn.close()


class DynamoDBStore:
    """Amazon DynamoDB inventory store (AWS Free-Tier compatible)."""

    backend_name = "dynamodb"

    def __init__(self, region_name, users_table, medicines_table, movements_table, endpoint_url=None, resource=None):
        self.dynamodb = resource or boto3.resource(
            "dynamodb",
            region_name=region_name,
            endpoint_url=endpoint_url,
        )
        self.users_table = self.dynamodb.Table(users_table)
        self.medicines_table = self.dynamodb.Table(medicines_table)
        self.movements_table = self.dynamodb.Table(movements_table)

    def health_check(self):
        self.users_table.load()

    # -- Users ---------------------------------------------------------
    def get_user_by_id(self, user_id):
        resp = self.users_table.get_item(Key={"id": str(user_id)})
        item = resp.get("Item")
        return _from_dynamo(item) if item else None

    def _scan_all_users(self):
        items = []
        resp = self.users_table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = self.users_table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [_from_dynamo(i) for i in items]

    def get_user_by_identifier(self, identifier):
        target = identifier.strip().lower()
        for user in self._scan_all_users():
            if user.get("email", "").lower() == target or user.get("username", "").lower() == target:
                return user
        return None

    def find_duplicate_user(self, username, email, exclude_user_id=None):
        u_lower = username.strip().lower()
        e_lower = email.strip().lower()
        for user in self._scan_all_users():
            if exclude_user_id is not None and str(user["id"]) == str(exclude_user_id):
                continue
            if user.get("username", "").lower() == u_lower or user.get("email", "").lower() == e_lower:
                return {"username": user["username"], "email": user["email"]}
        return None

    def create_user(self, full_name, username, email, password_hash):
        now = _now_iso()
        user_item = {
            "id": uuid.uuid4().hex[:12],
            "full_name": full_name,
            "username": username,
            "email": email.lower(),
            "password_hash": password_hash,
            "expiry_warning_days": 30,
            "default_reorder_level": 10,
            "auto_email_alerts": 0,
            "last_alert_sent_at": "",
            "created_at": now,
            "updated_at": now,
        }
        self.users_table.put_item(Item=_to_dynamo(user_item))
        return user_item

    def update_user_profile(self, user_id, full_name, username, email):
        self.users_table.update_item(
            Key={"id": str(user_id)},
            UpdateExpression="SET full_name = :fn, username = :un, email = :em, updated_at = :ua",
            ExpressionAttributeValues={
                ":fn": full_name,
                ":un": username,
                ":em": email.lower(),
                ":ua": _now_iso(),
            },
        )

    def update_user_password(self, user_id, password_hash):
        self.users_table.update_item(
            Key={"id": str(user_id)},
            UpdateExpression="SET password_hash = :pw, updated_at = :ua",
            ExpressionAttributeValues={":pw": password_hash, ":ua": _now_iso()},
        )

    def update_user_settings(self, user_id, expiry_warning_days, default_reorder_level, auto_email_alerts=0):
        self.users_table.update_item(
            Key={"id": str(user_id)},
            UpdateExpression="SET expiry_warning_days = :ew, default_reorder_level = :dr, auto_email_alerts = :ae, updated_at = :ua",
            ExpressionAttributeValues={
                ":ew": int(expiry_warning_days),
                ":dr": int(default_reorder_level),
                ":ae": int(bool(auto_email_alerts)),
                ":ua": _now_iso(),
            },
        )

    def list_all_users(self):
        return self._scan_all_users()

    def mark_alert_sent(self, user_id, timestamp_str):
        self.users_table.update_item(
            Key={"id": str(user_id)},
            UpdateExpression="SET last_alert_sent_at = :ls",
            ExpressionAttributeValues={":ls": timestamp_str},
        )

    # -- Medicines -----------------------------------------------------
    def _query_user_medicines(self, user_id):
        items = []
        resp = self.medicines_table.query(
            KeyConditionExpression=Key("user_id").eq(str(user_id))
        )
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = self.medicines_table.query(
                KeyConditionExpression=Key("user_id").eq(str(user_id)),
                ExclusiveStartKey=resp["LastEvaluatedKey"],
            )
            items.extend(resp.get("Items", []))
        return [_from_dynamo(i) for i in items]

    def _put_movement(self, *, user_id, medicine_id, medicine_name, batch_number,
                      movement_type, quantity_changed, previous_quantity, new_quantity, notes=""):
        now = _now_iso()
        mov_id = f"{now}#{uuid.uuid4().hex[:8]}"
        item = {
            "user_id": str(user_id),
            "id": mov_id,
            "medicine_id": str(medicine_id) if medicine_id is not None else None,
            "medicine_name": medicine_name,
            "batch_number": batch_number,
            "movement_type": movement_type,
            "quantity_changed": int(quantity_changed),
            "previous_quantity": int(previous_quantity),
            "new_quantity": int(new_quantity),
            "notes": notes,
            "created_at": now,
        }
        self.movements_table.put_item(Item=_to_dynamo(item))

    def list_medicines(self, user_id, search_query="", category="", sort_by="updated_at", sort_dir="desc"):
        items = self._query_user_medicines(user_id)
        if search_query:
            q = search_query.lower()
            items = [
                m for m in items
                if q in m.get("name", "").lower()
                or q in m.get("manufacturer", "").lower()
                or q in m.get("batch_number", "").lower()
                or q in m.get("storage_location", "").lower()
            ]
        if category:
            c = category.lower()
            items = [m for m in items if m.get("category", "").lower() == c]

        reverse = sort_dir != "asc"
        key_fn = {
            "name": lambda m: m.get("name", "").lower(),
            "quantity": lambda m: int(m.get("quantity", 0)),
            "expiry_date": lambda m: m.get("expiry_date", ""),
            "unit_price": lambda m: float(m.get("unit_price", 0.0)),
            "updated_at": lambda m: m.get("updated_at", ""),
        }.get(sort_by, lambda m: m.get("updated_at", ""))
        items.sort(key=key_fn, reverse=reverse)
        return items

    def get_medicine(self, user_id, medicine_id):
        resp = self.medicines_table.get_item(
            Key={"user_id": str(user_id), "id": str(medicine_id)}
        )
        item = resp.get("Item")
        return _from_dynamo(item) if item else None

    def create_medicine(self, user_id, data, notes="Initial medicine inventory entry"):
        now = _now_iso()
        med_id = uuid.uuid4().hex[:10]
        med_item = {
            "user_id": str(user_id),
            "id": med_id,
            "name": data["name"],
            "category": data["category"],
            "manufacturer": data["manufacturer"],
            "batch_number": data["batch_number"],
            "quantity": int(data["quantity"]),
            "reorder_level": int(data["reorder_level"]),
            "unit_price": float(data["unit_price"]),
            "unit": data["unit"],
            "storage_location": data["storage_location"],
            "manufacturing_date": data["manufacturing_date"] or "",
            "expiry_date": data["expiry_date"],
            "description": data["description"],
            "created_at": now,
            "updated_at": now,
        }
        self.medicines_table.put_item(Item=_to_dynamo(med_item))
        self._put_movement(
            user_id=user_id,
            medicine_id=med_id,
            medicine_name=data["name"],
            batch_number=data["batch_number"],
            movement_type="Initial Stock",
            quantity_changed=data["quantity"],
            previous_quantity=0,
            new_quantity=data["quantity"],
            notes=notes,
        )
        return med_item

    def bulk_create_medicines(self, user_id, items_list):
        for data in items_list:
            self.create_medicine(user_id, data, notes="Bulk CSV import")
        return len(items_list)

    def update_medicine(self, user_id, medicine_id, data, movement_choice="auto", notes=""):
        existing = self.get_medicine(user_id, medicine_id)
        if not existing:
            return None

        prev_qty = int(existing["quantity"])
        new_qty = int(data["quantity"])
        updated = {
            **existing,
            "name": data["name"],
            "category": data["category"],
            "manufacturer": data["manufacturer"],
            "batch_number": data["batch_number"],
            "quantity": new_qty,
            "reorder_level": int(data["reorder_level"]),
            "unit_price": float(data["unit_price"]),
            "unit": data["unit"],
            "storage_location": data["storage_location"],
            "manufacturing_date": data["manufacturing_date"] or "",
            "expiry_date": data["expiry_date"],
            "description": data["description"],
            "updated_at": _now_iso(),
        }
        self.medicines_table.put_item(Item=_to_dynamo(updated))

        if new_qty != prev_qty:
            if movement_choice in ("Stock Added", "Stock Removed", "Stock Adjustment"):
                movement_type = movement_choice
            elif new_qty > prev_qty:
                movement_type = "Stock Added"
            else:
                movement_type = "Stock Removed"

            self._put_movement(
                user_id=user_id,
                medicine_id=medicine_id,
                medicine_name=data["name"],
                batch_number=data["batch_number"],
                movement_type=movement_type,
                quantity_changed=abs(new_qty - prev_qty),
                previous_quantity=prev_qty,
                new_quantity=new_qty,
                notes=notes or "Updated via medicine editor",
            )
        return updated

    def adjust_medicine_stock(self, user_id, medicine_id, new_qty, movement_type, notes):
        existing = self.get_medicine(user_id, medicine_id)
        if not existing:
            return None
        prev_qty = int(existing["quantity"])
        self.medicines_table.update_item(
            Key={"user_id": str(user_id), "id": str(medicine_id)},
            UpdateExpression="SET quantity = :q, updated_at = :ua",
            ExpressionAttributeValues={":q": int(new_qty), ":ua": _now_iso()},
        )
        self._put_movement(
            user_id=user_id,
            medicine_id=medicine_id,
            medicine_name=existing["name"],
            batch_number=existing["batch_number"],
            movement_type=movement_type,
            quantity_changed=abs(new_qty - prev_qty),
            previous_quantity=prev_qty,
            new_quantity=new_qty,
            notes=notes,
        )
        return prev_qty, new_qty, existing["name"]

    def delete_medicine(self, user_id, medicine_id):
        existing = self.get_medicine(user_id, medicine_id)
        if not existing:
            return None
        self._put_movement(
            user_id=user_id,
            medicine_id=medicine_id,
            medicine_name=existing["name"],
            batch_number=existing["batch_number"],
            movement_type="Stock Removed",
            quantity_changed=int(existing["quantity"]),
            previous_quantity=int(existing["quantity"]),
            new_quantity=0,
            notes="Medicine record deleted from inventory",
        )
        self.medicines_table.delete_item(
            Key={"user_id": str(user_id), "id": str(medicine_id)}
        )
        return existing

    # -- Movements & Reports -------------------------------------------
    def _query_user_movements(self, user_id):
        items = []
        resp = self.movements_table.query(
            KeyConditionExpression=Key("user_id").eq(str(user_id)),
            ScanIndexForward=False,
        )
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = self.movements_table.query(
                KeyConditionExpression=Key("user_id").eq(str(user_id)),
                ScanIndexForward=False,
                ExclusiveStartKey=resp["LastEvaluatedKey"],
            )
            items.extend(resp.get("Items", []))
        return [_from_dynamo(i) for i in items]

    def list_movements(self, user_id, search_query="", movement_type=""):
        user = self.get_user_by_id(user_id)
        actor = (user.get("full_name") or user.get("username")) if user else "Admin"
        movements = self._query_user_movements(user_id)
        for m in movements:
            m["actor_name"] = actor
        if search_query:
            q = search_query.lower()
            movements = [
                m for m in movements
                if q in m.get("medicine_name", "").lower()
                or q in m.get("batch_number", "").lower()
                or q in m.get("notes", "").lower()
            ]
        if movement_type:
            movements = [m for m in movements if m.get("movement_type") == movement_type]
        return movements

    def get_medicine_movements(self, user_id, medicine_id, limit=6):
        movements = [
            m for m in self._query_user_movements(user_id)
            if str(m.get("medicine_id")) == str(medicine_id)
        ]
        return movements[:limit]

    def get_report_aggregates(self, user_id, limit_recent=10):
        medicines = sorted(self._query_user_medicines(user_id), key=lambda m: m.get("name", "").lower())
        cat_map = {}
        for m in medicines:
            cat = m["category"]
            if cat not in cat_map:
                cat_map[cat] = {"category": cat, "medicine_count": 0, "total_quantity": 0, "total_value": 0.0}
            cat_map[cat]["medicine_count"] += 1
            cat_map[cat]["total_quantity"] += int(m["quantity"])
            cat_map[cat]["total_value"] += int(m["quantity"]) * float(m.get("unit_price", 0.0))
        category_rows = [cat_map[k] for k in sorted(cat_map.keys())]

        all_movements = self.list_movements(user_id)
        summary_map = {}
        for mv in all_movements:
            mt = mv["movement_type"]
            if mt not in summary_map:
                summary_map[mt] = {"movement_type": mt, "entry_count": 0, "total_units": 0}
            summary_map[mt]["entry_count"] += 1
            summary_map[mt]["total_units"] += int(mv["quantity_changed"])

        return medicines, category_rows, list(summary_map.values()), all_movements[:limit_recent]

    def export_user_backup(self, user_id):
        return self._query_user_medicines(user_id), self._query_user_movements(user_id)


def get_store(config):
    """Instantiate the configured storage backend (SQLite default or Amazon DynamoDB)."""
    backend = (config.get("STORAGE_BACKEND") or "sqlite").lower()
    if backend == "dynamodb":
        return DynamoDBStore(
            region_name=config.get("AWS_REGION", "ap-south-1"),
            users_table=config.get("DYNAMODB_USERS_TABLE", "medistock_users"),
            medicines_table=config.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines"),
            movements_table=config.get("DYNAMODB_MOVEMENTS_TABLE", "medistock_stock_movements"),
            endpoint_url=config.get("AWS_ENDPOINT_URL"),
        )
    return SQLiteStore(config.get("DATABASE_PATH"))
