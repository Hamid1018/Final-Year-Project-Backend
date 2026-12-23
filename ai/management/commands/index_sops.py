"""S2-08..S2-14: Management command to index, reindex, audit, or purge SOP vectors."""

import json

from django.core.management.base import BaseCommand

from ai.services.sop_retrieval import (
    get_vector_store_stats,
    identify_effective_sops,
    reindex_all_sops,
)


class Command(BaseCommand):
    help = "Index effective controlled SOPs into the vector store and exclude withdrawn/obsolete versions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Force re-embedding even if checksum and version are unchanged.",
        )
        parser.add_argument(
            "--code",
            type=str,
            default="",
            help="Restrict operation to a specific SOP document code (e.g., SOP-CAL-001).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report which SOPs would be indexed/excluded without modifying the vector store.",
        )
        parser.add_argument(
            "--stats",
            action="store_true",
            help="Print current vector store statistics as JSON and exit.",
        )

    def handle(self, *args, **options):
        if options["stats"]:
            self.stdout.write(json.dumps(get_vector_store_stats(), indent=2))
            return

        if options["dry_run"]:
            inventory = identify_effective_sops()
            self.stdout.write(
                json.dumps(
                    {
                        "effective_count": len(inventory["effective_sops"]),
                        "needs_indexing_count": len(inventory["needs_indexing"]),
                        "excluded_count": len(inventory["excluded_sops"]),
                        "needs_indexing": inventory["needs_indexing"],
                        "excluded_sops": inventory["excluded_sops"],
                    },
                    indent=2,
                )
            )
            return

        result = reindex_all_sops(
            force=options["force"],
            document_code=options["code"],
        )
        backend = result["embedding_backend"]
        self.stdout.write(
            self.style.SUCCESS(
                f"SOP vector indexing complete: {result['indexed_documents']} effective doc(s) synced, "
                f"{result['excluded_documents']} non-effective doc(s) excluded, "
                f"{result['total_active_vectors']} active vector(s) "
                f"[{backend['model_name']} ({backend['embedding_dim']}d)]."
            )
        )
        if result["errors"]:
            for err in result["errors"]:
                self.stderr.write(
                    self.style.ERROR(f"Error on {err['document_code']} v{err['version']}: {err['error']}")
                )
