"""Background automatic daily alert scheduler for MediStock."""

import logging
import os
import threading
import time
from datetime import date, datetime, timezone

from aws_services import build_alert_digest, publish_sns_alert
from email_alerts import is_smtp_configured, send_digest_email

logger = logging.getLogger(__name__)


def run_alert_cycle(app, store, classify_fn):
    """Check all opted-in users once per day and send SNS or SMTP inventory digests."""
    today_str = date.today().isoformat()
    sent_count = 0

    for user in store.list_all_users():
        if not int(user.get("auto_email_alerts") or 0):
            continue

        last_sent = str(user.get("last_alert_sent_at") or "")
        if last_sent.startswith(today_str):
            continue

        warning_days = int(user.get("expiry_warning_days") or 30)
        rows = store.list_medicines(user["id"])
        classified = [classify_fn(r, warning_days=warning_days) for r in rows]
        digest_text, flagged_count = build_alert_digest(
            classified,
            warning_days,
            user.get("full_name") or user.get("username") or "Administrator",
        )

        if flagged_count == 0:
            continue

        subject = f"MediStock Daily Alert: {flagged_count} item(s) need attention"
        dispatched = False

        if app.config.get("SNS_TOPIC_ARN"):
            ok, _ = publish_sns_alert(subject, digest_text, app.config)
            dispatched = ok
        elif is_smtp_configured() and user.get("email"):
            ok, _ = send_digest_email(user["email"], subject, digest_text)
            dispatched = ok

        if dispatched:
            now_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            store.mark_alert_sent(user["id"], now_stamp)
            sent_count += 1

    return sent_count


def start_background_scheduler(app, store, classify_fn, interval_seconds=21600):
    """Start a lightweight daemon thread for automatic daily inventory alerts."""
    if app.config.get("TESTING"):
        return None

    # In Flask debug reloader, only start scheduler in the active reloader child process
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return None

    def _loop():
        while True:
            try:
                run_alert_cycle(app, store, classify_fn)
            except Exception as err:
                logger.exception("Automatic alert scheduler cycle failed: %s", err)
            time.sleep(interval_seconds)

    thread = threading.Thread(target=_loop, name="medistock-alert-scheduler", daemon=True)
    thread.start()
    return thread
