import { Button, Drawer, Space } from 'antd';
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { useDiscardChanges } from '@/hooks/useDiscardChanges';
import { useEditorExit } from '@/hooks/useEditorExit';

interface ShortFormProps {
  title: string;
  open: boolean;
  dirty: boolean;
  /** Opt out when the parent already owns the route blocker. */
  guardNavigation?: boolean;
  busy?: boolean;
  disabled?: boolean;
  submitText?: string;
  onClose: () => void;
  afterClose?: () => void;
  onSubmit: () => void;
  children: ReactNode;
}

export default function ShortFormDrawer(props: ShortFormProps) {
  // Only the visible drawer should register a router blocker. Retain its children through exit.
  const [mounted, setMounted] = useState(props.open);
  useLayoutEffect(() => { if (props.open) setMounted(true); }, [props.open]);
  if (!mounted && !props.open) return null;
  const Guarded = props.guardNavigation === false ? LocalDrawer : RoutedDrawer;
  return <Guarded {...props} afterClose={() => {
    if (props.open) return;
    setMounted(false);
    props.afterClose?.();
  }} />;
}

function RoutedDrawer(props: ShortFormProps) {
  const guard = useEditorExit({ open: props.open, dirty: props.dirty, busy: !!props.busy,
    onDiscard: props.onClose, onLeave: props.onClose, changesRecord: () => true });
  return <DrawerBody {...props} guard={guard} />;
}

function LocalDrawer(props: ShortFormProps) {
  const guard = useDiscardChanges({ open: props.open, dirty: props.dirty, busy: !!props.busy, onDiscard: props.onClose });
  return <DrawerBody {...props} guard={guard} />;
}

function DrawerBody({ title, open, busy = false, disabled, submitText = '保存', afterClose, onSubmit, children,
  guard: { requestClose, confirming, discardDialog } }: ShortFormProps & { guard: ReturnType<typeof useDiscardChanges> }) {
  const body = useRef<HTMLDivElement>(null);
  return <>
    <Drawer open={open} title={title} width="min(520px, 100vw)" rootClassName="mf-record-drawer"
      destroyOnHidden closable={busy ? false : { placement: 'end' }}
      keyboard={!busy && !confirming} maskClosable={!busy && !confirming} onClose={requestClose}
      afterOpenChange={visible => {
        if (!visible) { afterClose?.(); return; }
        if (confirming || !body.current || body.current.contains(document.activeElement) || window.matchMedia('(pointer: coarse)').matches) return;
        body.current.querySelector<HTMLElement>('input:not(:disabled, [readonly], [type=hidden]), textarea:not(:disabled, [readonly])')
          ?.focus({ preventScroll: true });
      }}
      footer={<Space>
        <Button disabled={busy} onClick={requestClose}>取消</Button>
        <Button type="primary" loading={busy} disabled={disabled || confirming} onClick={onSubmit}>{submitText}</Button>
      </Space>}
    >
      <div ref={body}>{children}</div>
    </Drawer>
    {discardDialog}
  </>;
}
