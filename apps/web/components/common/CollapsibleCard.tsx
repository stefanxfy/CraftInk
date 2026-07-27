'use client';

import { CaretDownOutlined, CaretRightOutlined } from '@ant-design/icons';
import type { CardProps } from 'antd';
import { Card } from 'antd';
import { useState, type ReactNode } from 'react';

export interface CollapsibleCardProps extends Omit<CardProps, 'title'> {
  /** Title rendered next to the collapse caret. */
  title: ReactNode;
  /** Initial expanded state. Defaults to `true` (open). */
  defaultOpen?: boolean;
}

/**
 * A Card whose body folds away when the title row is clicked. The caret
 * (▸ collapsed / ▾ expanded) sits in the title; everything else (size,
 * style, extra, loading, …) passes through to the underlying antd Card, so
 * this drops in wherever a plain `<Card title=… />` was used.
 *
 * On TaskDetailView six stacked panels share one scroll column — stage
 * timeline (LLM thoughts), token usage, latest article, reflection, diff,
 * run history. Several grow tall and force a lot of scrolling before the
 * next panel comes into view. Default-open + click-to-fold lets the reader
 * hide the panels they are not looking at without changing the layout.
 */
export function CollapsibleCard({
  title,
  defaultOpen = true,
  children,
  extra,
  ...rest
}: CollapsibleCardProps) {
  const [open, setOpen] = useState(defaultOpen);

  const header = (
    <span
      role="button"
      tabIndex={0}
      aria-expanded={open}
      onClick={() => setOpen((o) => !o)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          setOpen((o) => !o);
        }
      }}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        cursor: 'pointer',
        userSelect: 'none',
      }}
    >
      {open ? <CaretDownOutlined /> : <CaretRightOutlined />}
      <span>{title}</span>
    </span>
  );

  return (
    <Card title={header} extra={extra} {...rest}>
      {open ? children : null}
    </Card>
  );
}
