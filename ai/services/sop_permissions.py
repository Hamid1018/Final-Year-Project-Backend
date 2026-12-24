"""S2-16..S2-20: Role-based document access control & pre-search filtering for SOPs."""

from app.models import Permission, Role
from ai.models import SOPDocument

PRIVILEGED_ADMIN_KEYWORDS = ("admin", "superuser")
CONFIDENTIAL_ROLE_KEYWORDS = (
    "quality manager",
    "quality",
    "document controller",
    "document",
    "lab manager",
    "lab admin",
    "auditor",
    "admin",
)
RESTRICTED_ROLE_KEYWORDS = CONFIDENTIAL_ROLE_KEYWORDS + (
    "technical reviewer",
    "technical manager",
    "reviewer",
    "supervisor",
    "engineer",
)
OBSOLETE_ROLE_KEYWORDS = (
    "quality manager",
    "document controller",
    "auditor",
    "lab manager",
    "lab admin",
    "admin",
)


def _resolve_user_roles(user, active_role_id=None) -> tuple[list[Role], list[str]]:
    """
    Resolves the user's effective Role objects and normalized role-name strings.
    Respects `X-ROLE-ID` when provided and assigned to the user; otherwise uses
    all assigned `user.roles` plus `user.role`.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return [], []

    assigned_qs = user.roles.all()
    roles: list[Role] = []

    if active_role_id is not None and str(active_role_id).strip():
        try:
            role_obj = assigned_qs.filter(id=int(active_role_id)).first()
            if role_obj:
                roles = [role_obj]
        except (TypeError, ValueError):
            roles = []

    if not roles:
        roles = list(assigned_qs)

    role_names = [r.name.strip().lower() for r in roles if r.name]
    legacy_role = str(getattr(user, "role", "") or "").strip().lower()
    if legacy_role and legacy_role not in role_names:
        role_names.append(legacy_role)

    return roles, role_names


def _is_privileged_user(user, role_names: list[str]) -> bool:
    if getattr(user, "is_superuser", False) or getattr(user, "is_staff", False):
        return True
    legacy_role = str(getattr(user, "role", "") or "").strip().lower()
    if legacy_role == "admin":
        return True
    return any(kw in name for name in role_names for kw in PRIVILEGED_ADMIN_KEYWORDS)


def _has_sop_permission(roles: list[Role], action: str) -> bool:
    if not roles:
        return False
    return Permission.objects.filter(
        role__in=roles,
        module="ai_sopdocument",
        action=action,
    ).exists()


def can_user_access_obsolete_sops(user, active_role_id=None) -> bool:
    """S2-19: Only explicitly authorized roles (QA, Document Controller, Auditor, Admin) may view obsolete SOPs."""
    if not user or not getattr(user, "is_authenticated", False):
        return False

    roles, role_names = _resolve_user_roles(user, active_role_id=active_role_id)
    if _is_privileged_user(user, role_names):
        return True
    if _has_sop_permission(roles, "view_obsolete"):
        return True
    return any(kw in name for name in role_names for kw in OBSOLETE_ROLE_KEYWORDS)


def can_user_access_sop(
    user,
    doc: SOPDocument,
    active_role_id=None,
    allow_obsolete: bool = False,
) -> bool:
    """
    S2-17 & S2-19: Checks whether `user` (under optional `active_role_id`) is permitted
    to retrieve or view `doc`.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if doc.is_deleted:
        return False

    # Obsolete/unapproved lifecycle check
    if doc.status != "effective":
        if not allow_obsolete:
            return False
        if doc.status == "draft":
            # Drafts are never retrievable in SOP Q&A
            return False
        if not can_user_access_obsolete_sops(user, active_role_id=active_role_id):
            return False

    if doc.access_level == "standard":
        return True

    roles, role_names = _resolve_user_roles(user, active_role_id=active_role_id)
    if _is_privileged_user(user, role_names):
        return True

    # Explicit Role M2M whitelist on document
    explicit_role_ids = set(doc.allowed_roles.values_list("id", flat=True))
    explicit_role_names = {
        str(name).strip().lower()
        for name in (doc.allowed_role_names or [])
        if str(name).strip()
    }

    if explicit_role_ids or explicit_role_names:
        user_role_ids = {r.id for r in roles}
        if explicit_role_ids & user_role_ids:
            return True
        if any(
            user_rname == allowed or allowed in user_rname
            for user_rname in role_names
            for allowed in explicit_role_names
        ):
            return True
        return False

    # Default role-based policy when no explicit whitelist is set on the document
    if doc.access_level == "restricted":
        if _has_sop_permission(roles, "view_restricted"):
            return True
        return any(kw in name for name in role_names for kw in RESTRICTED_ROLE_KEYWORDS)

    if doc.access_level == "confidential":
        if _has_sop_permission(roles, "view_confidential"):
            return True
        return any(kw in name for name in role_names for kw in CONFIDENTIAL_ROLE_KEYWORDS)

    return False


def get_permitted_sop_document_ids(
    user,
    active_role_id=None,
    include_obsolete: bool = False,
) -> set:
    """
    S2-18: Computes the set of permitted SOPDocument IDs BEFORE vector database search.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return set()

    allow_obsolete = bool(
        include_obsolete and can_user_access_obsolete_sops(user, active_role_id=active_role_id)
    )
    allowed_statuses = ["effective", "superseded", "withdrawn"] if allow_obsolete else ["effective"]

    candidates = (
        SOPDocument.objects.filter(is_deleted=False, status__in=allowed_statuses)
        .prefetch_related("allowed_roles")
    )
    return {
        doc.id
        for doc in candidates
        if can_user_access_sop(
            user,
            doc,
            active_role_id=active_role_id,
            allow_obsolete=allow_obsolete,
        )
    }


def get_user_sop_access_summary(user, active_role_id=None) -> dict:
    """Returns non-sensitive permission flags for UI display and diagnostics."""
    if not user or not getattr(user, "is_authenticated", False):
        return {
            "can_view_restricted": False,
            "can_view_confidential": False,
            "can_view_obsolete": False,
            "role_names": [],
        }

    roles, role_names = _resolve_user_roles(user, active_role_id=active_role_id)
    is_priv = _is_privileged_user(user, role_names)
    return {
        "can_view_restricted": is_priv
        or _has_sop_permission(roles, "view_restricted")
        or any(kw in name for name in role_names for kw in RESTRICTED_ROLE_KEYWORDS),
        "can_view_confidential": is_priv
        or _has_sop_permission(roles, "view_confidential")
        or any(kw in name for name in role_names for kw in CONFIDENTIAL_ROLE_KEYWORDS),
        "can_view_obsolete": can_user_access_obsolete_sops(user, active_role_id=active_role_id),
        "role_names": role_names,
    }
