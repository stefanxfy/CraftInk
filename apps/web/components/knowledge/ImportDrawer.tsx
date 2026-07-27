'use client';

import {
  Alert,
  Button,
  Checkbox,
  Drawer,
  Form,
  Input,
  Segmented,
  Select,
  Space,
  Typography,
  Upload,
  message,
} from 'antd';
import { useRouter } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';

import { ApiError } from '../../lib/api/client';
import {
  useImportMarkdown,
  useImportProject,
  useImportWeb,
} from '../../lib/api/hooks';
import type { DirectoryDto, ImportProjectInput } from '../../types';

const { TextArea } = Input;
const { Text } = Typography;

type Mode = 'markdown' | 'web' | 'project';

// 5MB on the server (apps/api/app/core/settings.py: markdown_max_bytes).
// Cap the upload at the same number so the user gets immediate
// feedback instead of a 413 round-trip.
const MARKDOWN_MAX_BYTES = 5 * 1024 * 1024;

/** Strip the trailing extension from a filename so the auto-filled
 *  "name" field reads nicely ("agent-notes.md" → "agent-notes"). */
function stripMarkdownExtension(filename: string): string {
  return filename.replace(/\.(md|markdown|txt)$/i, '');
}

interface ImportDrawerProps {
  open: boolean;
  onClose: () => void;
  directories: DirectoryDto[];
}

export function ImportDrawer({ open, onClose, directories }: ImportDrawerProps) {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>('markdown');
  const [error, setError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  // Track whether the markdown form's "name" / "markdown" fields were
  // auto-filled by a file upload, so we don't clobber the user's
  // typing when they upload a second file but DO overwrite when they
  // switch tabs / close the drawer.
  const [mdAutoFilled, setMdAutoFilled] = useState(false);
  // Ref so the async file-reader closure can call Form methods
  // without re-creating the reader on every render.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const mdFormRef = useRef<any>(null);

  const importMd = useImportMarkdown();
  const importWeb = useImportWeb();
  const importProject = useImportProject();

  const [mdForm] = Form.useForm<{ name: string; directory_id?: string; tags: string[]; markdown: string }>();
  mdFormRef.current = mdForm;
  const [webForm] = Form.useForm<{
    name: string;
    directory_id?: string;
    tags: string[];
    source_url: string;
    allow_private_network: boolean;
  }>();
  const [projectForm] = Form.useForm<{ name: string; directory_id?: string; tags: string[] }>();

  function reset() {
    setError(null);
    setFile(null);
    setMdAutoFilled(false);
    mdForm.resetFields();
    webForm.resetFields();
    projectForm.resetFields();
  }

  function handleClose() {
    reset();
    onClose();
  }

  // When the user toggles between tabs, clear the markdown-side
  // file picker so a half-typed Web form can't accidentally submit
  // the previous markdown file's contents.
  useEffect(() => {
    if (mode !== 'markdown') {
      setFile(null);
      setMdAutoFilled(false);
    }
  }, [mode]);

  /** Read a .md / .markdown / .txt file and autofill the form. */
  async function readMarkdownFile(f: File) {
    if (f.size > MARKDOWN_MAX_BYTES) {
      message.error(
        `文件超过 ${MARKDOWN_MAX_BYTES / 1024 / 1024}MB 上限,请精简内容或拆分后重试`,
      );
      return;
    }
    try {
      const text = await f.text();
      // Only auto-fill the "name" field if the user hasn't typed
      // their own name yet — otherwise we'd clobber real input.
      const current = mdFormRef.current?.getFieldsValue() ?? {};
      const patch: Partial<{ name: string; markdown: string }> = {
        markdown: text,
      };
      if (!current.name || mdAutoFilled) {
        patch.name = stripMarkdownExtension(f.name);
      }
      mdFormRef.current?.setFieldsValue(patch);
      setMdAutoFilled(true);
      message.success(`已载入 ${f.name}（${(f.size / 1024).toFixed(1)} KB）`);
    } catch (e) {
      message.error(`读取文件失败: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  function navigateToMaterial(id: string) {
    handleClose();
    router.push(`/knowledge/${id}`);
  }

  async function onMarkdownSubmit(values: { name: string; directory_id?: string; tags?: string[]; markdown: string }) {
    setError(null);
    try {
      const m = await importMd.mutateAsync({
        name: values.name,
        directory_id: values.directory_id ?? null,
        tags: values.tags ?? [],
        markdown: values.markdown,
      });
      message.success('已提交导入任务,导入完成后会自动跳转。');
      navigateToMaterial(m.id);
    } catch (err) {
      setError(err instanceof ApiError ? `${err.code}: ${err.message}` : String(err));
    }
  }

  async function onWebSubmit(values: {
    name: string;
    directory_id?: string;
    tags?: string[];
    source_url: string;
    allow_private_network?: boolean;
  }) {
    setError(null);
    try {
      const m = await importWeb.mutateAsync({
        name: values.name,
        directory_id: values.directory_id ?? null,
        tags: values.tags ?? [],
        source_url: values.source_url,
        allow_private_network: values.allow_private_network ?? false,
      });
      message.success('已提交导入任务,导入完成后会自动跳转。');
      navigateToMaterial(m.id);
    } catch (err) {
      setError(err instanceof ApiError ? `${err.code}: ${err.message}` : String(err));
    }
  }

  async function onProjectSubmit(values: { name: string; directory_id?: string; tags?: string[] }) {
    setError(null);
    if (!file) {
      setError('请先上传 .zip 文件。');
      return;
    }
    const input: ImportProjectInput = {
      name: values.name,
      directory_id: values.directory_id ?? null,
      tags: values.tags ?? [],
      file,
    };
    try {
      const m = await importProject.mutateAsync(input);
      message.success('已提交导入任务,导入完成后会自动跳转。');
      navigateToMaterial(m.id);
    } catch (err) {
      setError(err instanceof ApiError ? `${err.code}: ${err.message}` : String(err));
    }
  }

  const pending = importMd.isPending || importWeb.isPending || importProject.isPending;

  return (
    <Drawer
      title="导入素材"
      placement="right"
      width={520}
      open={open}
      onClose={handleClose}
      destroyOnHidden
      extra={
        <Segmented<Mode>
          options={[
            { label: 'Markdown', value: 'markdown' },
            { label: 'Web', value: 'web' },
            { label: '项目 ZIP', value: 'project' },
          ]}
          value={mode}
          onChange={(v) => {
            setMode(v as Mode);
            setError(null);
          }}
        />
      }
    >
      {error && (
        <Alert
          type="error"
          showIcon
          closable
          message="导入失败"
          description={error}
          style={{ marginBottom: 16 }}
          onClose={() => setError(null)}
        />
      )}

      {mode === 'markdown' && (
        <Form
          form={mdForm}
          layout="vertical"
          onFinish={onMarkdownSubmit}
          initialValues={{ tags: [] }}
          disabled={pending}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请填写素材名称' }]}>
            <Input placeholder="如：产品笔记" />
          </Form.Item>
          <Form.Item label="目录" name="directory_id">
            <Select
              allowClear
              placeholder="选择目录"
              options={directories.map((d) => ({ label: d.path || d.name, value: d.id }))}
            />
          </Form.Item>
          <Form.Item label="标签" name="tags">
            <Select mode="tags" placeholder="按回车确认" />
          </Form.Item>
          <Form.Item label="从文件导入" extra="支持 .md / .markdown / .txt · 最大 5 MB · 文件名会自动填到「名称」、文件内容会自动填到下方 Markdown 内容框（仍可继续编辑）">
            <Upload.Dragger
              multiple={false}
              showUploadList={false}
              accept=".md,.markdown,.txt,text/markdown,text/plain"
              beforeUpload={(f) => {
                const lower = f.name.toLowerCase();
                if (
                  !lower.endsWith('.md') &&
                  !lower.endsWith('.markdown') &&
                  !lower.endsWith('.txt')
                ) {
                  message.error('只接受 .md / .markdown / .txt 文件');
                  return Upload.LIST_IGNORE;
                }
                setFile(f);
                void readMarkdownFile(f);
                return false; // prevent automatic upload — content is sent via the form
              }}
              onRemove={() => {
                setFile(null);
                setMdAutoFilled(false);
                return true;
              }}
              fileList={file ? [{ uid: 'md-1', name: file.name, status: 'done' }] : []}
            >
              <p className="ant-upload-text">点击或拖拽 Markdown / 文本文件到此处</p>
              <p className="ant-upload-hint">
                解析后的内容会填入下方「Markdown 内容」框,你可以继续手写修改。
              </p>
            </Upload.Dragger>
          </Form.Item>
          <Form.Item
            label="Markdown 内容"
            name="markdown"
            rules={[{ required: true, message: '请填写 Markdown 内容' }]}
            extra={
              mdAutoFilled
                ? '已从文件载入,你可以继续编辑后再提交。'
                : undefined
            }
          >
            <TextArea
              autoSize={{ minRows: 10, maxRows: 20 }}
              placeholder="# 标题&#10;&#10;正文..."
            />
          </Form.Item>
          <Form.Item>
            <Space>
              <Button type="primary" htmlType="submit" loading={importMd.isPending}>
                提交导入
              </Button>
              <Button onClick={handleClose}>取消</Button>
            </Space>
          </Form.Item>
        </Form>
      )}

      {mode === 'web' && (
        <Form
          form={webForm}
          layout="vertical"
          onFinish={onWebSubmit}
          initialValues={{ tags: [], allow_private_network: false }}
          disabled={pending}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请填写素材名称' }]}>
            <Input placeholder="如：参考文章" />
          </Form.Item>
          <Form.Item label="目录" name="directory_id">
            <Select
              allowClear
              placeholder="选择目录"
              options={directories.map((d) => ({ label: d.path || d.name, value: d.id }))}
            />
          </Form.Item>
          <Form.Item label="标签" name="tags">
            <Select mode="tags" placeholder="按回车确认" />
          </Form.Item>
          <Form.Item
            label="来源 URL"
            name="source_url"
            rules={[
              { required: true, message: '请填写 URL' },
              { type: 'url', message: 'URL 格式不正确' },
            ]}
          >
            <Input placeholder="https://example.com/article" />
          </Form.Item>
          <Form.Item name="allow_private_network" valuePropName="checked">
            <Checkbox>允许内网地址（仅在明确知悉风险时勾选）</Checkbox>
          </Form.Item>
          <Text type="secondary" style={{ display: 'block', marginBottom: 12 }}>
            内网 URL（如 127.0.0.1 / 192.168.x.x）默认会被拒绝,防止 SSRF 风险。
          </Text>
          <Form.Item>
            <Space>
              <Button type="primary" htmlType="submit" loading={importWeb.isPending}>
                提交导入
              </Button>
              <Button onClick={handleClose}>取消</Button>
            </Space>
          </Form.Item>
        </Form>
      )}

      {mode === 'project' && (
        <Form
          form={projectForm}
          layout="vertical"
          onFinish={onProjectSubmit}
          initialValues={{ tags: [] }}
          disabled={pending}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请填写素材名称' }]}>
            <Input placeholder="如：开源项目文档" />
          </Form.Item>
          <Form.Item label="目录" name="directory_id">
            <Select
              allowClear
              placeholder="选择目录"
              options={directories.map((d) => ({ label: d.path || d.name, value: d.id }))}
            />
          </Form.Item>
          <Form.Item label="标签" name="tags">
            <Select mode="tags" placeholder="按回车确认" />
          </Form.Item>
          <Form.Item label="项目 ZIP" required>
            <Upload.Dragger
              multiple={false}
              beforeUpload={(f) => {
                if (!f.name.toLowerCase().endsWith('.zip')) {
                  message.error('只接受 .zip 文件');
                  return Upload.LIST_IGNORE;
                }
                setFile(f);
                return false; // prevent automatic upload
              }}
              fileList={file ? [{ uid: '1', name: file.name, status: 'done' }] : []}
              onRemove={() => setFile(null)}
              accept=".zip"
            >
              <p className="ant-upload-text">点击或拖拽 .zip 到此处</p>
              <p className="ant-upload-hint">单文件不超过 100MB,会自动剔除 node_modules / .git 等构建产物</p>
            </Upload.Dragger>
          </Form.Item>
          <Form.Item>
            <Space>
              <Button type="primary" htmlType="submit" loading={importProject.isPending}>
                提交导入
              </Button>
              <Button onClick={handleClose}>取消</Button>
            </Space>
          </Form.Item>
        </Form>
      )}
    </Drawer>
  );
}
