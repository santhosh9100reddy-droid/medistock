"""Automated tests for MediStock AWS Free-Tier integrations (DynamoDB, S3, SNS, Lambda)."""

import json
import re
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from app import create_app
from aws.lambda_expiry_monitor import lambda_handler
from aws_services import (
    build_alert_digest,
    ensure_dynamodb_tables,
    get_aws_status,
    publish_sns_alert,
    upload_bytes_to_s3,
)
from config import TestingConfig
from storage import DynamoDBStore


class FakeDynamoTable:
    """In-memory mock of a boto3 DynamoDB Table supporting HASH and HASH+RANGE keys."""

    def __init__(self, key_names):
        self.key_names = list(key_names)
        self.items = {}

    def load(self):
        return True

    def _key_tuple(self, key_dict):
        return tuple(str(key_dict[k]) for k in self.key_names)

    def put_item(self, Item):
        self.items[self._key_tuple(Item)] = dict(Item)

    def get_item(self, Key):
        item = self.items.get(self._key_tuple(Key))
        return {"Item": dict(item)} if item else {}

    def delete_item(self, Key):
        self.items.pop(self._key_tuple(Key), None)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        kt = self._key_tuple(Key)
        item = self.items[kt]
        # Parse simple "SET a = :a, b = :b" expressions used by DynamoDBStore
        assignments = UpdateExpression.replace("SET ", "").split(",")
        for part in assignments:
            field, placeholder = [p.strip() for p in part.split("=")]
            item[field] = ExpressionAttributeValues[placeholder]

    def scan(self, **kwargs):
        return {"Items": [dict(v) for v in self.items.values()]}

    def query(self, KeyConditionExpression, ScanIndexForward=True, **kwargs):
        # Extract user_id from boto3 Key("user_id").eq(val)
        expr_dict = KeyConditionExpression.get_expression()
        target_uid = str(expr_dict["values"][1])
        matched = [dict(v) for v in self.items.values() if str(v.get("user_id")) == target_uid]
        if len(self.key_names) == 2:
            sort_key = self.key_names[1]
            matched.sort(key=lambda x: str(x.get(sort_key, "")), reverse=not ScanIndexForward)
        return {"Items": matched}


class FakeDynamoResource:
    def __init__(self):
        self.tables = {
            "medistock_users": FakeDynamoTable(["id"]),
            "medistock_medicines": FakeDynamoTable(["user_id", "id"]),
            "medistock_stock_movements": FakeDynamoTable(["user_id", "id"]),
        }

    def Table(self, name):
        return self.tables[name]


def _extract_csrf(html_bytes):
    match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
    assert match
    return match.group(1).decode("utf-8")


def test_dynamodb_store_full_app_workflow():
    fake_resource = FakeDynamoResource()
    dynamo_store = DynamoDBStore(
        region_name="ap-south-1",
        users_table="medistock_users",
        medicines_table="medistock_medicines",
        movements_table="medistock_stock_movements",
        resource=fake_resource,
    )

    class DynamoTestConfig(TestingConfig):
        STORAGE_BACKEND = "dynamodb"
        S3_BACKUP_BUCKET = "medistock-test-bucket"
        SNS_TOPIC_ARN = "arn:aws:sns:ap-south-1:123456789012:medistock-alerts"

    app = create_app(DynamoTestConfig, custom_store=dynamo_store)
    with app.test_client() as client:
        # Health reports dynamodb backend
        health = client.get("/health").get_json()
        assert health["backend"] == "dynamodb"

        # Register & login through DynamoDBStore
        reg_page = client.get("/register")
        client.post(
            "/register",
            data={
                "csrf_token": _extract_csrf(reg_page.data),
                "full_name": "Cloud Admin",
                "username": "cloud_admin",
                "email": "cloud@medistock.dev",
                "password": "CloudPassword1",
                "confirm_password": "CloudPassword1",
            },
            follow_redirects=True,
        )

        login_page = client.get("/login")
        dash = client.post(
            "/login",
            data={
                "csrf_token": _extract_csrf(login_page.data),
                "identifier": "cloud_admin",
                "password": "CloudPassword1",
            },
            follow_redirects=True,
        )
        assert b"Inventory Overview" in dash.data

        # Add a medicine expiring in 5 days
        add_page = client.get("/add-medicine")
        soon_exp = (date.today() + timedelta(days=5)).isoformat()
        after_add = client.post(
            "/add-medicine",
            data={
                "csrf_token": _extract_csrf(add_page.data),
                "name": "Dynamo Amoxil",
                "category": "Capsule",
                "manufacturer": "Cipla",
                "batch_number": "DYN-01",
                "quantity": "8",
                "reorder_level": "10",
                "unit_price": "15.50",
                "unit": "Strips",
                "storage_location": "Rack C-4",
                "manufacturing_date": "",
                "expiry_date": soon_exp,
                "description": "Stored in DynamoDB",
            },
            follow_redirects=True,
        )
        assert b"Dynamo Amoxil" in after_add.data

        # Verify S3 Sync button & SNS Alert button in /settings with mocked boto3 clients
        settings_page = client.get("/settings")
        assert b"Amazon DynamoDB" in settings_page.data
        assert b"medistock-test-bucket" in settings_page.data
        token = _extract_csrf(settings_page.data)

        with patch("app.upload_bytes_to_s3", return_value=(True, "s3://medistock-test-bucket/backups/cloud_admin/test.json")) as mock_s3:
            s3_resp = client.post("/aws/sync-backup", data={"csrf_token": token}, follow_redirects=True)
            assert b"Backup uploaded securely to Amazon S3" in s3_resp.data
            mock_s3.assert_called_once()

        with patch("app.publish_sns_alert", return_value=(True, "msg-12345")) as mock_sns:
            sns_resp = client.post("/aws/send-alerts", data={"csrf_token": token}, follow_redirects=True)
            assert b"Alert digest published to Amazon SNS" in sns_resp.data
            mock_sns.assert_called_once()


def test_s3_sns_and_dynamodb_table_helpers():
    cfg = {
        "STORAGE_BACKEND": "sqlite",
        "AWS_REGION": "ap-south-1",
        "S3_BACKUP_BUCKET": "",
        "SNS_TOPIC_ARN": "",
    }
    status = get_aws_status(cfg)
    assert status["dynamodb_configured"] is False
    assert status["s3_configured"] is False

    ok_s3, msg_s3 = upload_bytes_to_s3(b"{}", "k.json", "application/json", cfg)
    assert ok_s3 is False
    assert "not configured" in msg_s3

    ok_sns, msg_sns = publish_sns_alert("Subj", "Body", cfg)
    assert ok_sns is False
    assert "not configured" in msg_sns

    # With mocked boto3 clients
    cfg["S3_BACKUP_BUCKET"] = "my-medistock-bucket"
    cfg["SNS_TOPIC_ARN"] = "arn:aws:sns:ap-south-1:111:alerts"

    mock_s3 = MagicMock()
    ok_s3, uri = upload_bytes_to_s3(b'{"ok":true}', "backups/test.json", "application/json", cfg, s3_client=mock_s3)
    assert ok_s3 is True
    assert uri == "s3://my-medistock-bucket/backups/test.json"
    mock_s3.put_object.assert_called_once()

    mock_sns = MagicMock()
    mock_sns.publish.return_value = {"MessageId": "sns-abc"}
    ok_sns, mid = publish_sns_alert("Alert", "Low stock", cfg, sns_client=mock_sns)
    assert ok_sns is True
    assert mid == "sns-abc"

    mock_ddb = MagicMock()
    mock_ddb.list_tables.return_value = {"TableNames": ["medistock_users"]}
    created = ensure_dynamodb_tables(cfg, dynamodb_client=mock_ddb)
    assert created == ["medistock_medicines", "medistock_stock_movements"]
    assert mock_ddb.create_table.call_count == 2


def test_lambda_expiry_monitor_handler(monkeypatch):
    fake_resource = FakeDynamoResource()
    fake_resource.Table("medistock_users").put_item({
        "id": "u1",
        "username": "pharmacy_admin",
        "expiry_warning_days": 30,
    })
    fake_resource.Table("medistock_medicines").put_item({
        "user_id": "u1",
        "id": "m1",
        "name": "Expired Syrup",
        "batch_number": "EXP1",
        "quantity": 4,
        "reorder_level": 10,
        "expiry_date": (date.today() - timedelta(days=3)).isoformat(),
    })

    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-south-1:111:medistock")
    monkeypatch.setenv("S3_BACKUP_BUCKET", "medistock-bucket")

    mock_sns = MagicMock()
    mock_s3 = MagicMock()
    result = lambda_handler(
        {"source": "aws.events"},
        None,
        dynamodb_resource=fake_resource,
        sns_client=mock_sns,
        s3_client=mock_s3,
    )

    assert result["statusCode"] == 200
    assert result["body"]["total_flagged"] == 1
    mock_sns.publish.assert_called_once()
    mock_s3.put_object.assert_called_once()
    s3_body = json.loads(mock_s3.put_object.call_args.kwargs["Body"].decode("utf-8"))
    assert s3_body["alerts_by_user"]["u1"][0]["name"] == "Expired Syrup"


def test_automatic_daily_alert_scheduler(tmp_path):
    from alert_scheduler import run_alert_cycle
    from app import classify_medicine
    from storage import SQLiteStore

    db_file = tmp_path / "sched.db"
    store = SQLiteStore(str(db_file))
    user = store.create_user("Auto Admin", "auto_admin", "auto@clinic.com", "hashed")
    store.update_user_settings(user["id"], 30, 10, auto_email_alerts=True)
    store.create_medicine(
        user["id"],
        {
            "name": "Low Stock Med",
            "category": "Tablet",
            "manufacturer": "Cipla",
            "batch_number": "LS01",
            "quantity": 3,
            "reorder_level": 10,
            "unit_price": 5.0,
            "unit": "Strips",
            "storage_location": "Shelf 1",
            "manufacturing_date": None,
            "expiry_date": (date.today() + timedelta(days=90)).isoformat(),
            "description": "",
        },
    )

    class SchedConfig(TestingConfig):
        DATABASE_PATH = str(db_file)
        SNS_TOPIC_ARN = ""

    app = create_app(SchedConfig, custom_store=store)

    with patch("alert_scheduler.is_smtp_configured", return_value=True), \
         patch("alert_scheduler.send_digest_email", return_value=(True, "Sent")) as mock_email:
        # First cycle dispatches 1 email digest
        assert run_alert_cycle(app, store, classify_medicine) == 1
        assert mock_email.call_count == 1

        # Second cycle on the same day skips duplicate send
        assert run_alert_cycle(app, store, classify_medicine) == 0
        assert mock_email.call_count == 1

