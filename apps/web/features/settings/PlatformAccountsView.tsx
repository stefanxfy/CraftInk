'use client';

/** 平台账号设置 (微信公众号 AppID / AppSecret, 加密存储). design §7.5. */
import { Alert, Button, Card, Form, Input, Space, message } from 'antd';
import { useEffect } from 'react';

import { usePlatformCredentials, useSavePlatformCredential } from '../../lib/api/hooks';

export function PlatformAccountsView() {
  const creds = usePlatformCredentials();
  const saveMut = useSavePlatformCredential();
  const [form] = Form.useForm<{ appId: string; appSecret?: string }>();

  const wechat = (creds.data ?? []).find((c) => c.platform === 'wechat');

  useEffect(() => {
    if (wechat) form.setFieldValue('appId', wechat.app_id);
  }, [wechat, form]);

  const onSave = (vals: { appId: string; appSecret?: string }) => {
    if (!wechat && !vals.appSecret) {
      message.error('首次配置需填写 AppSecret');
      return;
    }
    saveMut.mutate(
      {
        credentialId: wechat?.id,
        platform: 'wechat',
        appId: vals.appId,
        appSecret: vals.appSecret || undefined,
      },
      {
        onSuccess: () => {
          message.success('已保存 (AppSecret 加密存储)');
          form.setFieldValue('appSecret', '');
        },
        onError: (e) => message.error(e instanceof Error ? e.message : '保存失败'),
      },
    );
  };

  return (
    <Card title="微信公众号" size="small">
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Alert
          type="info"
          showIcon
          message="AppID / AppSecret 从微信公众号后台 (开发 → 基本配置) 获取。AppSecret 加密存储, 仅用于换取 access_token 发布草稿。"
        />
        <Alert
          type="warning"
          showIcon
          message="还需在公众号后台「基本配置 → IP 白名单」加入本机公网 IP, 否则换 token 报 40164。"
        />
        <Form form={form} layout="vertical" onFinish={onSave} style={{ maxWidth: 480 }}>
          <Form.Item label="AppID" name="appId" rules={[{ required: true, message: '请填 AppID' }]}>
            <Input placeholder="wx..." />
          </Form.Item>
          <Form.Item
            label="AppSecret"
            name="appSecret"
            extra={
              wechat
                ? `已配置 (${wechat.app_secret_masked}), 留空则不改; 填写则覆盖`
                : '首次配置必填'
            }
          >
            <Input.Password placeholder={wechat ? '留空不改; 填写则覆盖' : 'AppSecret'} />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={saveMut.isPending}>
            保存
          </Button>
        </Form>
      </Space>
    </Card>
  );
}
