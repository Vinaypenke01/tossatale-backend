"""
apps/contacts/serializers.py — Serializers for Contact System per §21
"""
import re
from rest_framework import serializers
from apps.contacts.models import ContactMessage


ALLOWED_SUBJECT_OPTIONS = [
    "Pitching a story",
    "Giftcard help",
    "Have a question",
    "Something else",
]


class PublicContactSubmissionSerializer(serializers.Serializer):
    """
    Serializer for public contact form submissions with built-in anti-spam fields.
    """
    name = serializers.CharField(max_length=150, min_length=2, trim_whitespace=True)
    email = serializers.EmailField(max_length=254)
    subject = serializers.CharField(max_length=255, required=False, default="Pitching a story", trim_whitespace=True)
    message = serializers.CharField(min_length=10, max_length=5000, trim_whitespace=True)

    # Anti-spam fields
    website = serializers.CharField(required=False, allow_blank=True, default="")
    form_loaded_at = serializers.IntegerField(required=False, default=0)

    def validate_name(self, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise serializers.ValidationError("Name must be at least 2 characters long.")
        if len(value) > 100:
            raise serializers.ValidationError("Name cannot exceed 100 characters.")

        # Reject names containing links or emails
        if re.search(r"https?://|www\.|@|\.com|\.net|\.org|\.xyz", value, re.IGNORECASE):
            raise serializers.ValidationError("Name cannot contain URLs or email addresses.")

        return value

    def validate_subject(self, value: str) -> str:
        value = value.strip()
        if not value:
            return "Pitching a story"
        if len(value) > 200:
            raise serializers.ValidationError("Subject cannot exceed 200 characters.")
        return value

    def validate_message(self, value: str) -> str:
        value = value.strip()
        if len(value) < 10:
            raise serializers.ValidationError("Message must be at least 10 characters long.")
        if len(value) > 5000:
            raise serializers.ValidationError("Message cannot exceed 5000 characters.")
        return value


class ContactMessageSerializer(serializers.ModelSerializer):
    """
    Admin serializer for ContactMessage listing and detail.
    """
    resolved_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ContactMessage
        fields = [
            "id",
            "name",
            "email",
            "subject",
            "message",
            "status",
            "ip_address",
            "admin_notes",
            "resolved_by",
            "resolved_by_name",
            "resolved_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "created_at",
            "updated_at",
            "ip_address",
            "resolved_by_name",
        ]

    def get_resolved_by_name(self, obj) -> str | None:
        if obj.resolved_by:
            return obj.resolved_by.get_full_name() or obj.resolved_by.email
        return None

