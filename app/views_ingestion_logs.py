from datetime import datetime, time

from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import generics, permissions
from rest_framework.serializers import ModelSerializer

from app.models import IngestionJobLog


class IngestionJobLogSerializer(ModelSerializer):
    class Meta:
        model = IngestionJobLog
        fields = [
            "id",
            "file_name",
            "checksum",
            "uploaded_by",
            "status",
            "total_rows",
            "accepted_count",
            "quarantined_count",
            "retry_count",
            "archive_path",
            "quarantine_path",
            "error_summary",
            "started_at",
            "finished_at",
            "created_at",
        ]


class IngestionLogPermission(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        return obj.uploaded_by_id == user.id


class IngestionJobLogListView(generics.ListAPIView):
    serializer_class = IngestionJobLogSerializer
    permission_classes = [permissions.IsAuthenticated, IngestionLogPermission]

    def get_queryset(self):
        user = self.request.user
        qs = IngestionJobLog.objects.select_related("uploaded_by")
        if not (user.is_staff or user.is_superuser):
            qs = qs.filter(uploaded_by=user)

        status_val = (self.request.query_params.get("status") or "").strip().lower()
        file_name = (self.request.query_params.get("file_name") or "").strip()
        uploader_id = (self.request.query_params.get("uploader_id") or "").strip()
        from_date = parse_date(self.request.query_params.get("from_date") or "")
        to_date = parse_date(self.request.query_params.get("to_date") or "")

        tz = timezone.get_current_timezone()
        if status_val:
            qs = qs.filter(status=status_val)
        if file_name:
            qs = qs.filter(file_name__icontains=file_name)
        if uploader_id and (user.is_staff or user.is_superuser):
            qs = qs.filter(uploaded_by_id=uploader_id)
        if from_date:
            start_dt = timezone.make_aware(datetime.combine(from_date, time.min), tz)
            qs = qs.filter(created_at__gte=start_dt)
        if to_date:
            end_dt = timezone.make_aware(datetime.combine(to_date, time.max), tz)
            qs = qs.filter(created_at__lte=end_dt)
        return qs

