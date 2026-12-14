import { useEffect, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { getPlatformForm, type PlatformForm } from '@/services/api';
import { recordFormPresentation } from '@/utils/recordFormPresentation';
import type { RecordEditSource } from '@/utils/recordEdit';
import { mapPlatformField, publishedFormLayout, type FieldDef, type PublishedFormLayout } from './RecordFormFields';

type Source = { formId: number };
type Schema = { fields: FieldDef[]; view: PublishedFormLayout; error?: never }
  | { fields?: never; view?: never; error: string };

// The caller's memoized source identifies a single record or workflow, including account scope.
// Fetch layout only. The caller owns the authorized values for that specific submission.
export function useRecordFormSchema(source?: Source) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ source: Source; attempt: number; schema: Schema }>();
  useRequestEffect(() => {
    if (!source) {
      setResult(undefined);
      return;
    }
    let active = true;
    getPlatformForm(source.formId, { schema: 'published', scope: 'edit' }).then(response => {
      if (!active) return;
      const form: PlatformForm = response.data?.data ?? response.data;
      if (!Array.isArray(form?.fields) || form.id !== source.formId) throw new Error('详情字段配置加载失败');
      setResult({ source, attempt, schema: {
        view: publishedFormLayout(form.config),
        fields: form.fields.filter(field => !field.archived && form.runtime_field_permissions?.[field.field_name]?.visible !== false)
          .map(mapPlatformField),
      } });
    }).catch(() => {
      if (active) setResult({ source, attempt, schema: { error: '详情字段配置加载失败' } });
    });
    return () => { active = false; };
  }, [source, attempt]);
  return {
    schema: result && result.source === source && result.attempt === attempt ? result.schema : undefined,
    retry: () => setAttempt(value => value + 1),
  };
}

export function recordDetailWidth(fields?: FieldDef[], view?: PublishedFormLayout, states?: RecordEditSource['field_states']) {
  return view && recordFormPresentation(fields ?? [], view.layout, states) === 'modal' ? 720 : 560;
}

// Avoid opening narrow and resizing as soon as a complex layout arrives.
// A slow request still shows a loader, and a retry keeps the same drawer mounted.
export function useRecordDrawerReady(requested: boolean, ready: boolean) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!requested || ready) {
      setShown(requested);
      return;
    }
    const timer = window.setTimeout(() => setShown(true), 150);
    return () => window.clearTimeout(timer);
  }, [requested, ready]);
  return requested && (shown || ready);
}
