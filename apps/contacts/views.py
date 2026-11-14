"""
apps/contacts/views.py — Contact Form Views and Admin Management per §21
"""
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.contacts.models import ContactMessage
from apps.contacts.serializers import ContactMessageSerializer, PublicContactSubmissionSerializer
from apps.contacts.services import ContactService
from common.constants import ContactStatus
from common.exceptions import ServiceValidationError
from common.pagination import StandardResultsSetPagination
from common.permissions import IsAdmin
from common.responses import created_response, success_response


class PublicContactFormView(APIView):
    """
    Public endpoint for contact form submissions with integrated multi-layered
    anti-spam analysis (honeypots, submission duration, token entropy).
    """
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "contact_submit"

    def post(self, request):
        raw_ip = (
            request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
            or request.META.get("REMOTE_ADDR", "unknown")
        )
        ip = str(raw_ip) if raw_ip else "unknown"

        serializer = PublicContactSubmissionSerializer(data=request.data)
        if not serializer.is_valid():
            first_err = next(iter(serializer.errors.values()))
            err_msg = first_err[0] if isinstance(first_err, list) and first_err else str(first_err)
            raise ServiceValidationError(err_msg)

        msg, _ = ContactService.handle_submission(
            data=serializer.validated_data,
            ip=ip,
        )

        return created_response(
            data={"id": str(msg.id)},
            message="Thank you for contacting Tossatale! We will get back to you shortly.",
        )


class AdminContactMessageListView(APIView):
    """
    Admin view to inspect, filter, and triage contact messages.
    """
    permission_classes = [IsAuthenticated, IsAdmin]
    pagination_class = StandardResultsSetPagination

    def get(self, request):
        queryset = ContactMessage.objects.all().order_by("-created_at")

        raw_status = request.query_params.get("status")
        if raw_status:
            status_param = str(raw_status).strip().upper()
            if status_param and status_param != "ALL":
                queryset = queryset.filter(status=status_param)

        raw_search = request.query_params.get("search")
        if raw_search:
            search_param = str(raw_search).strip()
            if search_param:
                search_q = Q(
                    Q(name__icontains=search_param),
                    Q(email__icontains=search_param),
                    Q(subject__icontains=search_param),
                    _connector=Q.OR,
                )
                queryset = queryset.filter(search_q)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request)
        if page is not None:
            serializer = ContactMessageSerializer(page, many=True)
            return paginator.get_paginated_response(serializer.data)

        serializer = ContactMessageSerializer(queryset, many=True)
        return success_response(data=serializer.data)


class AdminContactMessageResolveView(APIView):
    """
    Admin action to mark a contact message as RESOLVED, SPAM, or update notes.
    """
    permission_classes = [IsAuthenticated, IsAdmin]

    def post(self, request, pk):
        msg = get_object_or_404(ContactMessage, pk=pk)
        raw_action = request.data.get("action") if isinstance(request.data, dict) else None
        action = str(raw_action or "RESOLVE").strip().upper()

        if action == "SPAM":
            msg.status = ContactStatus.SPAM
        elif action in [ContactStatus.NEW, ContactStatus.IN_PROGRESS]:
            msg.status = action
            msg.resolved_by = None
            msg.resolved_at = None
        else:
            msg.status = ContactStatus.RESOLVED
            if request.user and request.user.is_authenticated:
                msg.resolved_by = request.user
            msg.resolved_at = timezone.now()

        if isinstance(request.data, dict) and "admin_notes" in request.data:
            msg.admin_notes = str(request.data.get("admin_notes") or "").strip()

        msg.save()
        return success_response(message=f"Contact message marked as {msg.status}.")
