"""Component types stored in page definitions and available to the AI canvas."""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal


@dataclass(frozen=True)
class ComponentType:
    scope: Literal['page', 'workspace'] = 'page'
    ai_addable: bool = False


COMPONENT_TYPES = MappingProxyType({
    'record-list': ComponentType(ai_addable=True),
    'record-filter': ComponentType(),
    'metric': ComponentType(ai_addable=True),
    'chart': ComponentType(ai_addable=True),
    'workspace': ComponentType(scope='workspace'),
})

PAGE_COMPONENT_TYPES = tuple(COMPONENT_TYPES)
AI_ADDABLE_COMPONENT_TYPES = tuple(
    name for name, component in COMPONENT_TYPES.items() if component.ai_addable
)

# Literal keeps the existing JSON string enums in REST and MCP schemas.
PageComponentType = Literal[*PAGE_COMPONENT_TYPES]
AiAddableComponentType = Literal[*AI_ADDABLE_COMPONENT_TYPES]
