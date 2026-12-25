from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from app.models import IngestionJobLog


class IngestionJobLogAPITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(
            username="admin_log",
            email="admin_log@example.com",
            password="Password123!",
            is_staff=True,
        )
        self.user_a = User.objects.create_user(
            username="user_a",
            email="user_a@example.com",
            password="Password123!",
        )
        self.user_b = User.objects.create_user(
            username="user_b",
            email="user_b@example.com",
            password="Password123!",
        )

        self.log_a = IngestionJobLog.objects.create(
            file_name="samples_a.csv",
            uploaded_by=self.user_a,
            status="processed",
            total_rows=10,
            accepted_count=10,
        )
        self.log_b = IngestionJobLog.objects.create(
            file_name="batch_b.csv",
            uploaded_by=self.user_b,
            status="failed",
            total_rows=5,
            quarantined_count=5,
        )
        older = IngestionJobLog.objects.create(
            file_name="old_a.csv",
            uploaded_by=self.user_a,
            status="partial",
            total_rows=4,
            accepted_count=2,
            quarantined_count=2,
        )
        IngestionJobLog.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )

        self.url = reverse("ingestion-job-logs")
        self.client = APIClient()

    def test_normal_user_only_sees_own_logs(self):
        self.client.force_authenticate(user=self.user_a)
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 200)
        names = {item["file_name"] for item in res.data}
        self.assertEqual(names, {"samples_a.csv", "old_a.csv"})

    def test_staff_sees_all_logs_and_filters_work(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.get(
            self.url,
            {"status": "failed", "file_name": "batch_b", "uploader_id": self.user_b.id},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 1)
        self.assertEqual(res.data[0]["file_name"], "batch_b.csv")

    def test_date_range_filter(self):
        self.client.force_authenticate(user=self.user_a)
        self.log_a.refresh_from_db()
        target_day = timezone.localtime(self.log_a.created_at).date().isoformat()
        res = self.client.get(self.url, {"from_date": target_day, "to_date": target_day})
        self.assertEqual(res.status_code, 200)
        self.assertEqual([item["file_name"] for item in res.data], ["samples_a.csv"])
