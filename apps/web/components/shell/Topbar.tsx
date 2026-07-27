'use client';

import { Flex, Space, Typography } from 'antd';
import { useUiStore } from '../../stores';

const { Text } = Typography;

export function Topbar() {
  const active = useUiStore((s) => s.activeModule);
  return (
    <Flex
      align="middle"
      justify="space-between"
      style={{
        height: '100%',
        padding: '0 24px',
        borderBottom: '1px solid var(--color-line)',
        background: 'var(--color-paper)',
      }}
    >
      <Space size={12}>
        <Text strong style={{ fontFamily: 'var(--font-display)', fontSize: 18, letterSpacing: '0.08em' }}>
          墨匠 · CraftInk
        </Text>
        <Text type="secondary" style={{ fontSize: 12 }}>
          当前模块 ｜ {active.toUpperCase()}
        </Text>
      </Space>
      <Space size={16}>
        <Text type="secondary" style={{ fontSize: 12 }}>
          本地开发模式 · single-user MVP
        </Text>
      </Space>
    </Flex>
  );
}
