"""
apps/contacts/services.py — Contact Submission Service & Multi-layered Anti-Spam Engine
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache

from apps.contacts.models import ContactMessage
from common.constants import ContactStatus, UserRole
from common.exceptions import ServiceValidationError
from common.services.email_service import EmailService

logger = logging.getLogger("apps.contacts")
User = get_user_model()

DISPOSABLE_EMAIL_DOMAINS = {
    "mailinator.com",
    "tempmail.com",
    "10minutemail.com",
    "guerrillamail.com",
    "sharklasers.com",
    "throwawaymail.com",
    "yopmail.com",
    "trashmail.com",
    "getairmail.com",
}


class ContactSpamDetector:
    """
    Multi-layered anti-spam detection engine analyzing submissions for bot behaviors,
    honeypot triggers, inhuman submission speeds, and high-entropy gibberish.
    """

    @classmethod
    def evaluate(
        cls,
        name: str,
        email: str,
        subject: str,
        message: str,
        website_honeypot: str = "",
        form_loaded_at: int = 0,
    ) -> tuple[bool, list[str]]:
        """
        Evaluates a contact submission.
        Returns (is_spam, reasons).
        """
        reasons: list[str] = []

        # Layer 1: Honeypot Trigger (Immediate bot detection)
        if website_honeypot and website_honeypot.strip():
            reasons.append("Honeypot field filled by automated bot.")

        # Layer 2: Time Trap (Speed of Submission)
        if form_loaded_at and form_loaded_at > 0:
            now_ms = int(time.time() * 1000)
            elapsed_sec = (now_ms - form_loaded_at) / 1000.0

            # Allow minor client clock skew up to 60 seconds in the future
            if elapsed_sec < -60:
                reasons.append("Invalid future timestamp in client submission.")
            elif 0 <= elapsed_sec < 1.8:
                reasons.append(f"Inhuman submission speed ({elapsed_sec:.2f}s < 1.8s).")
            elif elapsed_sec > 86400:
                reasons.append("Stale submission session (> 24 hours).")

        # Layer 3: Name Quality & Human Name Verification
        name_clean = name.strip()
        digit_count = sum(1 for c in name_clean if c.isdigit())
        if digit_count >= 2:
            reasons.append(f"Suspicious digits in name ({digit_count} digits found).")

        # Check for machine token in name: e.g. single 12+ char token with mixed case and digits
        words_in_name = name_clean.split()
        if len(words_in_name) == 1 and len(name_clean) >= 12:
            has_upper = any(c.isupper() for c in name_clean)
            has_lower = any(c.islower() for c in name_clean)
            has_digit = any(c.isdigit() for c in name_clean)
            if has_upper and has_lower and has_digit:
                reasons.append("Machine-generated token detected in sender name.")

        # Layer 4: Disposable Email Provider Check
        email_clean = email.strip().lower()
        if "@" in email_clean:
            domain = email_clean.split("@")[-1].strip()
            if domain in DISPOSABLE_EMAIL_DOMAINS:
                reasons.append(f"Disposable email provider blocked: {domain}")

        # Layer 5: Message Gibberish & Token Length Analysis
        tokens = message.strip().split()
        url_count = len(re.findall(r"https?://|www\.", message, re.IGNORECASE))
        if url_count > 2:
            reasons.append(f"Excessive link spam ({url_count} links detected).")

        # Analyze non-URL words for absurd unbroken lengths (e.g. '9CqXt6EMaOifiHAk4eMyK57O8rnEAR')
        non_url_tokens = [t for t in tokens if not re.match(r"^https?://", t, re.IGNORECASE)]
        long_tokens = [t for t in non_url_tokens if len(t) >= 25]

        if long_tokens:
            if len(tokens) <= 5 or (len(long_tokens) / max(len(tokens), 1) >= 0.4):
                reasons.append(f"High-entropy unbroken tokens detected ({len(long_tokens)} token(s) >= 25 chars).")

        # Layer 6: Latin Vowel Ratio Check
        latin_letters = [c.lower() for c in message if c.isalpha() and ord(c) < 128]
        if len(latin_letters) >= 20:
            vowels = sum(1 for c in latin_letters if c in "aeiouy")
            vowel_ratio = vowels / len(latin_letters)
            if vowel_ratio < 0.12:
                reasons.append(f"Abnormally low vowel ratio ({vowel_ratio:.1%}), likely hash/base64 noise.")

        is_spam = len(reasons) > 0
        return is_spam, reasons


class ContactService:
    """
    Business service handling contact message creation, anti-spam triage,
    rate-limiting, and email notifications.
    """

    @classmethod
    def check_rate_limits(cls, ip: str, email: str) -> None:
        """
        Enforce dual IP and Email rate limiting (5 submissions per hour in production, 20 in debug).
        """
        is_debug = bool(getattr(settings, "DEBUG", False))
        max_limit = 20 if is_debug else 5

        ip_key = f"contact_rate_ip_{ip}"
        email_key = f"contact_rate_email_{email.strip().lower()}"

        ip_submissions = int(cache.get(ip_key) or 0)
        email_submissions = int(cache.get(email_key) or 0)

        if ip_submissions >= max_limit or email_submissions >= max_limit:
            raise ServiceValidationError("Maximum submission limit reached. Please try again later.")

    @classmethod
    def increment_rate_limits(cls, ip: str, email: str) -> None:
        """
        Increment submission counts with a 1-hour expiration window.
        """
        ip_key = f"contact_rate_ip_{ip}"
        email_key = f"contact_rate_email_{email.strip().lower()}"

        current_ip = int(cache.get(ip_key) or 0)
        current_email = int(cache.get(email_key) or 0)

        cache.set(ip_key, current_ip + 1, 3600)
        cache.set(email_key, current_email + 1, 3600)

    @classmethod
    def handle_submission(cls, data: dict[str, Any], ip: str) -> tuple[ContactMessage, bool]:
        """
        Process a contact form submission with spam analysis and conditional dispatch.
        Returns: (contact_message_instance, is_spam)
        """
        name = str(data.get("name") or "").strip()
        email = str(data.get("email") or "").strip()
        subject = str(data.get("subject") or "").strip() or "Pitching a story"
        message = str(data.get("message") or "").strip()
        website = str(data.get("website") or "").strip()
        raw_loaded_at = data.get("form_loaded_at")
        form_loaded_at = int(raw_loaded_at) if raw_loaded_at else 0

        # 1. Evaluate for spam
        is_spam, reasons = ContactSpamDetector.evaluate(
            name=name,
            email=email,
            subject=subject,
            message=message,
            website_honeypot=website,
            form_loaded_at=form_loaded_at,
        )

        # 2. Check rate limits only if not spam (spammers get silently processed/throttled)
        if not is_spam:
            cls.check_rate_limits(ip=ip, email=email)

        # 3. Create database record
        status = ContactStatus.SPAM if is_spam else ContactStatus.NEW
        admin_notes = ""
        if is_spam:
            admin_notes = f"Flagged as SPAM: {'; '.join(reasons)}"
            logger.warning(
                "Contact submission blocked as SPAM from IP %s, email %s: %s",
                ip,
                email,
                admin_notes,
            )

        contact_msg = ContactMessage.objects.create(
            name=name,
            email=email,
            subject=subject,
            message=message,
            ip_address=ip,
            status=status,
            admin_notes=admin_notes,
        )

        # 4. If spam: DO NOT send any emails to admins or visitors! Silent quarantine.
        if is_spam:
            return contact_msg, True

        # 5. Legitimate submission: Increment rate limits
        cls.increment_rate_limits(ip=ip, email=email)

        # 6. Dispatch transactional notifications
        cls._dispatch_notifications(contact_msg)

        return contact_msg, False

    @classmethod
    def _dispatch_notifications(cls, contact_msg: ContactMessage) -> None:
        """
        Dispatches confirmation email to the visitor and notification emails to site admins.
        """
        try:
            # 1. Visitor confirmation email
            EmailService.send_contact_confirmation_email(
                to_email=str(contact_msg.email),
                sender_name=str(contact_msg.name),
                inquiry_type=str(contact_msg.subject),
            )

            # 2. Query registered admins
            admin_qs = User.objects.filter(is_active=True).exclude(email="")
            admin_emails: list[str] = list(
                admin_qs.filter(role=UserRole.ADMIN).values_list("email", flat=True)
            ) + list(
                admin_qs.filter(is_superuser=True).values_list("email", flat=True)
            ) + list(
                admin_qs.filter(is_staff=True).values_list("email", flat=True)
            )

            default_admin = getattr(
                settings,
                "CONTACT_ADMIN_EMAIL",
                getattr(settings, "DEFAULT_FROM_EMAIL", "hello@tossatale.com"),
            )
            if default_admin:
                admin_emails.append(str(default_admin))

            # Sanitize admin email formats (strip display names like 'Tossatale <...>')
            cleaned_admin_emails: set[str] = set()
            for raw_email in admin_emails:
                clean = raw_email.strip()
                if "<" in clean and ">" in clean:
                    clean = clean.split("<")[-1].split(">")[0].strip()
                if clean and "@" in clean:
                    cleaned_admin_emails.add(clean)

            for target_admin_email in cleaned_admin_emails:
                EmailService.send_contact_admin_notification_email(
                    to_email=target_admin_email,
                    sender_name=str(contact_msg.name),
                    sender_email=str(contact_msg.email),
                    subject_line=str(contact_msg.subject),
                    message_body=str(contact_msg.message),
                )
        except Exception as exc:
            logger.warning("Failed to dispatch contact emails: %s", exc)
