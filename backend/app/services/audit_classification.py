"""Classify new and historical audit events by their action and resource."""

from sqlalchemy import and_, case, or_

from app.models.relational import AuditLog


AUDIT_CATEGORIES = ("auth", "access", "configuration", "business", "data", "ai", "other")
AUDIT_RISK_LEVELS = ("normal", "high")

_RECORD_RESOURCES = ("physical_record", "dynamic_record", "ontology_record_metadata")
_CONFIGURATION_RESOURCES = (
    "application", "application_binding", "application_template", "platform_menu_node",
    "form", "platform_form", "workflow", "workflow_def", "workflow_binding", "component_page", "form_analytics",
    "analytics_shared_metric", "ontology_object", "ontology_relation", "ontology_version",
    "report", "ai_settings",
)
_BUSINESS_RESOURCES = (
    *_RECORD_RESOURCES, "maintenance_order", "material_batch", "supplier", "data_asset",
    "knowledge_asset", "notification", "factories", "workshops", "production_lines",
    "equipment", "sensors", "products", "materials", "suppliers", "customers", "workers",
    "sales_orders", "work_orders", "inspections", "defects",
)
_FORM_ACCESS_ACTIONS = ("create_form_permission", "update_form_permission", "delete_form_permission")
_ACCOUNT_ACCESS_ACTIONS = ("update_user_access", "delete_user", "disable", "enable")
_DATA_TRANSFER_ACTIONS = ("import", "export", "export_denied")
_APPROVAL_ACTIONS = ("approve", "reject")


def _events(model, resources, actions):
    return and_(model.resource_type.in_(resources), model.action.in_(actions))


def _record_events(model, resource_prefixes, actions):
    # These resource families carry a form ID after the colon.
    return and_(
        or_(*(model.resource_type.startswith(prefix, autoescape=True) for prefix in resource_prefixes)),
        model.action.in_(actions),
    )


def category_expression(model=AuditLog):
    """Build a SQL expression for rendering, filtering and counting the same categories."""
    return case(
        (or_(
            _events(model, ("auth",), (
                "login_success", "login_failed", "logout", "change_password",
                "password_reset_requested", "password_reset_confirmed", "mfa_enabled", "mfa_disabled",
            )),
            _events(model, ("password_reset_token",), ("platform_password_reset",)),
            _events(model, ("user_session",), ("revoke_session",)),
            _events(model, ("user",), ("update_user_security",)),
        ), "auth"),
        (or_(
            _events(model, ("user",), ("create", "update", "delete", *_ACCOUNT_ACCESS_ACTIONS)),
            _events(model, ("role", "role_permission"), (
                "create", "update", "delete", "update_role", "set_role_permissions", "delete_role",
            )),
            _events(model, ("form", "platform_form"), _FORM_ACCESS_ACTIONS),
            _events(model, ("tenant_invite",), ("create_invite", "resend_invite", "revoke_invite", "accept_invite")),
            _events(model, ("identity_access",), ("update_iam_settings",)),
            _events(model, ("permission",), ("simulate_permission",)),
        ), "access"),
        (or_(
            _events(model, ("form", "platform_form", "report"), _DATA_TRANSFER_ACTIONS),
            _events(model, ("tenant_export",), ("tenant_export",)),
            _events(model, ("graph",), ("sync",)),
            _events(model, ("knowledge_asset",), ("upload",)),
        ), "data"),
        (or_(
            _events(model, ("ai_assistant",), (
                "query", "ai_query_succeeded", "ai_query_denied", "draft_saved", "confirm",
            )),
            _events(model, ("ai_agent_run",), ("ai_agent_message",)),
        ), "ai"),
        (or_(
            _events(model, ("database_backup",), ("backup_create", "backup_verify", "backup_drill", "backup_restore",
                                                  "backup_plan", "backup_replicate", "backup_catalog", "backup_fetch")),
            _events(model, ("audit_retention",), ("request_policy_change", "request_archive", "cancel_archive")),
            _events(model, _CONFIGURATION_RESOURCES, ("create", "update", "delete", "publish", "save_draft")),
            _events(model, ("application",), ("update_bindings", "reorder")),
            _events(model, ("form",), (
                "create_field", "update_field", "archive_field", "bind_page", "approval_settings",
                "ai_create_form_definition", "ai_add_form_field",
            )),
            _events(model, ("component_page", "form_analytics"), ("publish_section", "shared_metric_update")),
            _events(model, ("ontology_object",), ("set_similarity_features", "set_record_binding")),
            _events(model, ("ontology_relation",), ("set_record_link",)),
            _events(model, ("ontology_candidate",), _APPROVAL_ACTIONS),
            _events(model, ("reference_data",), ("save_reference_data",)),
            _events(model, ("org_unit",), ("create", "update", "delete", "create_org_unit", "update_org_unit", "delete_org_unit")),
            _events(model, ("tenant",), (
                "create_tenant", "update_tenant", "tenant_status_change", "tenant_limits_change", "tenant_domains_change",
            )),
        ), "configuration"),
        (or_(
            _events(model, _BUSINESS_RESOURCES, ("create", "update", "delete")),
            _events(model, _RECORD_RESOURCES, ("status_transition",)),
            _events(model, ("maintenance_order", "material_batch"), (*_APPROVAL_ACTIONS, "freeze")),
            _events(model, ("workflow_instance",), (
                "start", "cancel", *_APPROVAL_ACTIONS, "workflow_dispatch", "retry_workflow_dispatch",
            )),
            _record_events(model, ("form_application:", "material:"), (
                "draft", "edit", "submit", "resubmit", *_APPROVAL_ACTIONS,
            )),
            _record_events(model, ("alert:",), ("create", "acknowledge", "assign", "start", "resolve", "close")),
        ), "business"),
        else_="other",
    )


def risk_expression(model=AuditLog):
    """Flag specific security-sensitive or consequential operations."""
    high_risk = or_(
        _events(model, ("database_backup",), ("backup_create", "backup_restore", "backup_drill", "backup_plan", "backup_replicate", "backup_fetch")),
        _events(model, ("audit_retention",), ("request_policy_change",)),
        _events(model, ("auth",), ("change_password", "password_reset_confirmed", "mfa_disabled")),
        _events(model, ("password_reset_token",), ("platform_password_reset",)),
        _events(model, ("user",), ("delete", "update_user_security", *_ACCOUNT_ACCESS_ACTIONS)),
        _events(model, ("role",), ("delete", "set_role_permissions", "delete_role")),
        _events(model, ("role_permission",), ("create", "update", "delete")),
        _events(model, ("form", "platform_form"), _FORM_ACCESS_ACTIONS),
        _events(model, ("identity_access",), ("update_iam_settings",)),
        _events(model, ("form", "platform_form", "report"), _DATA_TRANSFER_ACTIONS),
        _events(model, ("tenant_export",), ("tenant_export",)),
        _events(model, ("tenant",), ("tenant_status_change", "tenant_domains_change")),
        _events(model, (*_CONFIGURATION_RESOURCES, *_BUSINESS_RESOURCES, "org_unit"), ("delete",)),
        _events(model, ("org_unit",), ("delete_org_unit",)),
        _events(model, ("workflow_instance", "maintenance_order", "ontology_candidate"), _APPROVAL_ACTIONS),
        _events(model, ("material_batch",), ("freeze",)),
        _events(model, ("ai_assistant",), ("confirm",)),
        _record_events(model, ("form_application:", "material:"), _APPROVAL_ACTIONS),
    )
    return case((high_risk, "high"), else_="normal")
