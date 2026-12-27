"""
tests/test_series_bulk_submit.py — Integration tests for Series One-Click Bulk Chapter Submission
"""
from unittest.mock import patch
import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.categories.models import Category
from apps.stories.models import Story, StoryChapter
from apps.writers.models import WriterProfile
from common.constants import StoryStatus, UserRole

User = get_user_model()


@pytest.mark.django_db
class TestSeriesBulkChapterSubmit:
    def setup_method(self):
        self.client = APIClient()
        self.writer_user = User.objects.create_user(
            email="series_writer@tossatale.com",
            password="StrongPassword123!",
            first_name="Maya",
            last_name="Sen",
            role=UserRole.WRITER,
            is_email_verified=True,
        )
        self.other_writer_user = User.objects.create_user(
            email="other_writer@tossatale.com",
            password="StrongPassword123!",
            first_name="Other",
            last_name="Author",
            role=UserRole.WRITER,
            is_email_verified=True,
        )
        self.admin_user = User.objects.create_superuser(
            email="series_admin@tossatale.com",
            password="AdminPassword123!",
            first_name="Chief",
            last_name="Editor",
        )
        self.writer_profile = WriterProfile.objects.create(
            user=self.writer_user,
            slug="maya-sen-bulk",
        )
        self.category = Category.objects.create(
            name="Mystery",
            slug="mystery-bulk",
            category_type="STORY",
            is_active=True,
        )
        self.story = Story.objects.create(
            writer=self.writer_profile,
            created_by=self.writer_user,
            category=self.category,
            title="Chronicles of the Monsoon",
            slug="chronicles-of-the-monsoon",
            subtitle="Four seasons of secrets.",
            content="",
            is_multi_chapter=True,
            status=StoryStatus.DRAFT,
        )
        self.ch1 = StoryChapter.objects.create(
            story=self.story,
            order=1,
            title="Chapter 1: Rain",
            content="The monsoon arrived earlier than anyone in the valley expected, carrying old letters down the stone steps.",
            status=StoryStatus.DRAFT,
        )
        self.ch2 = StoryChapter.objects.create(
            story=self.story,
            order=2,
            title="Chapter 2: Lanterns",
            content="By nightfall the lanterns along the river were lit one by one as the ferryman waited by the pier.",
            status=StoryStatus.DRAFT,
        )

    @patch("apps.notifications.tasks.send_story_submission_email")
    def test_writer_bulk_submit_all_draft_chapters_success(self, mock_notify):
        self.client.force_authenticate(user=self.writer_user)
        res = self.client.post(
            f"/api/v1/writer/stories/{self.story.slug}/chapters/submit-all/",
            {},
            format="json",
        )
        assert res.status_code == status.HTTP_200_OK
        payload = res.json()
        assert payload["success"] is True
        assert payload["data"]["submitted_count"] == 2

        self.ch1.refresh_from_db()
        self.ch2.refresh_from_db()
        self.story.refresh_from_db()

        assert self.ch1.status == StoryStatus.PENDING_REVIEW
        assert self.ch2.status == StoryStatus.PENDING_REVIEW
        assert self.story.status == StoryStatus.PENDING_REVIEW
        # Single consolidated editorial email instead of N separate emails
        assert mock_notify.call_count == 1

    def test_writer_bulk_submit_blocks_when_chapter_incomplete_and_keeps_atomic(self):
        StoryChapter.objects.create(
            story=self.story,
            order=3,
            title="Chapter 3: Empty",
            content="Too short",
            status=StoryStatus.DRAFT,
        )
        self.client.force_authenticate(user=self.writer_user)
        res = self.client.post(
            f"/api/v1/writer/stories/{self.story.slug}/chapters/submit-all/",
            {},
            format="json",
        )
        assert res.status_code == status.HTTP_400_BAD_REQUEST

        # Verify atomic behavior: ch1 and ch2 remain DRAFT
        self.ch1.refresh_from_db()
        self.ch2.refresh_from_db()
        assert self.ch1.status == StoryStatus.DRAFT
        assert self.ch2.status == StoryStatus.DRAFT

    def test_other_writer_cannot_bulk_submit_another_authors_series(self):
        self.client.force_authenticate(user=self.other_writer_user)
        res = self.client.post(
            f"/api/v1/writer/stories/{self.story.slug}/chapters/submit-all/",
            {},
            format="json",
        )
        assert res.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND)

    def test_admin_bulk_submit_publishes_all_chapters_directly(self):
        self.client.force_authenticate(user=self.admin_user)
        res = self.client.post(
            f"/api/v1/admin/stories/{self.story.slug}/chapters/submit-all/",
            {},
            format="json",
        )
        assert res.status_code == status.HTTP_200_OK
        payload = res.json()
        assert payload["data"]["submitted_count"] == 2

        self.ch1.refresh_from_db()
        self.ch2.refresh_from_db()
        self.story.refresh_from_db()

        assert self.ch1.status == StoryStatus.PUBLISHED
        assert self.ch2.status == StoryStatus.PUBLISHED
        assert self.story.status == StoryStatus.PUBLISHED
