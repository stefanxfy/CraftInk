'use client';

import { Layout } from 'antd';
import type { ReactNode } from 'react';
import { useEffect } from 'react';

import { useAuthStore } from '../../stores/auth';
import { ConnectionBanner } from '../feedback/ConnectionBanner';
import { Sidebar } from './Sidebar';
import { Topbar } from './Topbar';

const { Header, Sider, Content } = Layout;

export function AppShell({ children }: { children: ReactNode }) {
  // Proactively fetch a short-lived WS token on workspace mount so the first
  // detail page can open its socket without a blocking round-trip. The auth
  // store coalesces concurrent callers + caches in localStorage.
  const ensureWsToken = useAuthStore((s) => s.ensureWsToken);
  useEffect(() => {
    void ensureWsToken();
  }, [ensureWsToken]);

  return (
    <Layout className="app-shell" hasSider={false}>
      <Header className="app-shell__topbar" style={{ padding: 0, lineHeight: '56px', height: 56 }}>
        <Topbar />
      </Header>
      {/* ConnectionBanner sits flush under the header so a dropped socket is
          visible on every workspace page, not just the detail view (FR-027). */}
      <ConnectionBanner />
      <Layout>
        <Sider className="app-shell__sidebar" width={232} theme="light">
          <Sidebar />
        </Sider>
        <Content className="app-shell__main">{children}</Content>
      </Layout>
    </Layout>
  );
}
