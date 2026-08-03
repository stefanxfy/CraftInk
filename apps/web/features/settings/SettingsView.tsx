'use client';

import { Card, List, Typography } from 'antd';

const { Title, Text } = Typography;

const SECTIONS = [
  { key: 'llm', label: 'LLM 服务商', href: '/settings/llm', desc: 'minmax / GLM / 自定义 OpenAI 兼容服务商。' },
  { key: 'web-search', label: '联网搜索服务商', href: '/settings/web-search', desc: '博查 Bocha / Tavily 等联网检索服务商,支持优先级故障转移。' },
  { key: 'prompts', label: '提示词配置', href: '/settings/prompts', desc: '当前阶段:文风抽取 + 撰稿/评审/改写 角色身份 + 反思自评维度 + Markdown 段落描述。' },
  { key: 'storage', label: '对象存储', href: '/settings/storage', desc: 'MinIO / S3 兼容存储 (Phase 10)。' },
  { key: 'security', label: 'API Key 加解密', href: '/settings/security', desc: 'AES-GCM KEK 轮转 (Phase 8)。' },
  { key: 'platform-accounts', label: '平台账号', href: '/settings/platform-accounts', desc: '微信公众号 AppID / AppSecret, 加密存储。' },
  { key: 'image-styles', label: '文生图风格', href: '/settings/image-styles', desc: '文生图提示词模板(封面图/正文图),完整 prompt 复用。' },
];

export function SettingsView() {
  return (
    <div>
      <Title level={3}>设置</Title>
      <Text type="secondary">系统层面的配置项。其他阶段的设置面板随对应阶段上线。</Text>
      <Card style={{ marginTop: 16 }}>
        <List
          dataSource={SECTIONS}
          renderItem={(item) => (
            <List.Item>
              <List.Item.Meta
                title={item.label}
                description={item.desc}
              />
              <a href={item.href}>打开 →</a>
            </List.Item>
          )}
        />
      </Card>
    </div>
  );
}
