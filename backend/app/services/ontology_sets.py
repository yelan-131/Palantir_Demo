"""Permission-scoped traversals over published relationships, independent of graph previews."""

import json
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from functools import wraps
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import Integer, String, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import selectinload

from app.core.principal import current_tenant_id
from app.models.relational import OntologyObject, OntologyRecordLink, OntologyRelation
from app.services import ontology_record_service as records
from app.services.ontology_interfaces import (
    ORDER_CHAIN, TRACE_CHAIN, CatalogId, PathStep, StrictBody, business_date, follow_step, interface_for, valid_unit,
)
from app.services.ontology_link_policy import effective, link_proofs, public_proof, single_target
from app.services.ontology_record_filters import OntologyRecordFilter, compile_record_filters
from app.services.ontology_service import record_bindings, record_link

MAX_ROWS = 25_000
MAX_PATHS = 1_000
MAX_RESULTS = 500
Key = Annotated[str, StringConstraints(min_length=1, max_length=records.MAX_KEY_LENGTH)]
Ref = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class Address(StrictBody):
    object_id: CatalogId
    key: Key | None = None
    instance_id: Ref | None = None

    @model_validator(mode="after")
    def one_identifier(self):
        if bool(self.key) == bool(self.instance_id):
            raise ValueError("请使用业务主键或实例标识之一定位对象")
        return self


class AnalysisRequest(StrictBody):
    kind: Literal["trace", "match", "set"]
    roots: list[Address] = Field(min_length=1, max_length=20)
    as_of: date | None = None
    material: Address | None = None
    fit: Address | None = None
    steps: list[PathStep] = Field(default_factory=list, max_length=12)
    filters: list[OntologyRecordFilter] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def check_arguments(self):
        if len({r.object_id for r in self.roots}) > 1:
            raise ValueError("一次查询的起点必须属于同一对象类型")
        if (self.kind == "set") != bool(self.steps) or (self.filters and self.kind != "set"):
            raise ValueError("请为对象集指定关系路径")
        if self.kind == "match" and (len(self.roots) != 1 or self.as_of):
            raise ValueError("材料适配仅支持一个当前对象")
        if self.kind != "match" and (self.fit or self.material):
            raise ValueError("此分析不接受配套或材料参数")
        return self


@dataclass(eq=False)
class Node:
    view: records.RecordView
    item: dict
    masked: set
    endpoint: tuple
    interface: dict
    duplicate_key: bool = False

    @property
    def obj(self):
        return self.view.object_type

    @property
    def role(self):
        return self.interface["role"]

    @property
    def id(self):
        return self.item["instance_id"]

    @property
    def key(self):
        return self.item["key"]

    def visible(self, code):
        if code and code not in self.masked:
            return self.item["values"].get(code)
        return None

    def slot(self, name):
        code = self.interface["fields"].get(name)
        field = next((f for f in self.obj.fields if f.code == code and f.status == "published"), None)
        return self.visible(code) if field is not None and valid_unit(name, field) else None

    def ref(self):
        label = self.visible("name")
        return {"instance_id": self.id, "object_id": self.obj.id, "object_code": self.obj.code,
                "object_name": self.obj.name, "key": self.key,
                "label": label if isinstance(label, str) and label.strip() else self.key}

    def address(self):
        return Address(object_id=self.obj.id, instance_id=self.id)


def _cached_read(read):
    """Replay source warnings only for analyses which read that same cached dependency."""
    @wraps(read)
    async def cached(self, arg):
        key = read.__name__, getattr(arg, "id", arg)
        if key not in self._cache:
            with self.warning_scope() as warnings:
                result = await read(self, arg)
                self._cache[key] = (result, warnings)
            return result
        result, warnings = self._cache[key]
        for warning in warnings:
            self.warn(warning)
        return result
    return cached


def _projected_endpoints(dialect, endpoints):
    # Compare the whole identity in SQL. A single set per side keeps the bind
    # count independent of projection size and avoids a large OR expression.
    if dialect == "postgresql":
        form_ids, record_ids, created = zip(*endpoints)
        rows = func.unnest(
            literal(form_ids, ARRAY(Integer)), literal(record_ids, ARRAY(Integer)), literal(created, ARRAY(String)),
        ).table_valued("form_id", "record_id", "created_at").render_derived()
        return select(rows.c.form_id, rows.c.record_id, rows.c.created_at)
    rows = func.json_each(json.dumps(list(endpoints), separators=(",", ":"))).table_valued("value")
    return select(*(func.json_extract(rows.c.value, f"$[{index}]") for index in range(3)))


class Graph:
    """Request-local only. Never share projected values or membership between users."""

    def __init__(self, db, user, day):
        self.db, self.user, self.day = db, user, day
        self.tenant = current_tenant_id(user)
        self.warnings = []
        self._cache = {}
        self._remaining = MAX_ROWS
        self.seen = {}

    @classmethod
    async def open(cls, db, user, day=None):
        self = cls(db, user, day or business_date())
        self.types = {obj.code: obj for obj in await db.scalars(select(OntologyObject).options(
            selectinload(OntologyObject.fields),
        ).filter_by(tenant_id=self.tenant, status="published").order_by(OntologyObject.id))}
        self.by_id = {obj.id: obj for obj in self.types.values()}
        self.interfaces = {code: interface_for(obj) for code, obj in self.types.items()}
        self.relations = {rel.id: rel for rel in await db.scalars(select(OntologyRelation).filter_by(
            tenant_id=self.tenant, status="published",
        ).order_by(OntologyRelation.id)) if rel.source_object_code in self.types and rel.target_object_code in self.types}
        return self

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    @contextmanager
    def warning_scope(self):
        previous, self.warnings = self.warnings, []
        try:
            yield self.warnings
        finally:
            warnings, self.warnings = self.warnings, previous
            for warning in warnings:
                self.warn(warning)

    def independent(self):
        """Share only the catalog. Each approval has its own traversal limit and evidence."""
        child = Graph(self.db, self.user, self.day)
        child.types, child.by_id = self.types, self.by_id
        child.interfaces, child.relations = self.interfaces, self.relations
        return child

    def role(self, code):
        return self.interfaces[code]["role"]

    def _node(self, row):
        view, item, masked, raw = row
        ref = item["instance_id"]
        if ref not in self.seen:
            endpoint = view.form.id, raw["id"], records._record_creation_identity(raw)
            self.seen[ref] = Node(view, item, masked, endpoint, self.interfaces[view.object_type.code])
        return self.seen[ref]

    @_cached_read
    async def views(self, obj):
        views = await records._active_views(self.db, self.user, obj)
        if len(views) + len(views[0].supplements) < len(record_bindings(obj)):
            self.warn("部分来源不可见，结果仅覆盖当前可读范围。")
        return views

    async def locate(self, address):
        obj = self.by_id.get(address.object_id)
        if not obj:
            raise HTTPException(404, "未找到已发布的对象类型")
        views = await self.views(obj)
        if address.instance_id:
            known = self.seen.get(address.instance_id)
            if known and known.obj.id == obj.id:
                return known
            row = await records.resolve_identity(self.db, self.user, views, address.instance_id)
        else:
            row = await records._find_instance(self.db, self.user, views, address.key)
        return self._node(row)

    @_cached_read
    async def rows(self, code):
        obj = self.types[code]
        result = {}
        by_key = {}
        try:
            views = await self.views(obj)
            async for row in records._iter_object_instances(self.db, self.user, views, on_incomplete=self.warn):
                if self._remaining <= 0:
                    self.warn("查询已达到记录上限，请缩小范围后重试。")
                    break
                self._remaining -= 1
                node = self._node(row)
                result[node.endpoint] = node
                # An older import can predate the cross-source uniqueness guard.
                # Keep both stable identities, but never certify an ambiguous trial.
                first = by_key.setdefault(node.key, node)
                if first is not node:
                    first.duplicate_key = node.duplicate_key = True
        except HTTPException as exc:
            if exc.status_code not in {403, 404, 409, 422}:
                raise
            self.warn("部分来源受限、存在重复主键或配置已变化，无法完整核对。")
            result = {}
        return result

    def adjacent(self, code, roles):
        for rel in self.relations.values():
            for outgoing, own, other in ((True, rel.source_object_code, rel.target_object_code),
                                          (False, rel.target_object_code, rel.source_object_code)):
                if code == own and self.role(other) in roles:
                    yield rel, outgoing, other

    async def _manual_links(self, rel, sources, targets):
        """Bound links touching visible records, including those with one missing peer."""
        link = OntologyRecordLink
        dialect = self.db.get_bind().dialect.name
        touches = []
        if sources:
            left = tuple_(link.source_form_id, link.source_record_id, link.source_created_at)
            touches.append(left.in_(_projected_endpoints(dialect, sources)))
        if targets:
            right = tuple_(link.target_form_id, link.target_record_id, link.target_created_at)
            touches.append(right.in_(_projected_endpoints(dialect, targets)))
        if not touches:
            return []
        query = select(link).filter_by(tenant_id=self.tenant, relation_id=rel.id).where(or_(*touches))
        links = (await self.db.scalars(query.order_by(link.id).limit(MAX_ROWS + 1))).all()
        if len(links) > MAX_ROWS:
            self.warn("人工关联超出查询上限，请缩小范围后重试。")
        return links[:MAX_ROWS]

    @_cached_read
    async def _index(self, rel):
        sources = await self.rows(rel.source_object_code)
        targets = await self.rows(rel.target_object_code)
        edges = defaultdict(dict)
        conflicts = set()
        missing_peers = set()

        def add(source, target, proof):
            edges[True, source.id][target.id] = (target, proof)
            edges[False, target.id][source.id] = (source, proof)

        rule = record_link(rel)
        if rule:
            by_key = defaultdict(list)
            for node in targets.values():
                by_key[node.key].append(node)
            for node in sources.values():
                field = rule["source_field"]
                if field in node.masked or field not in node.view.properties:
                    conflicts.add((True, node.id))
                    # Never inspect a hidden reference to guess its target. Any reverse
                    # traversal of this relation may be missing an authoritative edge.
                    conflicts.add((False, None))
                    continue
                matches = by_key.get(records._key(node.visible(field)), ())
                if len(matches) > 1:
                    conflicts.add((True, node.id))
                    conflicts.update((False, other.id) for other in matches)
                    continue
                for other in matches:
                    if records._valid_link(node.view, other.view, rule):
                        add(node, other, {"origin": "rule", **rule})
                    else:
                        conflicts.add((True, node.id))
                        conflicts.add((False, other.id))

        links = await self._manual_links(rel, sources, targets)
        proofs = await link_proofs(self.db, self.tenant, links)
        for link in links:
            source = sources.get(records._link_endpoint(link, source=True))
            target = targets.get(records._link_endpoint(link, source=False))
            proof = proofs.get(link.id, {})
            if not effective(proof, self.day):
                continue
            if source is None or target is None:
                # Only a reachable endpoint can have missing evidence. An archived
                # pair on another product must not invalidate an entire relation.
                if source:
                    missing_peers.add((True, source.id))
                if target:
                    missing_peers.add((False, target.id))
                continue
            existing = edges[True, source.id].get(target.id)
            evidence = existing[1] if existing else {}
            add(source, target, {**evidence, "link_id": link.id, "origin": "manual", **public_proof(proof, False)})

        for (outgoing, ref), group in edges.items():
            if single_target(rel, outgoing) and len(group) > 1:
                conflicts.add((outgoing, ref))
                conflicts.update((not outgoing, other) for other in group)
        return edges, conflicts, missing_peers

    async def neighbors(self, node, rel, outgoing):
        edges, conflicts, missing_peers = await self._index(rel)
        if (outgoing, node.id) in missing_peers:
            self.warn("部分已确认关联的端点无法核对，结果可能不完整。")
        if (outgoing, None) in conflicts:
            self.warn("部分匹配字段受限，无法完整核对反向关系。")
        if (outgoing, node.id) in conflicts:
            self.warn("关系存在冲突或匹配字段受限，已跳过无法确认的路径。")
            return []
        direction = "outgoing" if outgoing else "incoming"
        return [(other, {"relation_id": rel.id, "name": rel.name, "direction": direction, **proof})
                for other, proof in edges.get((outgoing, node.id), {}).values()]

    async def related(self, node, role):
        found = {}
        for rel, outgoing, _ in self.adjacent(node.obj.code, {role}):
            for other, step in await self.neighbors(node, rel, outgoing):
                found.setdefault(other.id, (other, step))
        return list(found.values())

    async def advance(self, paths, edges_for):
        result = []
        for node, path in paths:
            for rel, outgoing in edges_for(node):
                for other, via in await self.neighbors(node, rel, outgoing):
                    if len(result) >= MAX_PATHS:
                        self.warn("证据路径超过查询上限，当前只显示部分路径。")
                        return result
                    result.append((other, [*path, {**other.ref(), "via": via}]))
        return result

    def response(self, **data):
        return {**data, "as_of": self.day.isoformat(), "today": business_date().isoformat(),
                "complete": not self.warnings, "warnings": self.warnings}


def group_paths(graph, paths):
    grouped = {}
    for node, path in paths:
        if len(grouped) >= MAX_RESULTS and node.id not in grouped:
            graph.warn("对象数量超过展示上限，请缩小范围后重试。")
            continue
        grouped.setdefault(node.id, {**node.ref(), "paths": []})["paths"].append(path)
    return list(grouped.values())


async def object_set(graph, roots, body):
    code = roots[0].obj.code
    paths = [(node, [node.ref()]) for node in roots]
    for step in body.steps:
        rel = graph.relations.get(step.relation_id)
        code = follow_step(code, rel, step.direction)
        paths = await graph.advance(paths, lambda _: [(rel, step.direction == "outgoing")])
    predicates = compile_record_filters(graph.types[code].fields, body.filters)
    items = group_paths(graph, [(node, path) for node, path in paths if all(p(node.item, node.masked) for p in predicates)])
    return graph.response(kind="set", items=items, total=len(items))


def _day(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


async def service_state(graph, node):
    started = _day(node.slot("commissioned_on"))
    with graph.warning_scope() as unavailable:
        retirements = await graph.related(node, "retirement")
    retirement = retirements[0][0] if len(retirements) == 1 else None
    ended = _day(retirement.slot("retired_on")) if retirement else None
    status = node.slot("operational_status")
    retirement_key = node.slot("retirement_no")
    retirement_code = node.interface["fields"].get("retirement_no")
    readable_reference = not retirement_code or (
        retirement_code not in node.masked
        and (retirement_code in node.view.properties or retirement_code in node.item["values"])
    )
    no_reference = retirement_key is None or retirement_key == ""
    state = "unknown"
    if not readable_reference:
        graph.warn("部分产品的退役依据受限或缺失，在役状态待核对。")
    consistent_end = ended and started and ended >= started and (no_reference or str(retirement_key) == retirement.key)
    in_service = not retirements and no_reference and status in ("在役", "已投运", "运行中", "在用", "active")
    if readable_reference and not unavailable and started and (consistent_end or in_service):
        if graph.day < started:
            state = "not_started"
        elif ended and graph.day >= ended:
            state = "retired"
        else:
            state = "active"
    return {
        "state": state, "commissioned_on": started.isoformat() if started else None,
        "retired_on": ended.isoformat() if ended else None,
        "retirement": {**retirement.ref(), "via": retirements[0][1]} if retirement else None,
    }


async def trace(graph, roots):
    """Follow consumption and delivery, never fan out via a common supplier or catalog item."""
    if roots[0].role not in TRACE_CHAIN:
        raise HTTPException(422, "该对象尚未绑定来料追溯接口")
    paths = [(node, [node.ref()]) for node in roots]
    batches, products, orders, sales, customers = [], [], [], [], {}
    for index in range(TRACE_CHAIN.index(roots[0].role), len(TRACE_CHAIN)):
        role = TRACE_CHAIN[index]
        current = [(node, path) for node, path in paths if node.role == role]
        if role == "production_batch":
            batches = current
        if role == "delivery":
            for node, path in current:
                name = node.slot("customer_name")
                if isinstance(name, str) and name.strip():
                    customers.setdefault(name.strip(), []).append(path)
        if role == "product_instance":
            products = current
            break

        def next_edges(node):
            # A custom model may link a batch directly to its serialized units.
            for rel, outgoing, _ in graph.adjacent(node.obj.code, TRACE_CHAIN[index + 1:]):
                yield rel, outgoing

        next_paths = await graph.advance(current, next_edges)
        paths = [(node, path) for node, path in paths if node.role != role] + next_paths
        if len(paths) > MAX_PATHS:
            graph.warn("证据路径超过查询上限，当前只显示部分路径。")
            paths = paths[:MAX_PATHS]

    upstream = batches
    for role in ORDER_CHAIN:
        if not upstream:
            break
        upstream = await graph.advance(upstream, lambda node: ((r, out) for r, out, _ in graph.adjacent(node.obj.code, {role})))
        if role == "production_order":
            orders = upstream
        elif role == "sales_order":
            sales = upstream

    items = group_paths(graph, products)
    counts = dict.fromkeys(("active", "retired", "not_started", "unknown"), 0)
    for item in items:
        item.update(await service_state(graph, graph.seen[item["instance_id"]]))
        counts[item["state"]] += 1
    if not items:
        graph.warn("在可见范围内未找到通往产品实例的完整路径，不能据此排除影响。")
    return graph.response(
        kind="trace", items=items, total=len(items), counts=counts,
        batches=group_paths(graph, batches), orders=group_paths(graph, orders), sales_orders=group_paths(graph, sales),
        customers=[{"name": name, "paths": evidence} for name, evidence in customers.items()],
    )
