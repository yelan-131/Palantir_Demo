import { PropertyGroup, PropertyInspectorHeader } from '@/components/PropertyInspector';
import InspectorTabs from '@/components/PropertyInspector/InspectorTabs';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { canKeepPreviousResult } from '@/utils/refresh';
import RefreshButton from '@/components/RefreshButton';
import { useListMemory } from '@/hooks/useListMemory';
import { useIdentityEditor, useInspectorFocus } from './useIdentityEditor';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import type { DragEvent, Key } from 'react';
import {
  Avatar,
  Button,
  Dropdown,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Spin,
  Tag,
  Tree,
  Typography,
  message,
} from 'antd';
import {
  ApartmentOutlined,
  CloseOutlined,
  EditOutlined,
  HolderOutlined,
  MoreOutlined,
  PlusOutlined,
  RightOutlined,
  SaveOutlined,
  SearchOutlined,
} from '@/components/Icon/ant';
import {
  adminCreateOrgUnit,
  adminDeleteOrgUnit,
  adminListOrgUnits,
  adminListUsers,
  adminMoveOrgUnit,
  adminUpdateOrgUnit,
  type OrgMovePlacement,
} from '@/services/api';
import { formatServerDateTime } from '@/utils/dateTime';
import { IdentityInspectorValues } from './IdentityInspectorValues';
import './identityDirectory.css';

interface OrgUnitItem {
  id: number;
  parent_id?: number | null;
  code: string;
  name: string;
  org_type: string;
  sort_order: number;
  status: string;
  description?: string;
  member_count?: number;
  created_at?: string | null;
  updated_at?: string | null;
}

type OrgFormValues = Pick<OrgUnitItem, 'name' | 'code' | 'parent_id' | 'org_type' | 'sort_order' | 'status' | 'description'>;
type OrgParentOption = { label: string; value: number };

interface OrgRecord extends OrgUnitItem {
  ancestorIds: number[];
  childCount: number;
  descendantsCount: number;
  parentName: string;
  path: string[];
}

interface OrgTreeNode {
  key: number;
  title: string;
  org: OrgRecord;
  children: OrgTreeNode[];
  disableCheckbox?: boolean;
  className?: string;
}

interface OrgTreeDrop {
  targetId: number;
  placement: OrgMovePlacement;
}

interface UserItem {
  id: number;
  username: string;
  display_name?: string;
  is_active?: boolean;
  roles?: Array<{ name: string; label: string }>;
  org_units?: Array<{ id: number; position_title?: string; is_primary?: boolean }>;
}

const ORG_TYPES = [
  { label: '集团', value: 'company', color: 'blue' },
  { label: '工厂', value: 'factory', color: 'cyan' },
  { label: '部门', value: 'department', color: 'geekblue' },
  { label: '班组', value: 'team', color: 'green' },
];

function getOrgTypeMeta(value: string) {
  return ORG_TYPES.find((item) => item.value === value) || { label: value, value, color: 'default' };
}

function sortOrgs(a: OrgUnitItem, b: OrgUnitItem) {
  if (a.sort_order !== b.sort_order) return a.sort_order - b.sort_order;
  return a.id - b.id;
}

function matchesOrganization(org: Pick<OrgUnitItem, 'name' | 'code' | 'org_type' | 'description'> & { path: string[] }, keyword: string, type?: string) {
  return (!type || org.org_type === type) && (!keyword
    || org.name.toLowerCase().includes(keyword)
    || org.code.toLowerCase().includes(keyword)
    || org.path.join('/').toLowerCase().includes(keyword)
    || (org.description || '').toLowerCase().includes(keyword));
}

const orgEditFormId = 'organization-inline-edit';

// Tree records also carry paths, counts and timestamps. Compare only the seven editable fields.
function orgFormValues({ name, code, parent_id, org_type, sort_order, status, description }: OrgFormValues) {
  return { name, code, parent_id, org_type, sort_order, status, description };
}

export default function OrganizationManagement({ active }: { active: boolean }) {
  const [orgUnits, setOrgUnits] = useState<OrgUnitItem[]>([]);
  const [users, setUsers] = useState<UserItem[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [listFailed, setListFailed] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [editingOrg, setEditingOrg] = useState<OrgUnitItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [savingEdit, setSavingEdit] = useState(false);
  const [selectedOrgId, setSelectedOrgId] = useListMemory<number | null>('orgs-selection', null);
  const [checkedOrgIds, setCheckedOrgIds] = useState<number[]>([]);
  const [expandedOrgKeys, setExpandedOrgKeys] = useState<Key[] | null>(null);
  const [filteredExpandedKeys, setFilteredExpandedKeys] = useState<Key[] | null>(null);
  const [keyword, setKeyword] = useListMemory('orgs-query', '');
  const [typeFilter, setTypeFilter] = useListMemory<string | undefined>('orgs-type', undefined);
  const [moving, setMoving] = useState(false);
  const [treeDrop, setTreeDrop] = useState<OrgTreeDrop | null>(null);
  const draggedOrgId = useRef<number | null>(null);
  const moveInFlight = useRef(false);
  const saveInFlight = useRef(false);
  const latestRequest = useRef(0);
  const [createForm] = Form.useForm<OrgFormValues>();

  const fetchData = useCallback(async (showLoading = true) => {
    const request = ++latestRequest.current;
    if (showLoading) setLoading(true);
    try {
      const [orgRes, userRes] = await Promise.all([
        adminListOrgUnits(),
        adminListUsers().catch(() => null),
      ]);
      if (request !== latestRequest.current) return;
      const nextOrgUnits: OrgUnitItem[] = orgRes.data?.data || [];
      const nextOrgIds = new Set(nextOrgUnits.map((org) => org.id));
      setOrgUnits(nextOrgUnits);
      setCheckedOrgIds((current) => current.filter((id) => nextOrgIds.has(id)));
      setUsers(userRes?.data?.data ?? null);
      setListFailed(false);
      return true;
    } catch (error) {
      if (request === latestRequest.current) {
        setListFailed(true);
        if (!canKeepPreviousResult(error)) {
          setEditingOrg(null);
          setOrgUnits([]);
          setUsers(null);
          setCheckedOrgIds([]);
        }
        message.error('加载组织失败');
      }
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  }, []);

  useRequestEffect(() => {
    if (active) void fetchData(false);
    return () => { latestRequest.current += 1; };
  }, [active, fetchData]);

  const orgMaps = useMemo(() => {
    const knownIds = new Set(orgUnits.map((org) => org.id));
    const byId = new Map<number, OrgRecord>();
    const childrenByParent = new Map<number | null, OrgUnitItem[]>();

    orgUnits.forEach((org) => {
      const parentId = org.parent_id != null && knownIds.has(org.parent_id) ? org.parent_id : null;
      const siblings = childrenByParent.get(parentId) || [];
      siblings.push(org);
      childrenByParent.set(parentId, siblings);
    });

    childrenByParent.forEach((children) => children.sort(sortOrgs));

    const buildTree = (parent?: OrgRecord): OrgTreeNode[] => (childrenByParent.get(parent?.id ?? null) ?? []).map((org) => {
      const record: OrgRecord = {
        ...org,
        ancestorIds: parent ? [...parent.ancestorIds, parent.id] : [],
        childCount: childrenByParent.get(org.id)?.length ?? 0,
        descendantsCount: 0,
        parentName: parent?.name ?? '-',
        path: parent ? [...parent.path, org.name] : [org.name],
      };
      byId.set(org.id, record);
      const children = buildTree(record);
      record.descendantsCount = children.reduce((total, child) => total + 1 + child.org.descendantsCount, 0);
      return { key: org.id, title: org.name, org: record, children };
    });

    const tree = buildTree();
    return {
      byId,
      childrenByParent,
      tree,
      initialExpandedKeys: [...byId.values()]
        .filter((org) => org.childCount > 0 && org.ancestorIds.length < 2)
        .map((org) => org.id),
    };
  }, [orgUnits]);

  const normalizedKeyword = keyword.trim().toLowerCase();
  const filtering = Boolean(normalizedKeyword || typeFilter);
  const { treeData, matchingOrgIds, matchingBranchKeys } = useMemo(() => {
    const matchingOrgIds = new Set<number>();
    orgMaps.byId.forEach((org) => {
      if (matchesOrganization(org, normalizedKeyword, typeFilter)) matchingOrgIds.add(org.id);
    });
    const matchingBranchKeys: Key[] = [];
    const filterTree = (nodes: OrgTreeNode[]): OrgTreeNode[] => nodes.flatMap((node) => {
      const matches = matchingOrgIds.has(node.key);
      const children = filterTree(node.children);
      if (!matches && !children.length) return [];
      if (children.length) matchingBranchKeys.push(node.key);
      return [{
        ...node,
        children,
        disableCheckbox: !matches,
        className: matches ? undefined : 'org-tree-context',
      }];
    });
    return { treeData: filtering ? filterTree(orgMaps.tree) : orgMaps.tree, matchingOrgIds, matchingBranchKeys };
  }, [filtering, normalizedKeyword, orgMaps, typeFilter]);

  const firstMatch = matchingOrgIds.values().next().value;
  const firstMatchingOrg = firstMatch === undefined ? null : orgMaps.byId.get(firstMatch);
  const selectedOrg = selectedOrgId !== null && (
    matchingOrgIds.has(selectedOrgId) || matchingBranchKeys.includes(selectedOrgId)
  ) ? orgMaps.byId.get(selectedOrgId) ?? null : firstMatchingOrg ?? null;

  const revealOrganization = (id: number) => {
    const org = orgMaps.byId.get(id);
    if (!org) return;
    if (!matchingOrgIds.has(id)) {
      setKeyword('');
      setTypeFilter(undefined);
      setFilteredExpandedKeys(null);
    } else if (filtering) {
      setFilteredExpandedKeys((current) => [...new Set([...(current ?? matchingBranchKeys), ...org.ancestorIds])]);
    }
    setExpandedOrgKeys((current) => [...new Set([...(current ?? orgMaps.initialExpandedKeys), ...org.ancestorIds])]);
    setSelectedOrgId(id);
  };

  const orgMembership = useMemo(() => {
    if (!selectedOrg || !users) return null;
    const directMembers: UserItem[] = [];
    let branchMemberCount = 0;
    for (const user of users) {
      const belongsDirectly = user.org_units?.some((org) => org.id === selectedOrg.id);
      if (belongsDirectly) directMembers.push(user);
      if (belongsDirectly || user.org_units?.some((org) => orgMaps.byId.get(org.id)?.ancestorIds.includes(selectedOrg.id))) {
        branchMemberCount += 1;
      }
    }
    return { directMembers, branchMemberCount };
  }, [orgMaps.byId, selectedOrg, users]);

  const createParentOptions = useMemo(
    () => orgUnits.map((org) => ({ label: org.name, value: org.id })),
    [orgUnits],
  );
  const editParentOptions = useMemo(
    () => editingOrg ? createParentOptions.filter(({ value }) => (
      value !== editingOrg.id && !orgMaps.byId.get(value)?.ancestorIds.includes(editingOrg.id)
    )) : [],
    [createParentOptions, editingOrg, orgMaps.byId],
  );

  const editor = useIdentityEditor({
    tab: 'orgs', open: Boolean(editingOrg) || createOpen, busy: savingEdit || creating,
    onDiscard: () => {
      setEditingOrg(null);
      setCreateOpen(false);
    },
  });

  const openCreate = (parentId?: number) => {
    const defaults = {
      org_type: parentId ? 'team' : 'department',
      parent_id: parentId,
      status: 'active',
      sort_order: 100,
    };
    createForm.setFieldsValue(defaults);
    editor.capture(defaults);
    setCreateOpen(true);
  };

  const selectOrganization = (id: number) => {
    if (saveInFlight.current || editingOrg?.id === id) return;
    editor.requestDiscard(() => {
      setEditingOrg(null);
      setSelectedOrgId(id);
    }, '切换组织后，本次填写的内容将丢失。');
  };

  const openEdit = (record: OrgUnitItem) => {
    if (saveInFlight.current || editingOrg?.id === record.id) return;
    editor.requestDiscard(() => {
      editor.capture(orgFormValues(record));
      setSelectedOrgId(record.id);
      setEditingOrg(record);
    }, '切换组织后，本次填写的内容将丢失。');
  };

  const submitCreate = async (values: OrgFormValues) => {
    if (creating) return;
    setCreating(true);
    try {
      const response = await adminCreateOrgUnit(values);
      message.success('组织已创建');
      setCreateOpen(false);
      await fetchData(false);
      editor.markUpdated(response.data?.id ?? response.data?.data?.id);
    } catch {
      message.error('创建组织失败');
    } finally {
      setCreating(false);
    }
  };

  const submitEdit = async (values: OrgFormValues) => {
    if (!editingOrg || saveInFlight.current) return;
    if (!editor.dirty) {
      setEditingOrg(null);
      return;
    }
    saveInFlight.current = true;
    setSavingEdit(true);
    const updates = { ...values, parent_id: values.parent_id ?? null, sort_order: values.sort_order ?? editingOrg.sort_order };
    try {
      await adminUpdateOrgUnit(editingOrg.id, updates);
      const parent = updates.parent_id === null ? undefined : orgMaps.byId.get(updates.parent_id);
      const ancestors = parent ? [...parent.ancestorIds, parent.id] : [];
      const nextPath = [...(parent?.path ?? []), updates.name];
      setExpandedOrgKeys((current) => [...new Set([...(current ?? orgMaps.initialExpandedKeys), ...ancestors])]);
      if (!matchesOrganization({ ...updates, path: nextPath }, normalizedKeyword, typeFilter)) {
        setKeyword('');
        setTypeFilter(undefined);
      }
      setFilteredExpandedKeys(null);
      setOrgUnits((current) => current.map((org) => org.id === editingOrg.id ? { ...org, ...updates } : org));
      setEditingOrg(null);
      editor.markUpdated(editingOrg.id);
      message.success('组织已更新');
      void fetchData(false);
    } catch {
      message.error('更新组织失败');
    } finally {
      saveInFlight.current = false;
      setSavingEdit(false);
    }
  };

  const updateSelectedStatus = async (status: string) => {
    if (!checkedOrgIds.length) return;
    try {
      await Promise.all(checkedOrgIds.map((id) => adminUpdateOrgUnit(id, { status })));
      message.success(status === 'active' ? '已批量启用组织' : '已批量停用组织');
      setCheckedOrgIds([]);
      fetchData();
    } catch {
      message.error('批量更新组织失败');
    }
  };

  const moveOrganization = (source: OrgRecord, target: OrgRecord, placement: OrgMovePlacement) => {
    if (moveInFlight.current || source.id === target.id || target.ancestorIds.includes(source.id)) return;
    const parentId = placement === 'inside' ? target.id : target.parent_id ?? null;
    const changesParent = parentId !== (source.parent_id ?? null);
    const saveMove = async () => {
      if (moveInFlight.current) return;
      moveInFlight.current = true;
      setMoving(true);
      try {
        await adminMoveOrgUnit(source.id, target.id, placement);
        const destinationBranch = placement === 'inside' ? [...target.ancestorIds, target.id] : target.ancestorIds;
        setExpandedOrgKeys((current) => [...new Set([...(current ?? orgMaps.initialExpandedKeys), ...destinationBranch])]);
        setSelectedOrgId(source.id);
        await fetchData();
        message.success(changesParent ? '组织已移动' : '组织顺序已更新');
      } catch {
        message.error('组织移动失败');
        await fetchData();
      } finally {
        moveInFlight.current = false;
        setMoving(false);
      }
    };

    if (!changesParent) {
      void saveMove();
      return;
    }
    const destinationPath = placement === 'inside' ? target.path : target.path.slice(0, -1);
    Modal.confirm({
      title: '移动组织',
      content: `将「${source.name}」及其下级移动到${destinationPath.length ? `「${destinationPath.join(' / ')}」` : '根级'}。移动可能影响按组织层级配置的数据范围。`,
      okText: '移动',
      onOk: saveMove,
    });
  };

  const busy = loading || moving || savingEdit;
  const editing = editingOrg !== null;
  const expandedKeys = useMemo(() => filtering
    ? filteredExpandedKeys ?? matchingBranchKeys
    : expandedOrgKeys ?? [...new Set([...orgMaps.initialExpandedKeys, ...(selectedOrg?.ancestorIds ?? [])])],
  [filtering, filteredExpandedKeys, matchingBranchKeys, expandedOrgKeys, orgMaps, selectedOrg]);

  useEffect(() => {
    if (treeDrop?.placement !== 'inside' || expandedKeys.includes(treeDrop.targetId)
      || !orgMaps.byId.get(treeDrop.targetId)?.childCount) return;
    const timer = window.setTimeout(() => {
      setExpandedOrgKeys((current) => [...(current ?? orgMaps.initialExpandedKeys), treeDrop.targetId]);
    }, 600);
    return () => window.clearTimeout(timer);
  }, [treeDrop, expandedKeys, orgMaps]);

  const getTreeDrop = (event: DragEvent<HTMLDivElement>, sourceId: number): OrgTreeDrop | null => {
    if (filtering || busy || editing || !(event.target instanceof Element)) return null;
    const row = event.target.closest('.ant-tree-treenode');
    const label = row?.querySelector<HTMLElement>('[data-org-id]');
    const target = label && orgMaps.byId.get(Number(label.dataset.orgId));
    if (!row || !target || target.id === sourceId || target.ancestorIds.includes(sourceId)) return null;
    const bounds = row.getBoundingClientRect();
    const dropRatio = (event.clientY - bounds.top) / bounds.height;
    const placement = dropRatio < 0.25 ? 'before' : dropRatio > 0.75 ? 'after' : 'inside';
    return { targetId: target.id, placement };
  };

  const clearDrag = () => {
    draggedOrgId.current = null;
    setTreeDrop(null);
  };

  return (
    <div className="org-management-console">
      <div className="identity-directory-toolbar">
        <div className="identity-directory-search org-directory-filters">
          <Input.Search
            aria-label="搜索组织"
            placeholder="搜索组织、编码或路径"
            value={keyword}
            disabled={editing}
            onChange={(event) => { setKeyword(event.target.value); setFilteredExpandedKeys(null); }}
            allowClear
          />
          <Select
            aria-label="筛选组织类型"
            placeholder="全部类型"
            value={typeFilter}
            disabled={editing}
            onChange={(value) => { setTypeFilter(value); setFilteredExpandedKeys(null); }}
            options={ORG_TYPES.map(({ label, value }) => ({ label, value }))}
            virtual={false}
            allowClear
          />
        </div>
        <Space className="org-directory-actions" wrap>
          <RefreshButton aria-label="刷新组织列表" iconOnly busy={loading} disabled={moving || editing} onRefresh={() => fetchData()} />
          <Button icon={<PlusOutlined />} onClick={() => selectedOrg && openCreate(selectedOrg.id)} disabled={busy || editing || !selectedOrg}>
            新增下级
          </Button>
          <Button type="primary" icon={<PlusOutlined />} disabled={busy || editing} onClick={() => openCreate()}>新建组织</Button>
        </Space>
      </div>

      <div className="org-management-workbench">
        <section className="identity-directory-list identity-record-list org-list-panel" aria-label="组织列表" aria-busy={busy}>
          {checkedOrgIds.length > 0 && (
            <Space className="org-directory-selection" wrap>
              <Typography.Text type="secondary">已选 {checkedOrgIds.length} 项</Typography.Text>
              <Button size="small" disabled={busy || editing} onClick={() => updateSelectedStatus('active')}>批量启用</Button>
              <Button size="small" disabled={busy || editing} onClick={() => updateSelectedStatus('inactive')}>批量停用</Button>
              <Button size="small" onClick={() => setCheckedOrgIds([])}>清除</Button>
            </Space>
          )}

          <div
            className="identity-record-scroll org-tree-scroll"
            onDragEndCapture={clearDrag}
            onDragEnterCapture={(event) => {
              const sourceId = draggedOrgId.current;
              if (sourceId === null) return;
              event.stopPropagation();
              if (getTreeDrop(event, sourceId)) event.preventDefault();
            }}
            onDragOverCapture={(event) => {
              const sourceId = draggedOrgId.current;
              if (sourceId === null) return;
              event.stopPropagation();
              const drop = getTreeDrop(event, sourceId);
              if (drop) event.preventDefault();
              event.dataTransfer.dropEffect = drop ? 'move' : 'none';
              setTreeDrop((current) => current?.targetId === drop?.targetId && current?.placement === drop?.placement ? current : drop);
            }}
            onDragLeaveCapture={(event) => {
              if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) {
                setTreeDrop(null);
              }
            }}
            onDropCapture={(event) => {
              const sourceId = draggedOrgId.current;
              if (sourceId === null) return;
              event.preventDefault();
              event.stopPropagation();
              const drop = getTreeDrop(event, sourceId);
              clearDrag();
              if (!drop) return;
              const source = orgMaps.byId.get(sourceId);
              const target = orgMaps.byId.get(drop.targetId);
              if (source && target) moveOrganization(source, target, drop.placement);
            }}
          >
            {treeData.length > 0 && (
              <div className="identity-record-head org-tree-header" aria-hidden="true">
                <span className="org-tree-column-name">组织名称</span>
                <span>成员</span>
                <span data-column="status">状态</span>
              </div>
            )}
            <Spin spinning={moving || (loading && !orgUnits.length)}>
              {treeData.length ? (
                <Tree<OrgTreeNode>
                  className="org-directory-tree"
                  aria-label="组织结构"
                  blockNode
                  showLine={{ showLeafIcon: false }}
                  checkable
                  checkStrictly
                  draggable={filtering || busy || editing ? false : { icon: <HolderOutlined /> }}
                  treeData={treeData}
                  expandedKeys={expandedKeys}
                  autoExpandParent={false}
                  selectedKeys={selectedOrg ? [selectedOrg.id] : []}
                  checkedKeys={checkedOrgIds}
                  onExpand={filtering ? setFilteredExpandedKeys : setExpandedOrgKeys}
                  onDragStart={({ node, event }) => {
                    draggedOrgId.current = node.key;
                    event.dataTransfer.effectAllowed = 'move';
                  }}
                  onSelect={(_, { node }) => selectOrganization(node.key)}
                  onCheck={(_, { node, checked }) => setCheckedOrgIds((current) => checked
                    ? [...new Set([...current, node.key])]
                    : current.filter((id) => id !== node.key))}
                  onDoubleClick={(_, node) => { if (!busy) openEdit(node.org); }}
                  onKeyDown={(event) => {
                    if (event.key === 'F2' && !busy && selectedOrg) {
                      event.preventDefault();
                      openEdit(selectedOrg);
                    }
                  }}
                  titleRender={({ org }) => {
                    const typeMeta = getOrgTypeMeta(org.org_type);
                    const dropPlacement = treeDrop?.targetId === org.id ? treeDrop.placement : undefined;
                    const isActive = org.status === 'active';
                    return (
                      <span className={org.id === editor.updatedId ? "org-tree-node-label mf-row-updated" : "org-tree-node-label"} data-org-id={org.id} data-drop-placement={dropPlacement}>
                        <span className="identity-record-name">
                          <span className="identity-record-icon"><ApartmentOutlined aria-hidden="true" /></span>
                          <span className="identity-record-name-text org-directory-name">
                            <strong className="identity-record-truncate" title={org.name}>{org.name}</strong>
                            <Tag color={typeMeta.color}>{typeMeta.label}</Tag>
                          </span>
                        </span>
                        <span className="identity-record-cell identity-record-truncate ui-num">
                          <span className="identity-record-cell-label">成员 </span>{org.member_count ?? 0}
                        </span>
                        <span className="identity-record-cell">
                          <span className="identity-record-cell-label">状态 </span>
                          <span className="identity-record-status" data-active={isActive || undefined}>{isActive ? '启用' : '停用'}</span>
                        </span>
                      </span>
                    );
                  }}
                />
              ) : !loading && (
                <p className="identity-record-placeholder" role="status">{listFailed ? '读取组织列表失败，请刷新重试' : filtering ? '没有符合条件的组织' : '暂无组织'}</p>
              )}
            </Spin>
          </div>
          <footer className="identity-record-footer org-tree-footer">
            <span aria-live="polite">{filtering ? '匹配' : '共'} {matchingOrgIds.size.toLocaleString('zh-CN')} 个组织</span>
            {treeData.length > 0 && <span className="org-tree-interaction-hint">{filtering ? '清除筛选后可拖动' : '拖入节点调整层级 · 拖到节点间排序 · 双击编辑'}</span>}
          </footer>
        </section>

        <OrgPreviewPanel
          org={selectedOrg}
          children={(selectedOrg && orgMaps.childrenByParent.get(selectedOrg.id)) || []}
          members={orgMembership?.directMembers ?? null}
          branchMemberCount={orgMembership?.branchMemberCount}
          busy={busy}
          edit={editingOrg && selectedOrg?.id === editingOrg.id ? {
            initialValues: orgFormValues(editingOrg),
            parentOptions: editParentOptions,
            saving: savingEdit,
            onChange: editor.track,
            fieldClass: editor.fieldClass,
            onSave: submitEdit,
            onCancel: editor.requestClose,
          } : undefined}
          onSelectOrganization={revealOrganization}
          onCreateChild={(id) => openCreate(id)}
          onEdit={(org) => openEdit(org)}
          onToggleStatus={async (org) => {
            await adminUpdateOrgUnit(org.id, { status: org.status === 'active' ? 'inactive' : 'active' });
            message.success(org.status === 'active' ? '组织已停用' : '组织已启用');
            fetchData();
          }}
          onDelete={async (org) => {
            await adminDeleteOrgUnit(org.id);
            message.success('组织已删除');
            fetchData();
          }}
        />
      </div>

      {editor.discardDialog}
      <Modal
        title="新建组织"
        open={active && createOpen}
        onOk={() => createForm.submit()}
        onCancel={editor.requestClose}
        keyboard={!creating && !editor.confirming}
        confirmLoading={creating}
        forceRender
        afterClose={() => createForm.resetFields()}
      >
        <Form form={createForm} name="organization-create" layout="vertical" disabled={creating}
          onFinish={submitCreate} onValuesChange={(_, values) => editor.track(values)}>
          <OrgFormFields parentOptions={createParentOptions} />
        </Form>
      </Modal>
    </div>
  );
}

function OrgFormFields({ parentOptions, fieldClass }: {
  parentOptions: OrgParentOption[];
  fieldClass?: (field: string) => string | undefined;
}) {
  return (
    <>
      <Form.Item className={fieldClass?.('name')} label="组织名称" name="name" rules={[{ required: true, message: '请输入组织名称' }]}>
        <Input data-edit-entry />
      </Form.Item>
      <Form.Item className={fieldClass?.('code')} label="组织编码" name="code" rules={[{ required: true, message: '请输入组织编码' }]}>
        <Input placeholder="production" />
      </Form.Item>
      <Form.Item className={fieldClass?.('parent_id')} label="上级组织" name="parent_id">
        <Select allowClear placeholder="根级组织" options={parentOptions} />
      </Form.Item>
      <Form.Item className={fieldClass?.('org_type')} label="组织类型" name="org_type">
        <Select options={ORG_TYPES.map(({ label, value }) => ({ label, value }))} />
      </Form.Item>
      <Form.Item className={fieldClass?.('sort_order')} label="排序" name="sort_order">
        <InputNumber style={{ width: '100%' }} min={0} />
      </Form.Item>
      <Form.Item className={fieldClass?.('status')} label="状态" name="status">
        <Select options={[{ label: '启用', value: 'active' }, { label: '停用', value: 'inactive' }]} />
      </Form.Item>
      <Form.Item className={fieldClass?.('description')} label="说明" name="description">
        <Input.TextArea rows={3} />
      </Form.Item>
    </>
  );
}

function OrgPreviewPanel({
  org,
  children,
  members,
  branchMemberCount,
  busy,
  edit,
  onSelectOrganization,
  onCreateChild,
  onEdit,
  onToggleStatus,
  onDelete,
}: {
  org: OrgRecord | null;
  children: OrgUnitItem[];
  members: UserItem[] | null;
  branchMemberCount?: number;
  busy: boolean;
  edit?: {
    initialValues: OrgFormValues;
    parentOptions: OrgParentOption[];
    saving: boolean;
    onChange: (values: OrgFormValues) => void;
    fieldClass: (field: string) => string | undefined;
    onSave: (values: OrgFormValues) => Promise<void>;
    onCancel: () => void;
  };
  onSelectOrganization: (id: number) => void;
  onCreateChild: (id: number) => void;
  onEdit: (org: OrgUnitItem) => void;
  onToggleStatus: (org: OrgRecord) => Promise<void>;
  onDelete: (org: OrgRecord) => Promise<void>;
}) {
  const [activeTab, setActiveTab] = useState('detail');
  const editing = edit !== undefined;
  const panel = useInspectorFocus(org?.id, editing);
  useEffect(() => {
    if (editing) setActiveTab('detail');
  }, [editing]);

  if (!org) {
    return (
      <aside className="org-preview-panel identity-preview property-inspector" aria-label="组织详情">
        <Empty className="identity-preview-empty" image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无组织可显示" />
      </aside>
    );
  }

  const typeMeta = getOrgTypeMeta(org.org_type);
  const memberCount = org.member_count ?? members?.length ?? 0;
  const parentId = org.ancestorIds[org.ancestorIds.length - 1];
  const statusLabel = org.status === 'active' ? '启用' : '停用';
  const toggleStatusLabel = org.status === 'active' ? '停用' : '启用';

  const tabs = [
    {
      key: 'detail',
      label: '详情',
      children: edit ? (
        <PropertyGroup key={org.id} title="组织信息">
          <Form<OrgFormValues>
            className="org-inline-edit-form"
            id={orgEditFormId}
            name={orgEditFormId}
            layout="horizontal"
            colon={false}
            size="small"
            disabled={edit.saving}
            initialValues={edit.initialValues}
            onValuesChange={(_, values) => edit.onChange(values)}
            onFinish={edit.onSave}
            scrollToFirstError={{ focus: true }}
          >
            <OrgFormFields parentOptions={edit.parentOptions} fieldClass={edit.fieldClass} />
          </Form>
        </PropertyGroup>
      ) : (
        <>
          <PropertyGroup title="组织信息">
            <IdentityInspectorValues items={[
              { label: '编码', value: <code className="ui-mono">{org.code}</code> },
              {
                label: '上级组织',
                value: parentId === undefined ? (org.parent_id == null ? '根级组织' : null) : (
                  <Button type="link" size="small" className="org-parent-link" onClick={() => onSelectOrganization(parentId)}>
                    {org.parentName}
                  </Button>
                ),
              },
              ...(org.ancestorIds.length ? [{ label: '组织路径', value: org.path.join(' / ') }] : []),
              { label: '说明', value: org.description },
            ]} />
          </PropertyGroup>
          {(org.created_at || org.updated_at) && (
            <PropertyGroup title="时间信息" defaultOpen={false}>
              <IdentityInspectorValues items={[
                { label: '创建时间', value: formatServerDateTime(org.created_at, '—') },
                { label: '最近变更', value: formatServerDateTime(org.updated_at, '—') },
              ]} />
            </PropertyGroup>
          )}
        </>
      ),
    },
    {
      key: 'members',
      label: `成员 (${memberCount})`,
      children: <MembersBlock key={org.id} members={members} orgId={org.id} />,
    },
    {
      key: 'children',
      label: `下级 (${org.childCount})`,
      children: (
        <ChildrenBlock children={children} onSelect={(id) => {
          onSelectOrganization(id);
          setActiveTab('detail');
        }} />
      ),
    },
    {
      key: 'impact',
      label: '影响范围',
      children: (
        <>
          <PropertyGroup title="组织与成员">
            <IdentityInspectorValues items={[
              { label: '直属成员', value: `${memberCount} 人` },
              { label: '直接下级', value: `${org.childCount} 个` },
              ...(org.descendantsCount ? [
                { label: '全部下级', value: `${org.descendantsCount} 个` },
                {
                  label: '分支成员',
                  value: branchMemberCount === undefined ? '暂不可用' : `${branchMemberCount} 人（按账号去重）`,
                },
              ] : []),
            ]} />
          </PropertyGroup>
          <PropertyGroup title="调整层级">
            <p className="org-impact-note">移动组织时，其下级会一起移动，成员保留原组织归属。依赖组织层级的数据权限会按新层级匹配。</p>
          </PropertyGroup>
        </>
      ),
    },
  ];

  return (
    <aside ref={panel} className="org-preview-panel identity-preview property-inspector" aria-label="组织详情" aria-busy={edit?.saving} data-editing={editing || undefined}>
      <PropertyInspectorHeader
        className="property-inspector-header-compact"
        title={org.name}
        titleAccessory={(
          <span className="identity-preview-tags">
            <Tag color={typeMeta.color}>{typeMeta.label}</Tag>
            <Tag color={org.status === 'active' ? 'green' : 'default'}>{statusLabel}</Tag>
          </span>
        )}
        actions={edit ? (
          <>
            <Button key="save" size="small" type="primary" icon={<SaveOutlined />} htmlType="submit" form={orgEditFormId} loading={edit.saving}>保存</Button>
            <Button size="small" icon={<CloseOutlined />} disabled={edit.saving} onClick={edit.onCancel}>取消</Button>
          </>
        ) : (
          <>
            <Button
              key="edit"
              data-edit-trigger
              size="small"
              icon={<EditOutlined />}
              disabled={busy}
              onClick={(event) => {
                event.preventDefault();
                onEdit(org);
              }}
            >
              编辑
            </Button>
            <Dropdown
              trigger={['click']}
              placement="bottomRight"
              menu={{ items: [
                { key: 'add-child', label: '新增下级', onClick: () => onCreateChild(org.id) },
                {
                  key: 'status',
                  label: toggleStatusLabel,
                  onClick: async () => {
                    try {
                      await onToggleStatus(org);
                    } catch {
                      message.error(`${toggleStatusLabel}组织失败`);
                    }
                  },
                },
                {
                  key: 'delete',
                  label: '删除',
                  danger: true,
                  disabled: org.childCount > 0 || memberCount > 0,
                  onClick: () => {
                    Modal.confirm({
                      title: '确定删除该组织？',
                      content: org.name,
                      okText: '删除',
                      okButtonProps: { danger: true },
                      onOk: () => onDelete(org),
                    });
                  },
                },
              ] }}
            >
              <Button size="small" type="text" icon={<MoreOutlined />} aria-label="更多组织操作" disabled={busy} />
            </Dropdown>
          </>
        )}
      />
      <InspectorTabs
        className="identity-preview-tabs"
        aria-label="组织详情分类"
        animated={false}
        activeKey={editing ? 'detail' : activeTab}
        onChange={setActiveTab}
        items={editing ? tabs.map((tab) => ({ ...tab, disabled: tab.key !== 'detail' })) : tabs}
      />
    </aside>
  );
}

function MembersBlock({ members, orgId }: { members: UserItem[] | null; orgId: number }) {
  const [search, setSearch] = useState('');
  const normalizedSearch = search.trim().toLowerCase();
  const memberRows = members?.map((member) => ({
    member,
    displayName: member.display_name || member.username,
    membership: member.org_units?.find((unit) => unit.id === orgId),
  })) ?? [];
  const visibleMembers = memberRows.filter(({ member, displayName, membership }) =>
    [displayName, member.username, membership?.position_title].some((value) => value?.toLowerCase().includes(normalizedSearch)),
  );

  return (
    <PropertyGroup title="直属成员">
      {(memberRows.length > 1 || search) && (
        <div className="org-panel-search">
          <Input
            size="small"
            prefix={<SearchOutlined />}
            aria-label="搜索成员"
            placeholder="搜索姓名、账号或岗位"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            allowClear
          />
        </div>
      )}
      {visibleMembers.length ? (
        <ul className="org-preview-list">
          {visibleMembers.map(({ member, displayName, membership }) => {
            const roleLabels = member.roles?.map((role) => role.label || role.name).join('、');
            const memberContext = [displayName !== member.username ? member.username : null, membership?.position_title]
              .filter(Boolean).join(' · ');
            return (
              <li key={member.id} className="org-member-row">
                <Avatar size={28}>{displayName.slice(0, 1)}</Avatar>
                <div className="org-member-copy">
                  <strong>{displayName}</strong>
                  {memberContext && <small>{memberContext}</small>}
                  <small>{roleLabels || '未分配角色'}</small>
                </div>
                <span className="identity-preview-tags org-member-membership">
                  {membership?.is_primary && <Tag color="blue">主组织</Tag>}
                  <Tag color={member.is_active === false ? 'default' : 'green'}>
                    {member.is_active === false ? '停用' : '启用'}
                  </Tag>
                </span>
              </li>
            );
          })}
        </ul>
      ) : (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={!members ? '成员数据暂不可用' : normalizedSearch ? '没有匹配的成员' : '暂无直属成员'}
        />
      )}
    </PropertyGroup>
  );
}

function ChildrenBlock({ children, onSelect }: {
  children: OrgUnitItem[];
  onSelect: (id: number) => void;
}) {
  return (
    <PropertyGroup title="直接下级">
      {children.length ? (
        <ul className="org-preview-list">
          {children.map((child) => (
            <li key={child.id}>
              <button type="button" className="org-child-link" onClick={() => onSelect(child.id)}>
                <span>
                  <strong>{child.name}</strong>
                  <small>{getOrgTypeMeta(child.org_type).label} · {child.member_count ?? 0} 人</small>
                </span>
                <Tag color={child.status === 'active' ? 'green' : 'default'}>
                  {child.status === 'active' ? '启用' : '停用'}
                </Tag>
                <RightOutlined />
              </button>
            </li>
          ))}
        </ul>
      ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无下级组织" />}
    </PropertyGroup>
  );
}
