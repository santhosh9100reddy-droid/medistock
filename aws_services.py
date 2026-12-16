"""AWS Free-Tier service helpers for MediStock: S3, SNS, and DynamoDB provisioning."""

import logging
from datetime import datetime, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)


def get_aws_status(config):
    """Inspect active AWS configuration without fabricating live connections."""
    storage_backend = (config.get("STORAGE_BACKEND") or "sqlite").lower()
    s3_bucket = (config.get("S3_BACKUP_BUCKET") or "").strip()
    sns_topic = (config.get("SNS_TOPIC_ARN") or "").strip()
    region = (config.get("AWS_REGION") or "ap-south-1").strip()
    endpoint = config.get("AWS_ENDPOINT_URL") or None

    return {
        "region": region,
        "endpoint_url": endpoint,
        "storage_backend": storage_backend,
        "dynamodb_configured": storage_backend == "dynamodb",
        "dynamodb_tables": {
            "users": config.get("DYNAMODB_USERS_TABLE", "medistock_users"),
            "medicines": config.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines"),
            "movements": config.get("DYNAMODB_MOVEMENTS_TABLE", "medistock_stock_movements"),
        },
        "s3_configured": bool(s3_bucket),
        "s3_bucket": s3_bucket,
        "sns_configured": bool(sns_topic),
        "sns_topic_arn": sns_topic,
    }


def upload_bytes_to_s3(data_bytes, object_key, content_type, config, s3_client=None):
    """Upload report or backup bytes to Amazon S3 using AES256 server-side encryption."""
    bucket = (config.get("S3_BACKUP_BUCKET") or "").strip()
    if not bucket:
        return False, "S3_BACKUP_BUCKET is not configured in environment variables."

    client = s3_client or boto3.client(
        "s3",
        region_name=config.get("AWS_REGION", "ap-south-1"),
        endpoint_url=config.get("AWS_ENDPOINT_URL"),
    )

    try:
        client.put_object(
            Bucket=bucket,
            Key=object_key,
            Body=data_bytes,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )
        return True, f"s3://{bucket}/{object_key}"
    except (ClientError, BotoCoreError) as err:
        logger.exception("S3 upload failed: %s", err)
        return False, f"Amazon S3 upload failed: {err}"


def publish_sns_alert(subject, message, config, sns_client=None):
    """Publish a low-stock or expiry alert digest to Amazon SNS."""
    topic_arn = (config.get("SNS_TOPIC_ARN") or "").strip()
    if not topic_arn:
        return False, "SNS_TOPIC_ARN is not configured in environment variables."

    client = sns_client or boto3.client(
        "sns",
        region_name=config.get("AWS_REGION", "ap-south-1"),
        endpoint_url=config.get("AWS_ENDPOINT_URL"),
    )

    try:
        response = client.publish(
            TopicArn=topic_arn,
            Subject=subject[:100],
            Message=message,
        )
        return True, response.get("MessageId", "published")
    except (ClientError, BotoCoreError) as err:
        logger.exception("SNS publish failed: %s", err)
        return False, f"Amazon SNS publish failed: {err}"


def build_alert_digest(classified_medicines, warning_days, admin_name):
    """Build a human-readable inventory alert digest from classified medicine records."""
    expired = [m for m in classified_medicines if m["expiry_key"] == "expired"]
    expiring = [m for m in classified_medicines if m["expiry_key"] == "expiring_soon"]
    low_stock = [m for m in classified_medicines if m["stock_key"] in ("low_stock", "out_of_stock")]

    lines = [
        f"MediStock Inventory Alert Digest ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})",
        f"Administrator: {admin_name}",
        f"Expiry Warning Window: {warning_days} days",
        "",
        f"Expired Medicines ({len(expired)}):",
    ]
    if expired:
        lines.extend(
            f"  - {m['name']} (Batch {m['batch_number']}) expired on {m['expiry_date']} | Qty: {m['quantity']}"
            for m in expired
        )
    else:
        lines.append("  None")

    lines.append("")
    lines.append(f"Expiring Soon ({len(expiring)}):")
    if expiring:
        lines.extend(
            f"  - {m['name']} (Batch {m['batch_number']}) expires {m['expiry_date']} ({m['days_to_expiry']}d left)"
            for m in expiring
        )
    else:
        lines.append("  None")

    lines.append("")
    lines.append(f"Low / Out-of-Stock Medicines ({len(low_stock)}):")
    if low_stock:
        lines.extend(
            f"  - {m['name']} (Batch {m['batch_number']}): {m['quantity']} / reorder {m['reorder_level']} ({m['stock_status']})"
            for m in low_stock
        )
    else:
        lines.append("  None")

    return "\n".join(lines), len(expired) + len(expiring) + len(low_stock)


def ensure_dynamodb_tables(config, dynamodb_client=None):
    """Create Free-Tier provisioned (5 RCU / 5 WCU) DynamoDB tables if they do not exist."""
    client = dynamodb_client or boto3.client(
        "dynamodb",
        region_name=config.get("AWS_REGION", "ap-south-1"),
        endpoint_url=config.get("AWS_ENDPOINT_URL"),
    )

    table_defs = [
        {
            "TableName": config.get("DYNAMODB_USERS_TABLE", "medistock_users"),
            "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "id", "AttributeType": "S"}],
        },
        {
            "TableName": config.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines"),
            "KeySchema": [
                {"AttributeName": "user_id", "KeyType": "HASH"},
                {"AttributeName": "id", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "id", "AttributeType": "S"},
            ],
        },
        {
            "TableName": config.get("DYNAMODB_MOVEMENTS_TABLE", "medistock_stock_movements"),
            "KeySchema": [
                {"AttributeName": "user_id", "KeyType": "HASH"},
                {"AttributeName": "id", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "id", "AttributeType": "S"},
            ],
        },
    ]

    existing = set(client.list_tables().get("TableNames", []))
    created = []
    for tdef in table_defs:
        if tdef["TableName"] not in existing:
            client.create_table(
                TableName=tdef["TableName"],
                KeySchema=tdef["KeySchema"],
                AttributeDefinitions=tdef["AttributeDefinitions"],
                ProvisionedThroughput={"ReadCapacityUnits": 5, "WriteCapacityUnits": 5},
            )
            created.append(tdef["TableName"])
    return created
