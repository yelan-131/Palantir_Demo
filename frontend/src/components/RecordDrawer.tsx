import { createContext, useContext, useState } from 'react';
import { Drawer, type DrawerProps } from 'antd';
import { useReducedMotion } from '@/hooks/useReducedMotion';

type RecordDrawerProps = Omit<DrawerProps, 'onClose' | 'afterOpenChange'> & {
  onRequestClose?: () => boolean;
  onClose: () => void;
};

// Drawers share React ancestry even when Ant mounts each panel in a separate portal.
const InsideRecordDrawer = createContext(false);
const recordPush = { distance: 24 };

/** Keep the selected record and heading visible until the drawer finishes sliding out. */
export default function RecordDrawer({ open, onRequestClose, onClose, closable, push = recordPush, rootClassName, ...props }: RecordDrawerProps) {
  const [closing, setClosing] = useState(false);
  const nested = useContext(InsideRecordDrawer);
  const reduced = useReducedMotion();
  return <InsideRecordDrawer.Provider value>
    <Drawer
      push={reduced ? false : push}
      {...props}
      rootClassName={['mf-record-drawer', nested && 'mf-record-drawer-nested', rootClassName].filter(Boolean).join(' ')}
      open={open && !closing}
      closable={closable === false ? false : { placement: 'end', ...(typeof closable === 'object' ? closable : {}) }}
      onClose={() => {
        if (closing || onRequestClose?.() === false) return;
        setClosing(true);
      }}
      afterOpenChange={visible => {
        if (!visible && closing) {
          setClosing(false);
          onClose();
        }
      }}
    />
  </InsideRecordDrawer.Provider>;
}
