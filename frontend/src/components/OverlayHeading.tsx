import type { LucideIcon } from 'lucide-react';
import { Icon } from './Icon';

interface OverlayHeadingProps {
  icon: LucideIcon;
  title: string;
  context?: string;
}

/** The task stays prominent while the second line identifies its business context. */
export default function OverlayHeading({ icon, title, context }: OverlayHeadingProps) {
  return <div className="mf-overlay-heading">
    <span className="mf-overlay-symbol"><Icon icon={icon} size={20} /></span>
    <div>
      <strong title={title}>{title}</strong>
      {context && context !== title && <span title={context}>{context}</span>}
    </div>
  </div>;
}
