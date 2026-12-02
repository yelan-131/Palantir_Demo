from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import aliased

from app.models.relational import AuditLog
from app.services.audit_classification import category_expression, risk_expression


def test_audit_categories_and_risk_use_the_action_and_resource_together():
    events = [
        ("login_failed", "auth", "auth", "normal"),
        ("create", "form", "configuration", "normal"),
        ("approval_settings", "form", "configuration", "normal"),
        ("create", "physical_record", "business", "normal"),
        ("delete", "dynamic_record", "business", "high"),
        ("approve", "form_application:5", "business", "high"),
        ("approve", "formXapplication:5", "other", "normal"),
        ("set_role_permissions", "role", "access", "high"),
        ("update_user_access", "user", "access", "high"),
        ("create_form_permission", "form", "access", "high"),
        ("export", "form", "data", "high"),
        ("import", "form", "data", "high"),
        ("ai_query_denied", "ai_assistant", "ai", "normal"),
        ("confirm_reminder", "workflow_instance", "other", "normal"),
        ("delete", "unknown_resource", "other", "normal"),
    ]
    with create_engine("sqlite://").begin() as db:
        AuditLog.__table__.create(db)
        db.execute(AuditLog.__table__.insert(), [
            {"action": action, "resource_type": resource_type}
            for action, resource_type, _, _ in events
        ])
        log = aliased(AuditLog)
        category = category_expression(log).label("category")
        risk = risk_expression(log).label("risk")

        assert db.execute(select(log.action, log.resource_type, category, risk).order_by(log.id)).all() == events
        high_counts = db.execute(select(category, func.count()).where(risk == "high").group_by(category))
        assert dict(high_counts.all()) == {"access": 3, "business": 2, "data": 2}
