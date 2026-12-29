"""Import the client-provided EAL Synthetic SOP Corpus into SOPDocument & vector store."""

import os
import re
from datetime import date, datetime
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from ai.models import SOPDocument
from ai.services.sop_extraction import compute_file_sha256, extract_sop_content
from ai.services.sop_retrieval import index_sop_document, remove_document_from_index

DEFAULT_CORPUS_DIR = "ai/data/eal_sop_corpus"
MANIFEST_FILENAME = "EAL_SOP_Corpus_Manifest_and_Evaluation_Questions.xlsx"

STATUS_MAP = {
    "effective": "effective",
    "superseded": "superseded",
    "withdrawn": "withdrawn",
    "draft": "draft",
}

ACCESS_MAP = {
    "internal": "standard",
    "restricted": "restricted",
    "confidential": "confidential",
}


def _parse_date(val):
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text or text.lower() in {"n/a", "none", "tbd", "-"}:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


_ISO_DOC_CLAUSE_RE = re.compile(
    r"ISO(?:/IEC)?\s*17025(?::\d{4})?,?\s*clauses?\s+(\d+(?:\.\d+)*)",
    re.IGNORECASE,
)


def _extract_doc_iso_clause(text: str) -> str:
    match = _ISO_DOC_CLAUSE_RE.search(text or "")
    return match.group(1).strip() if match else ""


def _parse_roles(raw_access, access_level: str) -> list[str]:
    if access_level == "standard":
        return []
    text = str(raw_access or "").strip()
    if not text or "all laboratory staff" in text.lower():
        return []
    parts = [p.strip() for p in text.replace(",", ";").split(";") if p.strip()]
    # Always allow system/lab admins alongside explicitly listed roles
    return parts


class Command(BaseCommand):
    help = "Import EAL Synthetic SOP Corpus from ai/data/eal_sop_corpus/ into MySQL and vector store (preserves earlier demo SOPs)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--corpus-dir",
            default=DEFAULT_CORPUS_DIR,
            help="Path to extracted EAL_Synthetic_SOP_Corpus directory relative to BASE_DIR.",
        )
        parser.add_argument(
            "--format",
            choices=("docx", "pdf"),
            default="docx",
            help="Source document format to attach and index (default: docx).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Force re-embedding even if checksum and version are unchanged.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print manifest rows and planned actions without modifying the database.",
        )

    def handle(self, *args, **options):
        base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
        corpus_dir = base_dir / options["corpus_dir"]
        manifest_path = corpus_dir / MANIFEST_FILENAME

        if not manifest_path.exists():
            raise CommandError(f"Manifest file not found: {manifest_path}")

        wb = openpyxl.load_workbook(manifest_path, data_only=True)
        if "Document_Manifest" not in wb.sheetnames:
            raise CommandError("Sheet 'Document_Manifest' not found in manifest workbook.")

        ws = wb["Document_Manifest"]
        headers = [str(ws.cell(1, c).value or "").strip() for c in range(1, ws.max_column + 1)]
        col_idx = {name: i + 1 for i, name in enumerate(headers)}

        required_cols = ("Document ID", "Title", "Version", "Status")
        for col in required_cols:
            if col not in col_idx:
                raise CommandError(f"Missing required column in Document_Manifest: {col}")

        fmt = options["format"]
        file_col = "DOCX file" if fmt == "docx" else "PDF file"
        created_count = 0
        updated_count = 0
        indexed_docs = 0
        excluded_docs = 0
        total_vectors = 0

        for r in range(2, ws.max_row + 1):
            doc_code = str(ws.cell(r, col_idx["Document ID"]).value or "").strip()
            if not doc_code:
                continue

            title = str(ws.cell(r, col_idx["Title"]).value or "").strip()
            version = str(ws.cell(r, col_idx["Version"]).value or "").strip()
            raw_status = str(ws.cell(r, col_idx["Status"]).value or "").strip().lower()
            status = STATUS_MAP.get(raw_status, "draft")

            raw_class = str(ws.cell(r, col_idx.get("Classification", 0)).value or "").strip().lower() if "Classification" in col_idx else "internal"
            access_level = ACCESS_MAP.get(raw_class, "standard")

            raw_access = ws.cell(r, col_idx["Access (roles)"]).value if "Access (roles)" in col_idx else ""
            allowed_role_names = _parse_roles(raw_access, access_level)

            category = str(ws.cell(r, col_idx["Department"]).value or "").strip() if "Department" in col_idx else ""
            owner_role = str(ws.cell(r, col_idx["Owner"]).value or "").strip() if "Owner" in col_idx else ""
            effective_date = _parse_date(ws.cell(r, col_idx["Effective Date"]).value) if "Effective Date" in col_idx else None
            review_due_date = _parse_date(ws.cell(r, col_idx["Next Review"]).value) if "Next Review" in col_idx else None

            rel_file = str(ws.cell(r, col_idx[file_col]).value or "").strip() if file_col in col_idx else ""
            source_path = (corpus_dir / rel_file) if rel_file else None
            if source_path and not source_path.exists():
                raise CommandError(f"Referenced file does not exist: {source_path}")

            if options["dry_run"]:
                action = "INDEX" if status == "effective" else "EXCLUDE"
                self.stdout.write(
                    f"[{action}] {doc_code} v{version} | {status} | {access_level} "
                    f"| roles={allowed_role_names or 'ALL'} | {rel_file}"
                )
                continue

            extracted = extract_sop_content(file_path=str(source_path)) if source_path else {"full_text": "", "sha256_checksum": ""}

            defaults = {
                "title": title,
                "status": status,
                "access_level": access_level,
                "allowed_role_names": allowed_role_names,
                "iso17025_clause": _extract_doc_iso_clause(extracted["full_text"]),
                "category": category,
                "owner_role": owner_role,
                "effective_date": effective_date,
                "review_due_date": review_due_date,
                "raw_content": extracted["full_text"],
                "sha256_checksum": extracted["sha256_checksum"],
                "is_synthetic": True,
                "is_deleted": False,
            }

            doc, created = SOPDocument.objects.update_or_create(
                document_code=doc_code,
                version=version,
                defaults=defaults,
            )

            # Attach/refresh source DOCX/PDF inside media/ai_sops/
            if source_path and source_path.exists() and (not doc.file or options["force"]):
                if doc.file:
                    doc.file.delete(save=False)
                with open(source_path, "rb") as fh:
                    django_file = File(fh, name=os.path.basename(source_path))
                    doc.file.save(os.path.basename(source_path), django_file, save=False)
                    fh.seek(0)
                    doc.sha256_checksum = compute_file_sha256(django_file)
                    doc.save(update_fields=["file", "sha256_checksum", "updated_at"])

            if doc.is_effective_for_indexing():
                vec_count = index_sop_document(
                    doc,
                    force=options["force"],
                    reason=f"Imported from EAL Synthetic SOP Corpus ({fmt})",
                )
                indexed_docs += 1
                total_vectors += vec_count
            else:
                remove_document_from_index(
                    doc,
                    reason=f"EAL corpus non-effective document excluded (status={doc.status})",
                )
                excluded_docs += 1

            if created:
                created_count += 1
            else:
                updated_count += 1

        if options["dry_run"]:
            self.stdout.write(self.style.SUCCESS("Dry run complete — no database changes made."))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"EAL SOP corpus import complete ({fmt}): "
                f"{created_count} created, {updated_count} updated, "
                f"{indexed_docs} effective doc(s) indexed ({total_vectors} vectors), "
                f"{excluded_docs} non-effective doc(s) excluded."
            )
        )
