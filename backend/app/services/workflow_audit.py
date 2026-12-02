"""Workflow audit summaries that exclude runtime data and connector configuration."""

from app.services.workflow_views import _definition_config


def _objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value) -> str | None:
    return value if isinstance(value, str) else None


def workflow_structure(config: dict) -> dict:
    nodes = _objects(config.get("nodes") or config.get("steps"))
    edges = _objects(config.get("edges"))
    triggers = _objects(config.get("triggerBindings"))
    return {
        "nodes": [
            {
                "id": _text(node.get("id") or node.get("node_id")),
                "name": _text(node.get("label") or node.get("name")),
                "type": _text(node.get("type")),
            }
            for node in nodes
        ],
        "connections": [
            {
                "from": _text(edge.get("source") or edge.get("fromId")),
                "to": _text(edge.get("target") or edge.get("toId")),
                "outcome": _text(edge.get("approvalOutcome")),
            }
            for edge in edges
        ],
        "triggers": [
            {"action": _text(trigger.get("action")), "enabled": bool(trigger.get("enabled"))}
            for trigger in triggers
        ],
    }


def changed_workflow_sections(previous: dict, current: dict) -> list[str]:
    return sorted(
        key for key in previous.keys() | current.keys()
        if key != "savedAt" and previous.get(key) != current.get(key)
    )


def definition_audit_values(definition) -> dict:
    config = _definition_config(definition)
    form_id = config.get("formId")
    return {
        "name": definition.name,
        "description": definition.description,
        "status": definition.status,
        "version": definition.version,
        "form_id": form_id if type(form_id) is int else None,
        **workflow_structure(config),
    }


def instance_audit_values(instance, state: dict) -> dict:
    variables = state.get("variables")
    variables = variables if isinstance(variables, dict) else {}
    form_id, record_id = variables.get("form_id"), variables.get("record_id")
    return {
        "workflow_id": instance.workflow_id,
        "workflow_version": instance.workflow_version,
        "title": instance.title,
        "status": instance.status,
        "node_id": state.get("current_node"),
        "step": state.get("current_step"),
        "form_id": form_id if type(form_id) is int else None,
        "record_id": record_id if type(record_id) is int else None,
        "resource_type": state.get("resource_type"),
        "resource_id": state.get("resource_id"),
    }


def binding_audit_values(binding) -> dict:
    return {
        "form_id": binding.form_id,
        "workflow_id": binding.workflow_id,
        "trigger_action": binding.trigger_action,
        "enabled": binding.enabled,
    }
