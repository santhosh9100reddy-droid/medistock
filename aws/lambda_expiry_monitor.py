"""AWS Lambda function triggered by Amazon EventBridge for daily MediStock alerts.

Free-Tier Services Used:
- AWS Lambda (1M free requests/month)
- Amazon EventBridge (scheduled daily trigger)
- Amazon DynamoDB (scans user thresholds & medicine inventory)
- Amazon SNS (publishes low-stock & expiry digest)
- Amazon S3 (optional daily alert snapshot archive)
- Amazon CloudWatch Logs (structured Lambda execution logging)
"""

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def _scan_table(table):
    """Scan all items across paginated DynamoDB responses."""
    items = []
    resp = table.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))
    return items


def lambda_handler(event, context, *, dynamodb_resource=None, sns_client=None, s3_client=None):
    """Evaluate all medicines in DynamoDB and publish alerts via Amazon SNS."""
    region = os.environ.get("AWS_REGION", "ap-south-1")
    users_table_name = os.environ.get("DYNAMODB_USERS_TABLE", "medistock_users")
    medicines_table_name = os.environ.get("DYNAMODB_MEDICINES_TABLE", "medistock_medicines")
    sns_topic_arn = os.environ.get("SNS_TOPIC_ARN", "").strip()
    s3_bucket = os.environ.get("S3_BACKUP_BUCKET", "").strip()

    dynamodb = dynamodb_resource or boto3.resource("dynamodb", region_name=region)
    sns = sns_client or boto3.client("sns", region_name=region)
    s3 = s3_client or (boto3.client("s3", region_name=region) if s3_bucket else None)

    users = {str(u["id"]): u for u in _scan_table(dynamodb.Table(users_table_name))}
    medicines = _scan_table(dynamodb.Table(medicines_table_name))

    today = date.today()
    alerts_by_user = {}

    for med in medicines:
        uid = str(med.get("user_id", ""))
        user = users.get(uid, {})
        warning_days = int(user.get("expiry_warning_days", 30))
        cutoff = today + timedelta(days=warning_days)

        qty = int(med.get("quantity", 0))
        reorder = int(med.get("reorder_level", 10))
        exp_str = med.get("expiry_date", "")

        reasons = []
        if qty == 0:
            reasons.append("Out of Stock")
        elif qty <= reorder:
            reasons.append(f"Low Stock ({qty}/{reorder})")

        try:
            exp_dt = date.fromisoformat(exp_str)
            if exp_dt < today:
                reasons.append(f"Expired ({exp_str})")
            elif exp_dt <= cutoff:
                reasons.append(f"Expiring in {(exp_dt - today).days}d ({exp_str})")
        except ValueError:
            pass

        if reasons:
            alerts_by_user.setdefault(uid, []).append({
                "name": med.get("name"),
                "batch_number": med.get("batch_number"),
                "reasons": reasons,
            })

    total_flagged = sum(len(v) for v in alerts_by_user.values())
    summary_payload = {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_medicines_scanned": len(medicines),
        "total_flagged": total_flagged,
        "alerts_by_user": alerts_by_user,
    }

    if total_flagged > 0 and sns_topic_arn:
        lines = [f"MediStock Daily Alert Scan ({today.isoformat()})", ""]
        for uid, items in alerts_by_user.items():
            admin_label = users.get(uid, {}).get("username", uid)
            lines.append(f"Administrator: {admin_label}")
            for item in items:
                lines.append(f"  - {item['name']} (Batch {item['batch_number']}): {', '.join(item['reasons'])}")
            lines.append("")

        sns.publish(
            TopicArn=sns_topic_arn,
            Subject=f"MediStock Alert: {total_flagged} inventory item(s) need attention",
            Message="\n".join(lines),
        )

    if s3 and s3_bucket:
        s3.put_object(
            Bucket=s3_bucket,
            Key=f"lambda-alerts/alert_scan_{today.isoformat()}.json",
            Body=json.dumps(summary_payload, indent=2).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
        )

    logger.info("MediStock Lambda scan completed: %s flagged out of %s", total_flagged, len(medicines))
    return {"statusCode": 200, "body": summary_payload}
