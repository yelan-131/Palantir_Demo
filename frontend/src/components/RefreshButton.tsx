import { useEffect, useState } from 'react';
import { Button, Tooltip, type ButtonProps } from 'antd';
import { CheckOutlined, ReloadOutlined } from './Icon/ant';

interface RefreshButtonProps extends Pick<ButtonProps, 'disabled' | 'type' | 'className' | 'size' | 'aria-label'> {
  busy: boolean;
  iconOnly?: boolean;
  /** Only the request that applied fresh data should resolve true. */
  onRefresh: () => Promise<boolean | void>;
}

export default function RefreshButton({
  busy, onRefresh, iconOnly, className = '', disabled, 'aria-label': label = '刷新', ...rest
}: RefreshButtonProps) {
  const [complete, setComplete] = useState(false);
  useEffect(() => {
    if (busy) setComplete(false);
    if (!complete || busy) return;
    const timer = window.setTimeout(() => setComplete(false), 1400);
    return () => window.clearTimeout(timer);
  }, [busy, complete]);

  const done = complete && !busy;
  const status = busy ? '正在刷新' : done ? '已刷新' : '';
  const button = <Button
    {...rest}
    className={`mf-refresh-control ${className}`}
    disabled={disabled}
    aria-label={label}
    aria-busy={busy}
    aria-disabled={busy || disabled}
    data-refreshing={busy}
    data-refreshed={done}
    icon={done ? <CheckOutlined /> : <ReloadOutlined />}
    onClick={async () => {
      if (busy || disabled) return;
      setComplete(false);
      if (await onRefresh()) setComplete(true);
    }}
  >{iconOnly ? undefined : '刷新'}</Button>;
  return <>
    {iconOnly ? <Tooltip title={status || label}>{button}</Tooltip> : button}
    <span role="status" className="mf-refresh-announcement">{status}</span>
  </>;
}
