"""SMTP email alert utilities for MediStock (supports Gmail App Password & custom SMTP)."""

import logging
import os
import smtplib
from email.message import EmailMessage
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def is_smtp_configured():
    """Return True if SMTP sender credentials are present in environment variables."""
    return bool(
        (os.environ.get("EMAIL_ADDRESS") or "").strip()
        and (os.environ.get("EMAIL_APP_PASSWORD") or "").strip()
    )


def send_digest_email(receiver_email, subject, body_text):
    """Send an inventory alert digest email using configured SMTP settings."""
    sender_email = (os.environ.get("EMAIL_ADDRESS") or "").strip()
    sender_password = (os.environ.get("EMAIL_APP_PASSWORD") or "").strip()
    smtp_host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    smtp_port = int(os.environ.get("SMTP_PORT") or 465)

    if not sender_email or not sender_password:
        return False, "EMAIL_ADDRESS and EMAIL_APP_PASSWORD are not configured in .env."

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender_email
    message["To"] = receiver_email
    message.set_content(body_text)

    try:
        if smtp_port == 587:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.send_message(message)
        else:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                server.login(sender_email, sender_password)
                server.send_message(message)
        return True, f"Sent to {receiver_email}"
    except Exception as error:
        logger.exception("SMTP email sending failed: %s", error)
        return False, f"SMTP email failed: {error}"


def send_expiry_email(
    receiver_email,
    medicine_name,
    quantity,
    expiry_date,
    days_remaining,
):
    """Send a single-medicine expiry notification email if SMTP credentials are configured."""
    body = f"""Hello,

This is an automatic expiry notification from MediStock.

Medicine: {medicine_name}
Available quantity: {quantity}
Expiry date: {expiry_date}
Days remaining: {days_remaining}

Please review this medicine inventory.

Regards,
MediStock Notification System
"""
    ok, _ = send_digest_email(
        receiver_email,
        f"MediStock: {medicine_name} expiry alert",
        body,
    )
    return ok
