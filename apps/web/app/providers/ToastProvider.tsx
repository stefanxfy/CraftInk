'use client';

import { App as AntApp } from 'antd';
import type { ReactNode } from 'react';

/**
 * AntD notification/message context provider. Place anywhere inside
 * <ConfigProvider> so we can use `App.useApp()` to call message/modal API.
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  return <AntApp>{children}</AntApp>;
}
