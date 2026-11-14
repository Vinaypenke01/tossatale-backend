"""
apps/contacts/tests.py — Integration and Unit Tests for Contact System and Anti-Spam Protections
"""
import time
from unittest.mock import patch
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APIClient
from rest_framework import status
from apps.contacts.models import ContactMessage
from apps.contacts.services import ContactSpamDetector

User = get_user_model()


class ContactSpamDetectorUnitTestCase(TestCase):
    """
    Unit tests for the ContactSpamDetector heuristic engine.
    """

    def test_honeypot_detected(self):
        is_spam, reasons = ContactSpamDetector.evaluate(
            name="John Doe",
            email="john@example.com",
            subject="Pitching a story",
            message="This is a legitimate inquiry about a wonderful new story pitch.",
            website_honeypot="http://spam-link.ru",
            form_loaded_at=int((time.time() - 10) * 1000),
        )
        self.assertTrue(is_spam)
        self.assertTrue(any("Honeypot" in r for r in reasons))

    def test_speed_trap_detected(self):
        # Submitted in 0.5 seconds
        is_spam, reasons = ContactSpamDetector.evaluate(
            name="John Doe",
            email="john@example.com",
            subject="Pitching a story",
            message="This is a legitimate inquiry about a wonderful new story pitch.",
            website_honeypot="",
            form_loaded_at=int((time.time() - 0.5) * 1000),
        )
        self.assertTrue(is_spam)
        self.assertTrue(any("Inhuman submission speed" in r for r in reasons))

    def test_user_screenshot_spam_detected(self):
        """
        Tests the exact spam payload from the user's reported screenshot:
        Name: 3o20KTUXsAnK3gQglSH8
        Email: eERn2mgCEjmushvig.azizov@yahoo.com
        Subject: Something else
        Message:
          9CqXt6EMaOifiHAk4eMyK57O8rnEAR
          j4DlirFcZx33rUKWg1WNhkb3r
        """
        is_spam, reasons = ContactSpamDetector.evaluate(
            name="3o20KTUXsAnK3gQglSH8",
            email="eERn2mgCEjmushvig.azizov@yahoo.com",
            subject="Something else",
            message="9CqXt6EMaOifiHAk4eMyK57O8rnEAR\nj4DlirFcZx33rUKWg1WNhkb3r",
            website_honeypot="",
            form_loaded_at=int((time.time() - 15) * 1000),
        )
        self.assertTrue(is_spam)
        # Should flag both suspicious digits/machine token in name AND long unbroken gibberish tokens
        reasons_text = " ".join(reasons)
        self.assertTrue(
            "digits in name" in reasons_text
            or "Machine-generated token" in reasons_text
        )
        self.assertTrue("High-entropy unbroken tokens" in reasons_text)

    def test_clean_human_submission_passes(self):
        is_spam, reasons = ContactSpamDetector.evaluate(
            name="Sagar Kamalam",
            email="sagarkamalam@gmail.com",
            subject="Pitching a story",
            message="Hello Tossatale team, I would love to submit my new historical fiction novella for editorial review.",
            website_honeypot="",
            form_loaded_at=int((time.time() - 10) * 1000),
        )
        self.assertFalse(is_spam)
        self.assertEqual(reasons, [])

    def test_missing_timestamp_passes_if_clean(self):
        is_spam, reasons = ContactSpamDetector.evaluate(
            name="Alice Walker",
            email="alice@example.com",
            subject="Pitching a story",
            message="This is a legitimate inquiry submitted without client timestamp.",
            website_honeypot="",
            form_loaded_at=0,
        )
        self.assertFalse(is_spam)
        self.assertEqual(reasons, [])


class ContactAPIAntiSpamTestCase(TestCase):
    """
    Integration tests for the /api/v1/public/contact/ endpoint.
    """

    def setUp(self):
        self.client = APIClient()
        cache.clear()
        self.admin = User.objects.create_superuser(
            email="admin@tossatale.com",
            password="AdminPassword123!",
            first_name="Admin",
            last_name="User",
        )

    @patch("apps.contacts.services.EmailService.send_contact_admin_notification_email")
    @patch("apps.contacts.services.EmailService.send_contact_confirmation_email")
    def test_legitimate_contact_submission(self, mock_confirm, mock_admin_notify):
        now_ms = int(time.time() * 1000)
        response = self.client.post(
            "/api/v1/public/contact/",
            {
                "name": "Jane Austen",
                "email": "jane@example.com",
                "subject": "Pitching a story",
                "message": "I would love to discuss contributing my upcoming short stories to Tossatale.",
                "website": "",
                "form_loaded_at": now_ms - 10000,  # 10 seconds ago
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.json().get("success"))

        # Verify DB entry
        msg = ContactMessage.objects.get(email="jane@example.com")
        self.assertEqual(msg.status, "NEW")
        self.assertEqual(msg.name, "Jane Austen")

        # Verify emails were dispatched
        self.assertTrue(mock_confirm.called)
        self.assertTrue(mock_admin_notify.called)

    @patch("apps.contacts.services.EmailService.send_contact_admin_notification_email")
    @patch("apps.contacts.services.EmailService.send_contact_confirmation_email")
    def test_spam_submission_silent_discard_no_emails(self, mock_confirm, mock_admin_notify):
        """
        Spam must be saved with status='SPAM' and NEVER trigger admin or visitor emails.
        """
        response = self.client.post(
            "/api/v1/public/contact/",
            {
                "name": "3o20KTUXsAnK3gQglSH8",
                "email": "eERn2mgCEjmushvig.azizov@yahoo.com",
                "subject": "Something else",
                "message": "9CqXt6EMaOifiHAk4eMyK57O8rnEAR\nj4DlirFcZx33rUKWg1WNhkb3r",
                "website": "",
                "form_loaded_at": int(time.time() * 1000) - 15000,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # DB entry must be marked as SPAM
        msg = ContactMessage.objects.get(email="eERn2mgCEjmushvig.azizov@yahoo.com")
        self.assertEqual(msg.status, "SPAM")
        self.assertIn("Flagged as SPAM", msg.admin_notes)

        # NO EMAILS SENT!
        mock_confirm.assert_not_called()
        mock_admin_notify.assert_not_called()

    @patch("apps.contacts.services.EmailService.send_contact_admin_notification_email")
    @patch("apps.contacts.services.EmailService.send_contact_confirmation_email")
    def test_honeypot_triggers_spam(self, mock_confirm, mock_admin_notify):
        response = self.client.post(
            "/api/v1/public/contact/",
            {
                "name": "Bot Name",
                "email": "bot@spamnetwork.com",
                "subject": "Have a question",
                "message": "Buy cheap watches at our site right now!",
                "website": "http://spam-link.com",  # Honeypot filled!
                "form_loaded_at": int(time.time() * 1000) - 8000,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        msg = ContactMessage.objects.get(email="bot@spamnetwork.com")
        self.assertEqual(msg.status, "SPAM")
        self.assertIn("Honeypot", msg.admin_notes)

        mock_confirm.assert_not_called()
        mock_admin_notify.assert_not_called()

    def test_rate_limiting_per_ip_and_email(self):
        """
        Dual rate limit blocks after max submissions in 1 hour.
        """
        now_ms = int(time.time() * 1000)
        payload = {
            "name": "Alice Reader",
            "email": "alice@example.com",
            "subject": "Have a question",
            "message": "This is a legitimate question about reading stories on your platform.",
            "website": "",
            "form_loaded_at": now_ms - 8000,
        }

        # Submissions allowed up to limit (5 in production/tests)
        for _ in range(5):
            res = self.client.post("/api/v1/public/contact/", payload, format="json")
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)

        # 6th blocked by rate limit
        res_blocked = self.client.post("/api/v1/public/contact/", payload, format="json")
        self.assertEqual(res_blocked.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Maximum submission limit reached", res_blocked.json().get("message", ""))

    def test_admin_list_and_filter_spam(self):
        ContactMessage.objects.create(
            name="Good User",
            email="good@example.com",
            subject="Question",
            message="Clean message here.",
            status="NEW",
        )
        ContactMessage.objects.create(
            name="Spam Bot",
            email="bot@example.com",
            subject="Something else",
            message="9CqXt6EMaOifiHAk4eMyK57O8rnEAR",
            status="SPAM",
        )

        self.client.force_authenticate(user=self.admin)
        res_all = self.client.get("/api/v1/admin/contacts/")
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)

        res_spam = self.client.get("/api/v1/admin/contacts/?status=SPAM")
        self.assertEqual(res_spam.status_code, status.HTTP_200_OK)
        spam_items = res_spam.json().get("data", {}).get("results", [])
        self.assertTrue(all(item["status"] == "SPAM" for item in spam_items))

