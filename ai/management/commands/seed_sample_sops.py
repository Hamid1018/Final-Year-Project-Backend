from datetime import date

from django.core.management.base import BaseCommand

from ai.models import SOPDocument
from ai.services.sop_retrieval import index_sop_document

SYNTHETIC_SOPS = [
    {
        "document_code": "SOP-CAL-001",
        "version": "2.1",
        "title": "Equipment Calibration, Verification & Out-of-Service Lockout",
        "status": "effective",
        "iso17025_clause": "6.4",
        "category": "Equipment & Metrology",
        "owner_role": "Equipment Manager",
        "effective_date": date(2026, 1, 15),
        "review_due_date": date(2027, 1, 15),
        "raw_content": """1.1 Purpose and Scope
This procedure governs calibration scheduling, intermediate performance checks, certificate verification, and out-of-service lockout for all analytical and measuring instruments in piLIMS. It applies to Laboratory Analysts, Equipment Managers, and Quality Managers under ISO/IEC 17025 Clause 6.4.

2.1 Routine Calibration Schedule and Alerts
Each critical instrument must have a documented calibration interval and next calibration due date recorded in piLIMS. Automated reminders are issued 30 calendar days and 7 calendar days prior to the due date. Only calibration certificates issued by ISO/IEC 17025 accredited bodies are accepted for metrological traceability.

3.1 Verification of Calibration Certificates
Upon receiving a calibration certificate, upload the PDF or scan into piLIMS Smart Document Import and verify the certificate number, serial number, asset ID, calibration date, next due date, reference standard traceability, and expanded measurement uncertainty. Any calibration point marked FAIL must halt release of the instrument until corrective maintenance and re-calibration pass.

4.2 Overdue or Out-of-Tolerance Equipment Lockout
If an instrument calibration date is overdue, fails an intermediate verification check, or drops out of tolerance, the analyst must stop using it immediately and notify the Equipment Manager. Tag the physical unit as OUT OF SERVICE and change its status to out_of_service in piLIMS so it cannot be selected on active result worksheets. Open a nonconforming work record under SOP-NCW-003 to evaluate the impact on all samples tested since the last passing verification check.""",
    },
    {
        "document_code": "SOP-SMP-002",
        "version": "1.4",
        "title": "Sample Reception, Chain of Custody, Storage & Disposal",
        "status": "effective",
        "iso17025_clause": "7.4",
        "category": "Sample Handling",
        "owner_role": "Sample Reception Officer",
        "effective_date": date(2026, 2, 1),
        "review_due_date": date(2027, 2, 1),
        "raw_content": """1.1 Receipt Inspection Criteria
On arrival, inspect every incoming sample for container sealing, outer packaging condition, leakage or contamination, label legibility, and accompanying paperwork (Test Request Form or Chain of Custody). Record all observations in piLIMS Sample Reception before moving the item into testing. Samples failing acceptance criteria must be placed ON HOLD with a documented reason and customer notification.

2.1 Unique Identification and Labeling
Every accepted sample receives a unique piLIMS Sample ID and printable QR or barcode label. Attach the label securely to the primary container so traceability is preserved across sub-sampling, storage, and analysis.

3.1 Chain of Custody and Storage Conditions
Log every transfer between staff members and storage locations with from-user, to-user, timestamp, and reason. Store samples in designated areas matching required environmental limits (for example, ambient 20-25 C or refrigerated 2-8 C). If a storage excursion occurs, raise an alert and document affected sample IDs for Technical Reviewer assessment.

4.1 Retention Period and Approved Disposal
Retain analyzed samples according to the product retention policy (default 30 calendar days after final report release unless client contract specifies otherwise). Disposal requires authorization by the Laboratory Manager or designated technician. Record disposal date, method, authorizer, and witness in piLIMS; disposed samples are permanently locked from new test entry.""",
    },
    {
        "document_code": "SOP-NCW-003",
        "version": "3.0",
        "title": "Nonconforming Work Handling, Impact Assessment & CAPA",
        "status": "effective",
        "iso17025_clause": "7.10",
        "category": "Quality Management",
        "owner_role": "Quality Manager",
        "effective_date": date(2026, 3, 10),
        "review_due_date": date(2027, 3, 10),
        "raw_content": """1.1 Identifying Nonconforming Work
Nonconforming work occurs whenever testing, calibration, QC checks, environmental conditions, or reporting deviate from laboratory procedures or agreed customer requirements. Sources include failed QC rules, overdue instruments, customer complaints, supplier CoA failures, or internal audit findings.

2.1 Immediate Containment and Hold
Any staff member detecting a nonconformity must immediately halt affected work if validity of results is at risk, place impacted samples and unreleased test reports on hold in piLIMS, and log an Investigation record describing the incident, lab section, affected asset or batch, and date.

3.1 Risk Classification and Impact Assessment
The Quality Manager classifies severity (Low, Minor, Major, Critical) and root-cause category (Man, Machine, Method, Material, Measurement, Environment) with technical review of potentially affected previously released reports. Where invalid results were reported to customers, issue formal customer notification and consider report recall or amendment under SOP-RPT-006.

4.1 Root Cause Analysis and CAPA Closure
For Major or Critical nonconformities, perform a structured 5-Whys causal chain and 6M Fishbone analysis. The AI CAPA Assistant may generate advisory drafts, but all root causes, corrective actions, preventive actions, and owners must be reviewed and formally approved by the Quality Manager. CAPA closure requires a documented effectiveness check (for example, auditing 20 random records after 90 days with zero recurrence).""",
    },
    {
        "document_code": "SOP-DOC-004",
        "version": "2.0",
        "title": "Controlled Document Lifecycle, Versioning & Retention",
        "status": "effective",
        "iso17025_clause": "8.3",
        "category": "Document Control",
        "owner_role": "Document Controller",
        "effective_date": date(2026, 1, 20),
        "review_due_date": date(2027, 1, 20),
        "raw_content": """1.1 Document Registration and Statuses
All SOPs, policies, forms, and work instructions must be registered in the controlled document register with a unique document code, owner role, version number, effective date, review due date, and ISO/IEC 17025 clause mapping. Allowed lifecycle statuses are draft, effective, superseded, and withdrawn.

2.1 Revision Review and Approval
Proposed changes are authored as draft revisions and must not replace the currently effective version until reviewed and electronically approved by an authorized approver. Each revision must include a summary of changes. Only effective versions may be used for routine laboratory work and indexed by the SOP AI Assistant.

3.1 Archival and Read-Acknowledgment
When a new version becomes effective, the prior version transitions to superseded status and is retained in the read-only audit archive. Impacted analysts must record read-and-understood acknowledgment with user ID and timestamp. Obsolete copies must not be kept at laboratory benches.""",
    },
    {
        "document_code": "SOP-QC-005",
        "version": "1.2",
        "title": "Quality Control, Control Charts & Westgard Rule Violations",
        "status": "effective",
        "iso17025_clause": "7.7",
        "category": "Quality Control",
        "owner_role": "QC Reviewer",
        "effective_date": date(2026, 4, 5),
        "review_due_date": date(2027, 4, 5),
        "raw_content": """1.1 Control Sample Schedule
Run required blanks, certified reference materials (CRMs), duplicates, spikes, and check standards at the frequency defined in the approved test method. Record every control measurement in piLIMS linked to the method, instrument, and analytical batch.

2.1 Control Charts and Limits
Plot chronological QC measurements on Levey-Jennings or Shewhart control charts displaying the target mean, warning limits (+-2 SD), and action limits (+-3 SD). Monitor drift, shifts, and trends proactively across runs.

3.1 Actions on Westgard Rule Breaches
Warning rules (such as 1-2s) require closer inspection of the run and verification of instrument readiness. Rejection rules (such as 1-3s, 2-2s, R-4s, 4-1s, or 10x mean bias) require placing the entire analytical batch ON HOLD immediately. Do not release patient or client results until a Technical Reviewer completes a root-cause check, corrects the issue, and authorizes re-testing or documented release.

4.1 Proficiency Testing Follow-Up
Track external proficiency testing rounds and z-scores in piLIMS. Any questionable (|z| >= 2) or unacceptable (|z| >= 3) z-score triggers a documented investigation and CAPA under SOP-NCW-003.""",
    },
    {
        "document_code": "SOP-RPT-006",
        "version": "1.5",
        "title": "Technical Review, Reporting of Results & Amended Reports",
        "status": "effective",
        "iso17025_clause": "7.8",
        "category": "Reporting",
        "owner_role": "Technical Manager",
        "effective_date": date(2026, 2, 25),
        "review_due_date": date(2027, 2, 25),
        "raw_content": """1.1 Pre-Release Technical Review
Before any test report is released, an authorized Technical Reviewer must verify raw observations, calculations, units, rounding rules, QC validity, equipment calibration eligibility, and stated measurement uncertainty. Unreleased draft previews must be clearly watermarked DRAFT / UNRELEASED and may not be sent to customers.

2.1 Electronic Sign-Off and QR Verification
Final reports require approval by an authorized signatory and are generated directly from piLIMS to avoid manual transcription errors. Each released PDF embeds a verification QR code pointing to a read-only authenticity check showing valid or superseded status without exposing restricted client data.

3.1 Issuing Amended or Reissued Reports
If an error, transcription mistake, or updated test result is discovered after release, withdraw the original report immediately and issue an amended report with a unique identifier. Under ISO/IEC 17025 Clause 7.8.8, the amended report must explicitly reference the original report number, clearly state the amendment reason and changed values, and retain both original and replacement versions in the audit archive.""",
    },
    {
        "document_code": "SOP-CAL-001",
        "version": "1.0",
        "title": "Equipment Calibration (Legacy Superseded Version)",
        "status": "superseded",
        "iso17025_clause": "6.4",
        "category": "Equipment & Metrology",
        "owner_role": "Equipment Manager",
        "effective_date": date(2024, 1, 1),
        "review_due_date": date(2025, 1, 1),
        "raw_content": """1.1 Legacy Superseded Policy
LEGACY TEST RECORD — superseded by v2.1. Old policy allowed manual spreadsheet tracking of overdue instruments with 90-day grace periods. This document must NEVER be retrieved by the SOP AI Assistant.""",
    },
    {
        "document_code": "SOP-ENV-007",
        "version": "0.9",
        "title": "Environmental Monitoring Draft Procedure",
        "status": "draft",
        "access_level": "standard",
        "iso17025_clause": "6.3",
        "category": "Facilities & Environment",
        "owner_role": "Facility Manager",
        "effective_date": None,
        "review_due_date": None,
        "raw_content": """1.1 Unapproved Draft
UNAPPROVED DRAFT — do not distribute or follow in routine laboratory work. Draft notes for future automated IoT sensor thresholds.""",
    },
    {
        "document_code": "SOP-AUD-008",
        "version": "1.0",
        "title": "Internal Audit Findings, Impartiality & Management Review",
        "status": "effective",
        "access_level": "confidential",
        "allowed_role_names": ["Quality Manager", "Document Controller", "Lab Admin", "Admin1"],
        "iso17025_clause": "8.8",
        "category": "Audit & Governance",
        "owner_role": "Quality Manager",
        "effective_date": date(2026, 3, 15),
        "review_due_date": date(2027, 3, 15),
        "raw_content": """1.1 Confidential Internal Audit Protocol
This controlled procedure is restricted to Quality Managers, Document Controllers, Internal Auditors, and System Administrators under ISO/IEC 17025 Clause 8.8 and Clause 4.1 (Impartiality).

2.1 Escalating Impartiality Threats and Audit Nonconformities
When an internal audit uncovers commercial pressure, conflict of interest, or systemic falsification risk, record the finding in the confidential audit log, assign an independent reviewer with no operational stake in the tested batch, and initiate a Critical CAPA within 24 hours.

3.1 Management Review Evidence Pack
Before annual Management Review, compile audit closure rates, proficiency testing z-score trends, customer complaints, and hash-chained audit trail integrity reports for executive sign-off.""",
    },
    {
        "document_code": "SOP-SEC-009",
        "version": "1.0",
        "title": "Sample Tampering, Data Integrity & Access Escalation",
        "status": "effective",
        "access_level": "restricted",
        "allowed_role_names": ["Quality Manager", "Technical Manager", "Lab Admin", "Admin1"],
        "iso17025_clause": "4.2",
        "category": "Security & Data Integrity",
        "owner_role": "Technical Manager",
        "effective_date": date(2026, 3, 20),
        "review_due_date": date(2027, 3, 20),
        "raw_content": """1.1 Restricted Data Integrity & Confidentiality Controls
Under ISO/IEC 17025 Clause 4.2 and ALCOA+ principles, suspected sample tampering, unauthorized audit-log modification, or client data leakage must be escalated immediately to the Technical Manager and Quality Manager.

2.1 Account Lockout and Forensic Preservation
Preserve the original electronic record, freeze user write access on affected batches, export hash-chained Activity logs, and document the breach assessment before notifying the client.""",
    },
]


class Command(BaseCommand):
    help = "Seed synthetic ISO/IEC 17025 SOP documents and index effective versions for SOP AI Assistant."

    def handle(self, *args, **options):
        created_count = 0
        updated_count = 0
        total_chunks = 0

        for item in SYNTHETIC_SOPS:
            defaults = {
                "title": item["title"],
                "status": item["status"],
                "access_level": item.get("access_level", "standard"),
                "allowed_role_names": item.get("allowed_role_names", []),
                "iso17025_clause": item["iso17025_clause"],
                "category": item["category"],
                "owner_role": item["owner_role"],
                "effective_date": item["effective_date"],
                "review_due_date": item["review_due_date"],
                "raw_content": item["raw_content"],
                "is_synthetic": True,
                "is_deleted": False,
            }
            doc, created = SOPDocument.objects.update_or_create(
                document_code=item["document_code"],
                version=item["version"],
                defaults=defaults,
            )
            chunk_count = index_sop_document(doc)
            total_chunks += chunk_count
            if created:
                created_count += 1
            else:
                updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"SOP seed complete: {created_count} created, {updated_count} updated, "
                f"{total_chunks} effective chunks indexed."
            )
        )
