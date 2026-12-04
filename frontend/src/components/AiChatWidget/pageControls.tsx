import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { businessDataDesignPath, newBusinessFormDesignPath } from '@/config/navigation';
import { acknowledgePageAction } from '@/services/api';
import { useAiWorkbench } from './context';
import { AiLayoutTargetError, type AiLayoutOperation } from '@/utils/aiFormLayout';
import type { ComponentOperation } from '@/pages/ComponentPages/componentOperations';

interface FieldCondition {
  sourceField: string;
  operator: 'equals' | 'notEquals' | 'contains' | 'isEmpty' | 'notEmpty' | 'gt' | 'gte' | 'lt' | 'lte';
  value?: string;
}

export interface FieldProperties {
  label?: string; required?: boolean; readonly?: boolean; placeholder?: string; min?: number; max?: number;
  control_type?: 'text' | 'textarea' | 'code' | 'number' | 'select' | 'datetime' | 'switch' | 'upload' | 'relation';
  width?: 'quarter' | 'third' | 'half' | 'twoThird' | 'threeQuarter' | 'full';
  position?: number; help_text?: string;
  options?: Array<{ label: string; value: string }>;
  settings?: Pick<import('@/utils/formControls').ControlSettings, 'rows' | 'maxLength' | 'precision' | 'unit' | 'displayMode' | 'selectionMode' | 'maxFiles' | 'maxFileSize' | 'fileTypes' | 'checkedText' | 'uncheckedText'>;
  presentation?: import('@/utils/formLayout').ControlPresentation;
  default_value?: string | number | boolean;
  visible_when?: FieldCondition;
  required_when?: FieldCondition;
  computed?: import('@/utils/formCalculations').CalculationRule;
  reference?: { kind: 'businessForm' | 'masterData'; source: string; label_field: string; backfill?: Record<string, string> };
  encoding?: { prefix: string; date_pattern: 'YYYYMMDD' | 'YYMMDD' | 'YYYYMM' | 'YYMM'; sequence_length: number; reset_cycle: 'day' | 'month' | 'year' | 'none' };
}
export interface DraftField extends FieldProperties {
  field_name: string; label: string; required: boolean; placeholder: string;
  field_type: 'string' | 'text' | 'integer' | 'decimal' | 'date' | 'datetime' | 'code' | 'enum' | 'attachment' | 'boolean' | 'relation' | 'person';
}
export interface NewFormDraft {
  name: string; code: string; description: string; fields: DraftField[];
  application_id?: number;
  application_name?: string;
  layout_operations?: AiLayoutOperation[];
  menu_target?: { application_id: number; parent_id?: number; menu_title?: string; destination: string };
}

export interface PageAction {
  id: string;
  type: 'form_designer';
  form_id: number;
  action: 'draft_new' | 'open_draft' | 'add_field' | 'review' | 'confirm_draft' | 'confirm_layout_draft' | 'open' | 'select_field' | 'set_field_properties' | 'preview' | 'inspect_layout' | 'configure_layout';
  conversationId?: string;
  draft_id?: string;
  draft?: NewFormDraft;
  field?: NewFormDraft['fields'][number];
  field_name?: string;
  properties?: FieldProperties;
  layout_operations?: AiLayoutOperation[];
}
export type PageController = (action: PageAction) => Promise<Record<string, unknown>>;
export type ComponentPageAction = { id: string; type: 'component_page'; page_code: string } & (
  { action: 'inspect'; widget_id?: string } | { action: 'apply'; operations: ComponentOperation[] }
);
export type ApplicationNavigationAction = { id: string; type: 'application_navigation' } & (
  { action: 'open_application'; application: string } | { action: 'open_page'; page: string; application?: string }
);
export type ApplicationNavigationTarget = { application_id: number; application_name: string; page_name?: string };
export type WorkspaceReadiness = { navigationId: string; route: string; component_page?: { code: string; title: string } };
export type BrowserPageAction = PageAction | ComponentPageAction | ApplicationNavigationAction;
export type ComponentPageController = (action: ComponentPageAction) => Promise<Record<string, unknown>>;

function isDraftRoute(location: { pathname: string; search: string }, draftId: string) {
  return location.pathname === newBusinessFormDesignPath && new URLSearchParams(location.search).get('draft') === draftId;
}

export function AiPageActionRouter({ onOpenWorkspaceTarget, workspaceReadiness }: {
  onOpenWorkspaceTarget: (action: ApplicationNavigationAction, active: () => boolean) => Promise<ApplicationNavigationTarget>;
  workspaceReadiness?: WorkspaceReadiness;
}) {
  const { pageActions, finishPageAction, getPageController, getComponentPageController, controllerVersion } = useAiWorkbench();
  const navigate = useNavigate(), location = useLocation();
  const running = useRef(new Set<string>());
  const navigating = useRef(new Set<string>());
  const [navigationTarget, setNavigationTarget] = useState<{ id: string; target: ApplicationNavigationTarget }>();
  const currentLocation = useRef(location);
  currentLocation.current = location;
  const action = pageActions[0];
  const activeAction = useRef<string>();
  activeAction.current = action?.id;
  useEffect(() => {
    if (!action) return;
    const timer = window.setTimeout(() => {
      if (activeAction.current === action.id) {
        activeAction.current = undefined;
        const atDesigner = action.type === 'form_designer' && (action.draft_id
          ? isDraftRoute(currentLocation.current, action.draft_id)
          : `${currentLocation.current.pathname}${currentLocation.current.search}` === businessDataDesignPath(action.form_id, 'form'));
        const error = action.type === 'application_navigation'
          ? '工作台切换未完成，请检查当前页面是否有未保存的修改。'
          : running.current.has(action.id) ? '设计器操作未及时完成，已停止等待；页面可能保留部分修改，请检查当前草稿。' : atDesigner ? '设计器尚未加载完成，请稍后重试。' : '未能进入设计器，请检查当前页面状态后重试。';
        void acknowledgePageAction(action.id, { ok: false, error }).catch(() => undefined);
        running.current.delete(action.id);
        navigating.current.delete(action.id);
        finishPageAction(action.id);
      }
    }, 16000);
    return () => window.clearTimeout(timer);
  }, [action?.id, finishPageAction]);
  useEffect(() => {
    if (!action || running.current.has(action.id)) return;
    const execute = async (controller: () => Promise<Record<string, unknown>>) => {
      try {
        const state = await controller();
        if (activeAction.current !== action.id) return;
        await acknowledgePageAction(action.id, { ok: true, state });
      } catch (error) {
        if (activeAction.current === action.id) await acknowledgePageAction(action.id, {
          ok: false, error: error instanceof Error ? error.message : '页面操作失败',
          ...(error instanceof AiLayoutTargetError && { error_code: 'AI_FORM_LAYOUT_TARGET_INVALID' }),
        }).catch(() => undefined);
      } finally {
        running.current.delete(action.id);
        navigating.current.delete(action.id);
        finishPageAction(action.id);
      }
    };
    if (action.type === 'application_navigation') {
      if (navigationTarget?.id === action.id
        && location.state?.aiNavigationId === action.id
        && location.state?.applicationId === navigationTarget.target.application_id
        && workspaceReadiness?.navigationId === action.id) {
        running.current.add(action.id);
        void execute(async () => ({ ...navigationTarget.target, ready: true, route: workspaceReadiness.route,
          ...(workspaceReadiness.component_page && { component_page: workspaceReadiness.component_page }) }));
      } else if (!navigating.current.has(action.id)) {
        navigating.current.add(action.id);
        const active = () => activeAction.current === action.id;
        void onOpenWorkspaceTarget(action, active).then(target => {
          if (active()) setNavigationTarget({ id: action.id, target });
        }).catch(error => {
          if (!active()) return;
          running.current.add(action.id);
          void execute(async () => { throw error; });
        });
      }
      return;
    }
    if (action.type === 'component_page') {
      const controller = getComponentPageController(action.page_code);
      running.current.add(action.id);
      void execute(async () => {
        if (!controller) throw new Error('目标业务页面已关闭或已切换，请打开目标页面后重试');
        return controller(action);
      });
      return;
    }
    const draftId = action.draft_id;
    if (draftId && !isDraftRoute(location, draftId)) {
      if (action.action === 'draft_new' || action.action === 'open_draft') {
        // Navigation can suspend while the designer loads. Repeating it can trigger its unsaved-change blocker.
        if (!navigating.current.has(action.id)) {
          navigating.current.add(action.id);
          const search = new URLSearchParams({ draft: draftId });
          navigate(`${newBusinessFormDesignPath}?${search}`, { state: {
            aiFormDraft: { ...action.draft, fields: [], id: draftId, conversationId: action.conversationId },
          } });
        }
      } else {
        running.current.add(action.id);
        void execute(async () => { throw new Error('目标草稿已关闭或已切换，请打开目标草稿后重试。'); });
      }
      return;
    }
    const controller = getPageController(action.form_id, draftId);
    if (!controller) {
      if (!action.draft_id && !navigating.current.has(action.id)) {
        navigating.current.add(action.id);
        navigate(businessDataDesignPath(action.form_id, 'form'));
      }
      return;
    }
    running.current.add(action.id);
    void execute(async () => {
      const state = await controller(action);
      const activeLocation = currentLocation.current;
      if (draftId && !isDraftRoute(activeLocation, draftId)) throw new Error('设计器操作期间已离开目标草稿。');
      if (action.action === 'open_draft' || action.action === 'draft_new') {
        return { ...state, route: activeLocation.pathname + activeLocation.search + activeLocation.hash };
      }
      return state;
    });
  }, [action, location, navigationTarget, workspaceReadiness, onOpenWorkspaceTarget, controllerVersion,
    getPageController, getComponentPageController, finishPageAction, navigate]);
  return null;
}
