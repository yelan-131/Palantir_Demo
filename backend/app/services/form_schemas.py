"""Shared form schemas contracts for HTTP and tool callers."""
from __future__ import annotations
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, Field, ValidationInfo, field_validator
from app.services.workflow_definitions import WorkflowDefCreate


class FormRulePreviewRequest(BaseModel):
    query: str = Field(default='', max_length=256)
    page: int | None = Field(default=None, ge=1, le=100000)
    page_size: int = Field(default=20, ge=1, le=100)
    selected: str | int | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    record_id: int | None = None


class DesignerRulePreviewRequest(BaseModel):
    validate_only: bool = False
    query: str = Field(default='', max_length=256)
    page: int | None = Field(default=None, ge=1, le=100000)
    page_size: int = Field(default=20, ge=1, le=100)
    selected: str | int | None = None
    mask_record: bool = False
    controls: list[dict] = Field(default_factory=list, max_length=1000)
    data: dict[str, Any] = Field(default_factory=dict)


class _FormAppearance(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=600)
    titleAlign: Literal['left', 'center'] | None = None
    titleColor: str | None = Field(default=None, pattern=r'^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
    backgroundColor: str | None = Field(default=None, pattern=r'^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')


def _validate_form_config(config: dict | None) -> dict | None:
    if config is None or 'formAppearance' not in config:
        return config
    validated = dict(config)
    appearance = validated.pop('formAppearance')
    if appearance is not None:
        appearance = _FormAppearance.model_validate(appearance).model_dump(exclude_none=True)
        if appearance:
            validated['formAppearance'] = appearance
    return validated


class FormCreate(BaseModel):
    name: str
    code: str
    description: Optional[str] = None
    application_id: Optional[int] = None
    model_id: Optional[int] = None
    table_name: Optional[str] = None
    storage_mode: str = "dynamic"
    status: str = "draft"
    config: dict = Field(default_factory=dict)
    designer_draft: FormDesignerDraftCreate | None = None

    validate_config = field_validator('config')(_validate_form_config)


class FormUpdate(BaseModel):
    expected_token: Optional[str] = Field(default=None, max_length=64)
    name: Optional[str] = None
    description: Optional[str] = None
    model_id: Optional[int] = None
    table_name: Optional[str] = None
    storage_mode: Optional[str] = None
    status: Optional[str] = None
    config: Optional[dict] = None

    validate_config = field_validator('config')(_validate_form_config)


class FormCopy(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


class ApplicationFormUpsert(BaseModel):
    form_id: int
    alias: Optional[str] = None
    enabled: bool = True
    default_view: str = "list"
    data_scope: Optional[str] = None
    allow_create: bool = True
    allow_edit: bool = True
    allow_delete: bool = True
    allow_export: bool = False
    sort_order: int = 0


class FormFieldCreate(BaseModel):
    field_name: str
    label: str
    field_type: str = "string"
    business_type: Optional[str] = None
    control_type: Optional[str] = None
    data_source: Optional[str] = None
    encoding_rule: Optional[dict] = None
    required: bool = False
    visible_in_list: bool = True
    visible_in_form: bool = True
    searchable: bool = False
    sortable: bool = False
    default_value: Optional[str] = None
    enum_values: Optional[dict] = None
    validation: Optional[dict] = None
    ui_config: Optional[dict] = None
    sort_order: int = 0

    @field_validator('default_value', mode='before', json_schema_input_type=str | bool | None)
    @classmethod
    def serialize_boolean_default(cls, value: Any, info: ValidationInfo) -> Any:
        # Field defaults are stored as text and parsed by the record engine.
        if isinstance(value, bool) and info.data.get('field_type') in {'boolean', 'bool'}:
            return 'true' if value else 'false'
        return value


class FormDesignerDraftCreate(BaseModel):
    draft_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    fields: list[FormFieldCreate] = Field(min_length=1, max_length=60)
    layout: dict
    view: dict
    workflow: WorkflowDefCreate


class FormFieldUpdate(BaseModel):
    label: Optional[str] = None
    field_type: Optional[str] = None
    business_type: Optional[str] = None
    control_type: Optional[str] = None
    data_source: Optional[str] = None
    encoding_rule: Optional[dict] = None
    required: Optional[bool] = None
    visible_in_list: Optional[bool] = None
    visible_in_form: Optional[bool] = None
    searchable: Optional[bool] = None
    sortable: Optional[bool] = None
    archived: Optional[bool] = None
    default_value: Optional[str] = None
    enum_values: Optional[dict] = None
    validation: Optional[dict] = None
    ui_config: Optional[dict] = None
    sort_order: Optional[int] = None


class DynamicRecordCreate(BaseModel):
    data: dict
    status: str = "active"


_StrictPositiveInt = Annotated[int, Field(strict=True, gt=0)]


class DynamicRecordUpdate(BaseModel):
    data: Optional[dict] = None
    status: Optional[str] = None
    expected_values: Optional[dict] = None
    expected_row_version: _StrictPositiveInt | None = None
    detail_row_ids: dict[str, list[_StrictPositiveInt | None]] | None = None
    deleted_detail_row_ids: dict[str, list[_StrictPositiveInt]] | None = None


class MenuNodeCreate(BaseModel):
    create_page: bool = False
    parent_id: Optional[int] = None
    node_type: str = "form"
    title: str
    icon: Optional[str] = None
    form_id: Optional[int] = None
    page_code: Optional[str] = Field(default=None, max_length=100)
    route_path: Optional[str] = None
    visible: bool = True
    default_entry: bool = False
    sort_order: int = 0
    config: dict = Field(default_factory=dict)


class MenuNodeUpdate(BaseModel):
    expected_token: Optional[str] = Field(default=None, max_length=64)
    parent_id: Optional[int] = None
    node_type: Optional[str] = None
    title: Optional[str] = None
    icon: Optional[str] = None
    form_id: Optional[int] = None
    page_code: Optional[str] = Field(default=None, max_length=100)
    route_path: Optional[str] = None
    visible: Optional[bool] = None
    default_entry: Optional[bool] = None
    sort_order: Optional[int] = None
    config: Optional[dict] = None


class FormLayoutUpsert(BaseModel):
    layout_type: str = "list"
    config: dict = Field(default_factory=dict)


class FormActionCreate(BaseModel):
    action_key: str
    label: str
    action_type: str = "builtin"
    config: dict = Field(default_factory=dict)
    enabled: bool = True
    sort_order: int = 0


class FormActionUpdate(BaseModel):
    label: Optional[str] = None
    action_type: Optional[str] = None
    config: Optional[dict] = None
    enabled: Optional[bool] = None
    sort_order: Optional[int] = None


class FormPermissionCreate(BaseModel):
    role_id: int
    action: str
    effect: str = "allow"
    field_name: Optional[str] = None


class FormPermissionUpdate(BaseModel):
    action: Optional[str] = None
    effect: Optional[str] = None
    field_name: Optional[str] = None


class WorkflowBindingCreate(BaseModel):
    workflow_id: int
    trigger_action: str = "submit"
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class WorkflowBindingUpdate(BaseModel):
    workflow_id: Optional[int] = None
    trigger_action: Optional[str] = None
    enabled: Optional[bool] = None
    config: Optional[dict] = None


class FormApplicationSubmit(BaseModel):
    expected_status: str
    expected_row_version: _StrictPositiveInt | None = None

