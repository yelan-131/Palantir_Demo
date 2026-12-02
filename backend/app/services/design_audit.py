"""Summarize persisted design differences without logging configuration values."""

from __future__ import annotations


DESIGN_SETTINGS = (
    "formDesignerControls", "formLayout", "viewConfigDraft", "permissionDesignDraft",
    "canvasSettings", "formAppearance", "analyticsDesignDraft",
)

_FIELD_PROPERTIES = (
    "label", "field_type", "business_type", "control_type", "required", "visible_in_list",
    "visible_in_form", "searchable", "sortable", "default_value", "enum_values", "validation",
    "ui_config", "sort_order", "data_source", "encoding_rule",
)
_CONTROL_PROPERTIES = (
    "source", "controlType", "name", "fieldKey", "parentId", "slotId", "width", "desc",
    "placeholder", "helpText", "optionSource", "dataSourceKind", "referenceLabelField",
    "referenceValueField", "referenceItemsPath", "encodingRule", "assignmentRules",
    "assignmentRulesEnabled", "defaultRule", "computed", "calculationRulesEnabled",
    "typeSettings", "storageMaxBytes", "rules", "style", "layout", "presentation",
)


def object_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def property_changes(before: dict, after: dict, properties=None) -> list[str]:
    keys = properties if properties is not None else before.keys() | after.keys()
    return sorted(key for key in keys if before.get(key) != after.get(key))


def item_changes(before, after, *, kind: str, key: str, label: str, properties=None, ordered=False) -> list[dict]:
    def by_key(items):
        if not isinstance(items, list):
            return {}
        return {
            item[key]: item for item in items
            if isinstance(item, dict) and isinstance(item.get(key), str) and item[key]
        }

    previous, current = by_key(before), by_key(after)
    shared = previous.keys() & current.keys()
    old_position = {item_key: index for index, item_key in enumerate(k for k in previous if k in shared)}
    new_position = {item_key: index for index, item_key in enumerate(k for k in current if k in shared)}
    changes = []
    for item_key in dict.fromkeys([*previous, *current]):
        old, new = previous.get(item_key), current.get(item_key)
        item = new if new is not None else old
        name = item.get(label)
        change = {"kind": kind, "key": item_key, "label": name.strip() if isinstance(name, str) and name.strip() else item_key}
        if old is None:
            changes.append({**change, "action": "add"})
        elif new is None:
            changes.append({**change, "action": "remove"})
        else:
            changed = property_changes(old, new, properties)
            if ordered and old_position[item_key] != new_position[item_key]:
                changed.append("order")
            if changed:
                changes.append({**change, "action": "update", "properties": changed})
    return changes


def field_changes(before, after) -> list[dict]:
    def active(fields):
        return [field for field in fields if isinstance(field, dict) and not field.get("archived")] if isinstance(fields, list) else []

    return item_changes(
        active(before), active(after), kind="field", key="field_name", label="label",
        properties=_FIELD_PROPERTIES,
    )


def _layout_fields(layout: dict) -> list[dict]:
    """Flatten older form/list layouts by the field key they store."""
    fields = []

    def collect(entries, section=None):
        if not isinstance(entries, list):
            return
        for value in entries:
            item = {"field_name": value} if isinstance(value, str) else object_dict(value)
            key = item.get("field_name") or item.get("fieldName")
            if isinstance(key, str) and key:
                fields.append({**item, "field_name": key, "section": section})

    collect(layout.get("columns"))
    sections = layout.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict):
                collect(section.get("fields"), section.get("title"))
    return fields


def _layout_nodes(layout: dict) -> list[dict]:
    nodes = layout.get("nodes")
    pending = [(node, None) for node in reversed(nodes)] if isinstance(nodes, list) else []
    items = []
    while pending:
        node, parent = pending.pop()
        if not isinstance(node, dict):
            continue
        items.append({**node, "parent": parent})
        children = node.get("children")
        if isinstance(children, list):
            pending.extend((child, node.get("id")) for child in reversed(children))
    return items


def layout_changes(before: dict, after: dict) -> list[dict]:
    old_nodes, new_nodes = _layout_nodes(before), _layout_nodes(after)
    if old_nodes or new_nodes:
        changes = item_changes(
            old_nodes, new_nodes, kind="component", key="id", label="label",
            properties=("kind", "label", "fieldName", "parent", "slotId", "width", "layout", "presentation", "readonly"),
            ordered=True,
        )
        field_ids = {
            node["id"] for node in [*old_nodes, *new_nodes]
            if node.get("kind") == "field" and isinstance(node.get("id"), str)
        }
        for change in changes:
            if change["key"] in field_ids:
                change["kind"] = "field"
        return changes
    return item_changes(
        _layout_fields(before), _layout_fields(after), kind="field", key="field_name", label="label",
        properties=("label", "section", "width", "col_span", "colSpan", "required", "readonly", "controlType"),
        ordered=True,
    )


def form_draft_changes(before: dict, after: dict) -> list[dict]:
    old_controls, new_controls = before.get("formDesignerControls"), after.get("formDesignerControls")
    if not isinstance(old_controls, list) and not isinstance(new_controls, list):
        return layout_changes(object_dict(before.get("formLayout")), object_dict(after.get("formLayout")))
    changes = item_changes(
        old_controls, new_controls, kind="component", key="id", label="name",
        properties=_CONTROL_PROPERTIES, ordered=True,
    )
    field_ids = {
        control["id"] for controls in (old_controls, new_controls) if isinstance(controls, list)
        for control in controls if isinstance(control, dict) and isinstance(control.get("id"), str) and control.get("fieldKey")
    }
    for change in changes:
        if change["key"] in field_ids:
            change["kind"] = "field"
    return changes


def snapshot_changes(before: dict, after: dict) -> list[dict]:
    def config(snapshot):
        settings = dict(object_dict(object_dict(snapshot.get("form")).get("config")))
        if not settings.get("formLayout") and isinstance(snapshot.get("layouts"), list):
            settings["formLayout"] = next(
                (layout.get("config") for layout in snapshot["layouts"]
                 if isinstance(layout, dict) and layout.get("layout_type") == "form"),
                None,
            )
        return settings

    old_config, new_config = config(before), config(after)
    design_changes = form_draft_changes(old_config, new_config)
    definition_changes = field_changes(before.get("fields"), after.get("fields"))
    # A field definition and its canvas placement may both change in one version.
    field_by_key = {change["key"]: change for change in definition_changes}
    control_to_field = {
        control["id"]: control["fieldKey"]
        for control_set in (old_config.get("formDesignerControls"), new_config.get("formDesignerControls"))
        if isinstance(control_set, list)
        for control in control_set if isinstance(control, dict)
        and isinstance(control.get("id"), str) and isinstance(control.get("fieldKey"), str)
    }
    result = []
    for change in design_changes:
        field = field_by_key.get(control_to_field.get(change["key"], change["key"])) if change["kind"] == "field" else None
        if field is None or field["action"] != change["action"]:
            result.append(change)
        elif field["action"] == "update":
            field["properties"] = sorted(set(field["properties"] + change["properties"]))
    return [*result, *definition_changes]
