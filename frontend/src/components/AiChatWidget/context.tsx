import { createContext, useContext, useMemo, useState, useRef, useCallback, type ReactNode } from 'react';

import type { BrowserPageAction, ComponentPageController, PageController } from './pageControls';
import type { DesignPreview } from './designPreview';

export type AiSurface = 'global' | 'knowledge';

export interface AiWorkbenchPanel {
  key: string;
  label: string;
  content: ReactNode;
}

export interface AiKnowledgeContext {
  surface: 'knowledge';
  documentId?: string;
  documentTitle?: string;
  documentSummary?: string;
  knowledgeMode?: string | number;
  panels: AiWorkbenchPanel[];
}

export interface DesignerDraftSaveReceipt {
  draftId: string;
  formId: number;
  conversationId: string;
  continuationPending: boolean;
}

const pendingDesignerDraftsKey = 'mf_ai_pending_designer_drafts';

function readPendingDesignerDrafts(): Record<string, DesignerDraftSaveReceipt> {
  try {
    const receipts = JSON.parse(sessionStorage.getItem(pendingDesignerDraftsKey) || '{}');
    return Object.fromEntries(Object.entries(receipts as Record<string, DesignerDraftSaveReceipt>).filter(([id, receipt]) =>
      /^[a-f0-9]{32}$/.test(id) && receipt?.draftId === id && receipt.continuationPending
      && Number.isInteger(receipt.formId) && receipt.formId > 0 && typeof receipt.conversationId === 'string' && receipt.conversationId));
  } catch { return {}; }
}

interface AiWorkbenchContextValue {
  designPreview?: { preview: DesignPreview; sessionId: string; messageId: string; runId?: string; returnTo: string };
  setDesignPreview: React.Dispatch<React.SetStateAction<AiWorkbenchContextValue['designPreview']>>;
  pageActions: BrowserPageAction[];
  enqueuePageAction: (action: BrowserPageAction) => void;
  registerComponentPageController: (code: string, controller: ComponentPageController) => () => void;
  getComponentPageController: (code: string) => ComponentPageController | undefined;
  componentPageContext?: { code: string; title: string };
  setComponentPageContext: (page?: { code: string; title: string }) => void;
  finishPageAction: (id: string) => void;
  registerPageController: (formId: number, controller: PageController, draftId?: string) => () => void;
  getPageController: (formId: number, draftId?: string) => PageController | undefined;
  controllerVersion: number;
  designerContext?: Record<string, unknown>;
  setDesignerContext: (state?: Record<string, unknown>) => void;
  designerDraftSaves: Record<string, DesignerDraftSaveReceipt>;
  recordDesignerDraftSave: (receipt: Omit<DesignerDraftSaveReceipt, 'continuationPending'>) => void;
  finishDesignerDraftContinuation: (draftId: string) => void;
  knowledgeContext?: AiKnowledgeContext;
  setKnowledgeContext: (context?: AiKnowledgeContext) => void;
}

const AiWorkbenchContext = createContext<AiWorkbenchContextValue | undefined>(undefined);

export function AiWorkbenchProvider({ children }: { children: ReactNode }) {
  const [designPreview, setDesignPreview] = useState<AiWorkbenchContextValue['designPreview']>();
  const [knowledgeContext, setKnowledgeContext] = useState<AiKnowledgeContext | undefined>();
  const [pageActions, setPageActions] = useState<BrowserPageAction[]>([]);
  const [componentPageContext, setComponentPageContext] = useState<{ code: string; title: string }>();
  const componentControllers = useRef(new Map<string, ComponentPageController>());
  const [controllerVersion, setControllerVersion] = useState(0);
  const [designerContext, setDesignerContext] = useState<Record<string, unknown>>();
  const [designerDraftSaves, setDesignerDraftSaves] = useState(readPendingDesignerDrafts);
  const designerDraftSavesRef = useRef(designerDraftSaves);
  const updateDesignerDraftSaves = useCallback((next: Record<string, DesignerDraftSaveReceipt>) => {
    designerDraftSavesRef.current = next;
    setDesignerDraftSaves(next);
    try {
      const pending = Object.values(next).filter(receipt => receipt.continuationPending);
      if (pending.length) sessionStorage.setItem(pendingDesignerDraftsKey, JSON.stringify(Object.fromEntries(pending.map(receipt => [receipt.draftId, receipt]))));
      else sessionStorage.removeItem(pendingDesignerDraftsKey);
    } catch { /* The in-memory receipt can still resume the current conversation. */ }
  }, []);
  const recordDesignerDraftSave = useCallback((receipt: Omit<DesignerDraftSaveReceipt, 'continuationPending'>) => {
    const current = designerDraftSavesRef.current;
    if (current[receipt.draftId]) return;
    updateDesignerDraftSaves({ ...current, [receipt.draftId]: { ...receipt, continuationPending: true } });
  }, [updateDesignerDraftSaves]);
  const finishDesignerDraftContinuation = useCallback((draftId: string) => {
    const current = designerDraftSavesRef.current;
    const receipt = current[draftId];
    if (!receipt?.continuationPending) return;
    updateDesignerDraftSaves({ ...current, [draftId]: { ...receipt, continuationPending: false } });
  }, [updateDesignerDraftSaves]);
  const controllers = useRef(new Map<number, { controller: PageController; draftId?: string }>());
  const enqueuePageAction = useCallback((action: BrowserPageAction) => {
    if (action.type === 'application_navigation') {
      const validName = (value: unknown) => typeof value === 'string' && value.trim().length > 0 && value.length <= 100;
      if (!action.id || (action.action === 'open_application' ? !validName(action.application)
        : action.action !== 'open_page' || !validName(action.page) || (action.application !== undefined && !validName(action.application)))) return;
      setPageActions(current => current.some(item => item.id === action.id) ? current : [...current, action]);
      return;
    }
    if (action.type === 'component_page') {
      if (!action.id || !action.page_code || !['inspect', 'apply'].includes(action.action)) return;
      setPageActions(current => current.some(item => item.id === action.id) ? current : [...current, action]);
      return;
    }
    // Only the confirmation buttons can invoke these local commands.
    if (action.action === 'confirm_draft' || action.action === 'confirm_layout_draft') return;
    if (action.type !== 'form_designer' || !Number.isInteger(action.form_id) || action.form_id < 0 || !action.id) return;
    if (action.form_id === 0 && (!action.draft_id || !/^[a-f0-9]{32}$/.test(action.draft_id))) return;
    if (action.action === 'draft_new' || action.action === 'open_draft') {
      if (action.form_id !== 0 || !Array.isArray(action.draft?.fields)) return;
      if (action.action === 'open_draft' && action.draft.fields.length !== 0) return;
    }
    setPageActions(current => current.some(item => item.id === action.id) ? current : [...current, action]);
  }, []);
  const finishPageAction = useCallback((id: string) => setPageActions(current => current.filter(action => action.id !== id)), []);
  const registerPageController = useCallback((formId: number, controller: PageController, draftId?: string) => {
    controllers.current.set(formId, { controller, draftId });
    setControllerVersion(version => version + 1);
    return () => {
      if (controllers.current.get(formId)?.controller === controller) { controllers.current.delete(formId); setControllerVersion(version => version + 1); }
    };
  }, []);
  const getPageController = useCallback((formId: number, draftId?: string) => {
    const registration = controllers.current.get(formId);
    return draftId === undefined || registration?.draftId === draftId ? registration?.controller : undefined;
  }, []);
  const registerComponentPageController = useCallback((code: string, controller: ComponentPageController) => {
    componentControllers.current.set(code, controller);
    return () => {
      if (componentControllers.current.get(code) === controller) componentControllers.current.delete(code);
    };
  }, []);
  const getComponentPageController = useCallback((code: string) => componentControllers.current.get(code), []);
  const value = useMemo(() => ({ designPreview, setDesignPreview, knowledgeContext, setKnowledgeContext, pageActions, enqueuePageAction, finishPageAction,
    registerPageController, getPageController, controllerVersion, designerContext, setDesignerContext,
    designerDraftSaves, recordDesignerDraftSave, finishDesignerDraftContinuation,
    componentPageContext, setComponentPageContext, registerComponentPageController, getComponentPageController }),
    [designPreview, knowledgeContext, pageActions, enqueuePageAction, finishPageAction, registerPageController, getPageController, controllerVersion, designerContext,
      designerDraftSaves, recordDesignerDraftSave, finishDesignerDraftContinuation,
      componentPageContext, registerComponentPageController, getComponentPageController]);
  return <AiWorkbenchContext.Provider value={value}>{children}</AiWorkbenchContext.Provider>;
}

export function useAiWorkbench() {
  const context = useContext(AiWorkbenchContext);
  if (!context) {
    throw new Error('useAiWorkbench must be used inside AiWorkbenchProvider');
  }
  return context;
}
