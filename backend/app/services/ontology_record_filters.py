"""Conditions evaluated on permission-filtered object record values."""

from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field


class OntologyRecordFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(max_length=120)
    operator: Literal["eq", "contains", "gte", "lte"]
    value: str = Field(min_length=1, max_length=500)


def _number(value):
    if isinstance(value, bool):
        raise ValueError
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError from error
    if not result.is_finite():
        raise ValueError
    return result


def _date(value):
    parsed = datetime.fromisoformat(str(value))
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _boolean(value):
    if isinstance(value, bool):
        return value
    if value in ("true", "false"):
        return value == "true"
    raise ValueError


def _scalar(value):
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        raise ValueError
    return str(value)


def _compile_filter(condition, kind):
    operator = condition.operator
    raw = condition.value.strip()
    if not raw:
        raise HTTPException(422, "请输入查询条件的值")
    convert = _scalar
    allowed = {"eq", "contains"}
    if kind in {"integer", "int", "number", "decimal", "float"}:
        convert, allowed = _number, {"eq", "gte", "lte"}
    elif kind in {"date", "datetime"}:
        convert, allowed = _date, {"eq", "gte", "lte"}
    elif kind == "boolean":
        convert, allowed = _boolean, {"eq"}
    if operator not in allowed:
        raise HTTPException(422, "该对象属性不支持此查询条件")
    try:
        expected = convert(raw)
    except (ValueError, OverflowError) as error:
        raise HTTPException(422, "查询条件的值与对象属性类型不匹配") from error

    day_only = kind in {"date", "datetime"} and len(raw) == 10
    if day_only and operator == "lte":
        expected = datetime.combine(expected.date(), time.max)

    def matches(item, masked):
        if condition.field in masked:
            return False
        value = item["values"].get(condition.field) if condition.field else item["key"]
        try:
            actual = convert(value)
        except (ValueError, OverflowError):
            return False
        if operator == "contains":
            return expected.casefold() in actual.casefold()
        if operator == "gte":
            return actual >= expected
        if operator == "lte":
            return actual <= expected
        if day_only:
            return actual.date() == expected.date()
        return actual == expected

    return matches


def compile_record_filters(fields, filters: list[OntologyRecordFilter]):
    kinds = {field.code: field.field_type.lower() for field in fields if field.status == "published"}
    kinds[""] = "string"
    predicates = []
    for condition in filters:
        if condition.field not in kinds:
            raise HTTPException(422, "查询条件包含不存在或未发布的对象属性")
        predicates.append(_compile_filter(condition, kinds[condition.field]))
    return predicates
