import type { ReactNode } from 'react';

import { QueryProvider } from './providers/QueryProvider';
import { AppThemeProvider } from './providers/ThemeProvider';
import { ToastProvider } from './providers/ToastProvider';
import './globals.css';

export const metadata = {
  title: '墨匠 · CraftInk',
  description: 'An AI-powered article creation studio.',
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <body suppressHydrationWarning>
        <AppThemeProvider>
          <QueryProvider>
            <ToastProvider>{children}</ToastProvider>
          </QueryProvider>
        </AppThemeProvider>
      </body>
    </html>
  );
}
