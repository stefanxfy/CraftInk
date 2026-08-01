'use client';

/**
 * 「最新正文」卡片的「编辑」入口(整篇 markdown textarea)。
 *
 * 设计:
 *  - 整篇编辑,不引入 per-paragraph 复杂度;切分规则与后端严格对称
 *    (apps/api/app/adapters/http/routes/articles.py::_split_markdown_paragraphs),
 *    避免「前端切 4 段 → 后端存 3 段」的隐性漂移。
 *  - 编辑窗口:仅 task.status ∈ {WAITING_REVIEW, COMPLETED}。运行/反思/返工
 *    期间按钮 disabled 并带 tooltip(避免被 langgraph checkpoint 覆盖)。
 *  - 段落数减少必须二次确认:Alert+Checkbox,只有勾选才能保存。
 *  - 保存失败回填后端 message(包 409/422),不静默吞错。
 */
import { EditOutlined } from '@ant-design/icons';
import { App as AntApp, Alert, Button, Checkbox, Input, Modal, Space, Tooltip, Typography } from 'antd';
import { useCallback, useMemo, useState } from 'react';

import { useUpdateArticleBody } from '../../lib/api/hooks';
import type { ParagraphDto, TaskStatus } from '../../types';

const { Text } = Typography;

export interface EditArticleBodyButtonProps {
  versionId: string;
  /** 任务状态,用于控制编辑窗口(RUNNING/REFLECTING/REWORKING 期间禁用)。 */
  taskStatus: TaskStatus | null | undefined;
  /** 当前 paragraphs,打开 Modal 时预填到 textarea;关闭时清空。 */
  paragraphs: ParagraphDto[] | undefined;
}

const EDITABLE_STATUSES: ReadonlySet<TaskStatus> = new Set(['WAITING_REVIEW', 'COMPLETED']);

/**
 * 段落数组 → 单段 markdown。纯 \n\n 拼接 + strip,绝不可注入 Cherry
 * 渲染用的 anchor / heading id(那些是渲染层细节,源码 markdown 不应
 * 包含)。后端切分函数 _split_markdown_paragraphs 是它的逆运算。
 */
function paragraphsToMarkdown(paragraphs: ParagraphDto[]): string {
  return paragraphs.map((p) => p.content_md.trim()).join('\n\n');
}

/**
 * 前端切分:与后端 _split_markdown_paragraphs 完全一致
 * (\n{2,} 切 → strip → 过滤空段)。用于「段数减少警告」和「空文本阻止保存」,
 * 但切分本身以后端为准(前端只是预校验)。
 */
function splitMarkdownPreview(contentMd: string): string[] {
  return contentMd
    .split(/\n{2,}/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

export function EditArticleBodyButton({
  versionId,
  taskStatus,
  paragraphs,
}: EditArticleBodyButtonProps) {
  const { message } = AntApp.useApp();
  const update = useUpdateArticleBody(versionId);

  const [open, setOpen] = useState(false);
  const [text, setText] = useState('');
  const [ackChecked, setAckChecked] = useState(false);

  const editable = taskStatus != null && EDITABLE_STATUSES.has(taskStatus);
  const oldCount = paragraphs?.length ?? 0;

  // 切分预览:每次 text 变化算一次;新段数用于判断「是否需要 ack」和「是否空」。
  const newSegments = useMemo(() => splitMarkdownPreview(text), [text]);
  const newCount = newSegments.length;
  const isLoss = newCount < oldCount;
  const isEmpty = text.trim().length > 0 && newCount === 0;
  // 空字符串本身被 Modal 阻挡(按钮 disable);这里只挡「非空但 strip 后全空」。

  const handleOpen = useCallback(() => {
    setText(paragraphsToMarkdown(paragraphs ?? []));
    setAckChecked(false);
    setOpen(true);
  }, [paragraphs]);

  const handleCancel = () => {
    setOpen(false);
    setAckChecked(false);
  };

  const handleOk = async () => {
    if (isEmpty) {
      void message.error('切分后没有可用段落,请保留至少一段非空内容');
      return;
    }
    if (isLoss && !ackChecked) {
      // 二次确认拦截:用户必须勾选 Alert 里的「我已知晓」才能继续。
      void message.warning('段落数减少,请勾选「我已知晓」后重试');
      return;
    }
    try {
      await update.mutateAsync({
        content_md: text,
        acknowledge_loss: isLoss,
      });
      void message.success(`已保存,共 ${newCount} 段`);
      setOpen(false);
      setAckChecked(false);
    } catch (e) {
      void message.error(`保存失败：${e instanceof Error ? e.message : ''}`);
    }
  };

  const button = (
    <Button
      icon={<EditOutlined />}
      size="small"
      disabled={!editable || !paragraphs}
      onClick={handleOpen}
    >
      编辑
    </Button>
  );

  return (
    <>
      {editable ? (
        button
      ) : (
        <Tooltip title="任务进行中,不可编辑正文">
          <span>{button}</span>
        </Tooltip>
      )}
      <Modal
        open={open}
        title="编辑最新正文"
        width={760}
        confirmLoading={update.isPending}
        onOk={handleOk}
        onCancel={handleCancel}
        okText="保存"
        cancelText="取消"
        okButtonProps={{ disabled: isEmpty || (isLoss && !ackChecked) }}
        destroyOnClose
      >
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Text type="secondary">
            段落之间以空行分隔。保存后会原地覆盖当前正文的 {oldCount} 段,
            新的段落数: <Text strong>{newCount}</Text>。
          </Text>
          <Input.TextArea
            value={text}
            onChange={(e) => setText(e.target.value)}
            autoSize={{ minRows: 18, maxRows: 28 }}
            placeholder="在此粘贴/编辑整篇 markdown 正文,段落间用空行分隔"
            data-testid="edit-article-body-textarea"
          />
          {isLoss ? (
            <Alert
              type="warning"
              showIcon
              message={
                <Space>
                  <span>
                    本次编辑段落数从 <Text strong>{oldCount}</Text> 减少到{' '}
                    <Text strong>{newCount}</Text>,原段落将被删除。
                  </span>
                  <Checkbox
                    checked={ackChecked}
                    onChange={(e) => setAckChecked(e.target.checked)}
                    data-testid="edit-article-body-ack"
                  >
                    我已知晓
                  </Checkbox>
                </Space>
              }
            />
          ) : null}
        </Space>
      </Modal>
    </>
  );
}
