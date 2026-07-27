'use client';

import {
  App as AntApp,
  Button,
  Card,
  Descriptions,
  Empty,
  Form,
  Input,
  Skeleton,
  Space,
  Typography,
} from 'antd';
import { useRouter } from 'next/navigation';

import { useStyleDetail, useUpdateStyle } from '../../lib/api/hooks';

const { Title } = Typography;
const { TextArea } = Input;

interface Props {
  styleId: string;
}

/**
 * StyleDetailView (US2). A single editable form: name + description. Saving
 * PATCHes /v1/styles/{id} and the new description takes effect immediately
 * for every task that references this style — there is no version chain, so
 * this is the one and only place a style's writing profile is defined.
 */
export function StyleDetailView({ styleId }: Props) {
  const router = useRouter();
  const { message } = AntApp.useApp();
  const detail = useStyleDetail(styleId);
  const updateStyle = useUpdateStyle(styleId);

  const [editForm] = Form.useForm<{ name: string; description: string }>();

  if (detail.isLoading) return <Skeleton active paragraph={{ rows: 8 }} />;
  if (detail.isError || !detail.data) {
    return (
      <Empty description={`无法加载风格 ${styleId}`}>
        <Button onClick={() => router.push('/styles')}>返回列表</Button>
      </Empty>
    );
  }

  const style = detail.data;

  const handleSave = async (values: { name: string; description: string }) => {
    try {
      await updateStyle.mutateAsync({
        name: values.name,
        description: values.description,
      });
      void message.success('已保存，对新任务立即生效');
    } catch (err) {
      void message.error(`保存失败：${err instanceof Error ? err.message : ''}`);
    }
  };

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Button onClick={() => router.push('/styles')}>← 返回列表</Button>
        <Title level={3} style={{ margin: 0 }}>
          {style.name}
        </Title>
      </Space>

      <Card>
        <Descriptions size="small" column={2} style={{ marginBottom: 16 }}>
          <Descriptions.Item label="风格 ID">{style.id}</Descriptions.Item>
          <Descriptions.Item label="创建时间">
            {new Date(style.created_at).toLocaleString()}
          </Descriptions.Item>
          <Descriptions.Item label="更新时间">
            {new Date(style.updated_at).toLocaleString()}
          </Descriptions.Item>
        </Descriptions>
        <Form
          form={editForm}
          layout="vertical"
          initialValues={{ name: style.name, description: style.description }}
          onFinish={handleSave}
        >
          <Form.Item
            name="name"
            label="名称"
            rules={[{ required: true, min: 1, max: 120 }]}
          >
            <Input />
          </Form.Item>
          <Form.Item
            name="description"
            label="写作风格描述"
            rules={[{ max: 10_000 }]}
            extra="修改后对所有引用此风格的新任务立即生效。"
          >
            <TextArea rows={10} />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={updateStyle.isPending}>
              保存修改
            </Button>
          </Form.Item>
        </Form>
      </Card>
    </div>
  );
}
