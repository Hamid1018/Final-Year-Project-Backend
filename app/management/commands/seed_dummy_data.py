from datetime import timedelta
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from app import choices
from app.models import (
    Analysis,
    Component,
    Customer,
    DynamicFormEntry,
    DynamicFormEntryAnalysis,
    DynamicRequestEntry,
    Grade,
    IncomingMaterialSampleInspection,
    Instrument,
    InstrumentHistory,
    Inventory,
    Investigation,
    List,
    Notification,
    Product,
    ProductSamplingGrade,
    ProductSamplingGradeAnalysis,
    RequestField,
    RequestForm,
    SampleAnalysisResult,
    SampleField,
    SampleForm,
    SamplingPoint,
    Stock,
    TestMethod,
    Unit,
    Value,
    UserGroup,
)


class Command(BaseCommand):
    help = "Seed dummy data across PiLIMS app models using exact choices"

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()
        today = timezone.now().date()

        # 1. Users
        demo_user, created_user = User.objects.get_or_create(
            email="qa.demo@pilims.local",
            defaults={
                "username": "qa_demo",
                "name": "QA Demo Analyst",
                "role": choices.UserRole.USER,
                "is_active": True,
            },
        )
        if created_user or not demo_user.has_usable_password():
            demo_user.set_password("DemoPass123!")
            demo_user.save()

        admin_user, created_admin = User.objects.get_or_create(
            email="qa.admin@pilims.local",
            defaults={
                "username": "qa_admin",
                "name": "QA Manager Admin",
                "role": choices.UserRole.ADMIN,
                "is_staff": True,
                "is_active": True,
            },
        )
        if created_admin or not admin_user.has_usable_password():
            admin_user.set_password("AdminPass123!")
            admin_user.save()

        # 2. UserGroup
        qc_group, _ = UserGroup.objects.get_or_create(name="QC Lab Group")
        qc_group.users.add(demo_user, admin_user)

        # 3. Unit
        ppm_unit, _ = Unit.objects.get_or_create(
            name="Parts Per Million",
            defaults={"symbol": "ppm", "description": "Concentration unit"},
        )
        ppm_unit.user_groups.add(qc_group)

        kg_unit, _ = Unit.objects.get_or_create(
            name="Kilogram",
            defaults={"symbol": "kg", "description": "Mass / quantity unit"},
        )
        kg_unit.user_groups.add(qc_group)

        # 4. List & Values (ListType exact choices)
        status_list, _ = List.objects.get_or_create(
            name="Sample Condition Options",
            defaults={
                "type": choices.ListType.SAMPLEFORMFIELD,
                "description": "Default condition list for sample form fields",
            },
        )
        status_list.user_groups.add(qc_group)

        for val_text in ["Intact", "Sealed", "Damaged"]:
            Value.objects.get_or_create(list=status_list, value=val_text)

        # 5. TestMethod
        method, _ = TestMethod.objects.get_or_create(
            name="USP <621> Chromatography Assay",
            defaults={
                "description": "Standard analytical test method for assay",
            },
        )
        method.user_groups.add(qc_group)

        # 6. Instrument & InstrumentHistory (ActionType exact choices)
        instrument, _ = Instrument.objects.get_or_create(
            name="HPLC-Shimadzu-01",
            defaults={
                "vendor": "Shimadzu",
                "manufacturer": "Shimadzu Corp",
                "serial_no": "SH-908231",
                "model_no": "LC-20AD",
                "description": "High Performance Liquid Chromatography system",
                "calibration_period": 180,
                "prevention_period": 90,
                "status": Instrument.STATUS_IN_SERVICE,
            },
        )
        instrument.user_groups.add(qc_group)

        if not InstrumentHistory.objects.filter(
            instrument=instrument,
            action_type=choices.ActionType.CALIBRATION,
            start_date=today - timedelta(days=15),
        ).exists():
            InstrumentHistory.objects.create(
                instrument=instrument,
                action_type=choices.ActionType.CALIBRATION,
                start_date=today - timedelta(days=15),
            )

        if not InstrumentHistory.objects.filter(
            instrument=instrument,
            action_type=choices.ActionType.PREVENTION,
            start_date=today - timedelta(days=10),
        ).exists():
            InstrumentHistory.objects.create(
                instrument=instrument,
                action_type=choices.ActionType.PREVENTION,
                start_date=today - timedelta(days=10),
            )

        # 7. Inventory & Stock
        inventory, _ = Inventory.objects.get_or_create(
            name="Acetonitrile HPLC Grade",
            defaults={
                "type": "Solvent",
                "location": "Chemical Store A",
                "unit": kg_unit,
                "total_quantity": 50,
                "description": "Solvent stock for mobile phase",
                "supplier_name": "Merck",
                "batch_no": "BATCH-ACN-01",
            },
        )
        inventory.user_groups.add(qc_group)

        Stock.objects.get_or_create(
            inventory=inventory,
            batch_no="BATCH-ACN-01",
            defaults={
                "stock_date": today - timedelta(days=10),
                "expiration_date": today + timedelta(days=365),
                "notes": "Initial stock entry",
                "quantity": 50,
            },
        )

        # 8. Product & IncomingMaterialSampleInspection
        product, _ = Product.objects.get_or_create(
            name="Wheat Flour Batch A",
            defaults={
                "version": 1,
                "description": "Raw material flour sample for QC testing",
                "product_type": "RAW_MATERIALS",
                "document_code": "DOC-WF-001",
                "specification_number": "SPEC-102",
                "erp_code": "ERP-WF-01",
                "sample_quantity": "500 g",
                "shelf_life": "12 months",
            },
        )
        product.user_groups.add(qc_group)

        inspection, _ = IncomingMaterialSampleInspection.objects.get_or_create(
            grn_number="GRN-2026-001",
            defaults={
                "material": product,
                "material_type": "RAW_MATERIALS",
                "sampling_type": "low_risk",
                "leakage_contamination": "none",
                "outer_packaging_condition": "good",
                "container_sealing_closure": "good",
                "material_visual_appearance": "normal",
                "msds_sds": "available",
                "coa": "available",
                "sampling_level_applied": ["unit"],
                "no_of_cartons_to_be_opened": 2,
                "retain_sample_quantity": "100 g",
                "received_total_number": 250.00,
                "received_total_unit": "kg",
                "vendor_lot_number": "LOT-WF-88",
                "clarity": "clear",
                "item_description": "present",
                "supplier_name": "present",
                "supplier_lot_number": "present",
                "manufacturing_date": "present",
                "expiry_date": "present",
                "number_of_containers_to_be_opened": 2,
                "sampled_quantity": "200 g",
                "sampled_by": demo_user.name,
                "container_sealed_after_sampling": True,
                "container_labeled_after_sealed": True,
                "checked_by": demo_user.name,
                "checked_sign_date": today,
                "decision": "accepted",
                "accepted_quantity": 250,
                "approval_status": "pending",
                "manufacturing_actual_date": today - timedelta(days=20),
                "expiry_actual_date": today + timedelta(days=340),
            },
        )

        # 9. Analysis & Component (ComponentTypes & RoundingChoices exact choices)
        analysis, _ = Analysis.objects.get_or_create(
            name="Moisture & Purity Assay",
            defaults={
                "alias_name": "Assay-01",
                "version": 1,
                "type": "Chemical",
                "test_method": method,
                "price": 2500.0,
                "description": "Routine assay and moisture check",
            },
        )
        analysis.user_groups.add(qc_group)
        analysis.instruments.add(instrument)

        component, _ = Component.objects.get_or_create(
            name="Moisture Content",
            analysis=analysis,
            defaults={
                "type": choices.ComponentTypes.NUMBERIC,
                "unit": ppm_unit,
                "description": "Measured moisture level",
                "minimum": 0.0,
                "maximum": 14.0,
                "rounding": choices.RoundingChoices.HALF_UP,
                "decimal_places": 2,
                "acceptance_criteria": "<= 14.0",
            },
        )

        # 10. SamplingPoint, Grade & ProductSamplingGradeAnalysis
        sampling_point, _ = SamplingPoint.objects.get_or_create(name="Receiving Dock")
        grade, _ = Grade.objects.get_or_create(name="Grade A")
        psg, _ = ProductSamplingGrade.objects.get_or_create(
            product=product,
            sampling_point=sampling_point,
            grade=grade,
        )
        ProductSamplingGradeAnalysis.objects.get_or_create(
            product_sampling_grade=psg,
            analysis=analysis,
            defaults={"display_order": 1},
        )

        # 11. SampleForm, SampleField & DynamicFormEntry
        sample_form, _ = SampleForm.objects.get_or_create(
            sample_name="Routine Raw Material Sample Form",
            defaults={
                "version": 1,
                "description": "Standard sample intake form",
            },
        )
        sample_form.group_analysis_list.add(analysis)
        sample_form.user_groups.add(qc_group)

        SampleField.objects.get_or_create(
            sample_form=sample_form,
            field_name="Batch Number",
            defaults={
                "field_property": "text",
                "order": 1,
                "required": True,
            },
        )

        entry = DynamicFormEntry.objects.filter(
            form=sample_form, atr_number="ATR-2026-001"
        ).first()
        if not entry:
            entry = DynamicFormEntry.objects.create(
                form=sample_form,
                data={"Batch Number": "BATCH-WF-001", "Product": product.name},
                status="in_progress",
                analyst=demo_user,
                logged_by=demo_user,
                comment="Seeded sample entry for testing",
                retaining_sample_location="Shelf R-04",
                inspection=inspection,
                atr_number="ATR-2026-001",
            )
            entry.user_groups.add(qc_group)
            dfea = DynamicFormEntryAnalysis.objects.create(
                entry=entry,
                analysis=analysis,
                display_order=1,
            )
            dfea.components.add(component)

        # 12. Customer, RequestForm, RequestField & DynamicRequestEntry
        customer, _ = Customer.objects.get_or_create(
            email="client@acme-foods.local",
            defaults={
                "name": "Tariq Mahmood",
                "mobile": "+923001234567",
                "company_name": "Acme Foods Ltd",
                "country": "Pakistan",
                "city": "Lahore",
                "address": "Sundar Industrial Estate, Lahore",
                "description": "Regular testing customer",
            },
        )

        req_form, _ = RequestForm.objects.get_or_create(
            request_name="External Sample Testing Request",
            defaults={
                "version": 1,
                "request_type": "normal",
                "customer_name": customer,
                "description": "Customer request form",
            },
        )
        req_form.sample_form.add(sample_form)
        req_form.user_groups.add(qc_group)

        RequestField.objects.get_or_create(
            request_form=req_form,
            field_name="PO Reference",
            defaults={
                "field_property": "text",
                "order": 1,
                "required": False,
            },
        )

        if not DynamicRequestEntry.objects.filter(
            request_form=req_form, comment="Seeded customer request"
        ).exists():
            req_entry = DynamicRequestEntry.objects.create(
                request_form=req_form,
                data={"PO Reference": "PO-9901"},
                status="initiated",
                analyst=demo_user,
                logged_by=demo_user,
                comment="Seeded customer request",
            )
            req_entry.analyses.add(analysis)

        # 13. Investigation, SampleAnalysisResult & Notification
        Investigation.objects.get_or_create(
            sample=entry,
            rejection_reason=(
                f"[{choices.NonconformityCategory.EQUIPMENT_CALIBRATION} / "
                f"{choices.SeverityLevel.MAJOR}] Calibration check deviation on sample"
            ),
            defaults={
                "corrective_actions": "Re-verify balance calibration and re-run test",
                "preventive_actions": "Add daily pre-run checklist",
                "acceptance_status": "pending",
            },
        )

        SampleAnalysisResult.objects.get_or_create(
            sample_id=entry.sample_text_id or f"SMP-{entry.id}",
            product_name=product.name,
            analysis_name=analysis.name,
            defaults={
                "result": "11.4",
                "unit": ppm_unit.symbol,
                "time": timezone.now(),
                "status": "pending",
            },
        )

        Notification.objects.get_or_create(
            title="Dummy Sample Logged",
            defaults={
                "notification_type": "sample_logged",
                "audience": "all",
                "message": f"Sample {entry.sample_text_id} seeded for UI testing.",
                "sample": entry,
            },
        )

        self.stdout.write(
            self.style.SUCCESS("Dummy data seeding completed with exact choices.")
        )