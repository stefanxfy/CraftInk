'use client';

import { useQueryClient } from '@tanstack/react-query';
import { message } from 'antd';
import { useEffect } from 'react';

import { useAuthStore } from '../../stores/auth';
import { useUiStore } from '../../stores/ui';
import type { ParagraphDto, TaskEventEnvelope } from '../../types';
import { TERMINAL_EVENT_TYPES, EVENT_LABEL } from '../theme/status';
import { openTaskStream, type WsClient } from './client';

export interface UseTaskEventsOptions {
  /** Default true. Set false to pause the subscription (e.g. when a modal
   *  is open and the user isn't looking at the feed). */
  enabled?: boolean;
  /** Per-event callback. Fires AFTER query invalidation + toast so callers
   *  see refreshed React Query state when their handler runs. */
  onEvent?: (envelope: TaskEventEnvelope) => void;
}

/** Max reconnect attempts before the banner flips to FAILED (SC-005 "30s
 *  恢复" — 5 attempts with exponential backoff 1s→30s covers ~30s of
 *  transient outage, matching the recovery window). */
const MAX_ATTEMPTS = 5;

/** Exponential backoff capped at 30s. 1s, 2s, 4s, 8s, 16s (never reaches
 *  the cap within 5 attempts but the guard holds for any future bump). */
function backoffDelay(attempt: number): number {
  return Math.min(30_000, 1000 * 2 ** (attempt - 1));
}

/**
 * Subscribe to a task's live event stream and bridge events into React
 * Query (T104). Responsibilities:
 *
 *   1. Acquire a WS token (cached in the auth store) + open the stream.
 *   2. On every event: record the sequence (reconnect ``?since`` anchor),
 *      invalidate the task list + detail queries, fire the caller's callback,
 *      and toast terminal events (COMPLETED / FAILED / CANCELLED).
 *   3. On disconnect: reconnect with exponential backoff up to 5 attempts,
 *      updating the connection store so ``ConnectionBanner`` reflects state.
 *
 * The hook is intended to be the SINGLE subscriber per task. Mounting it in
 * ``TaskLiveRunPanel`` (always present on a detail page) keeps one socket
 * open; other components read refreshed state through React Query.
 */
export function useTaskEvents(
  taskId: string | undefined | null,
  opts: UseTaskEventsOptions = {},
): void {
  const qc = useQueryClient();
  const wsToken = useAuthStore((s) => s.wsToken);
  const ensureWsToken = useAuthStore((s) => s.ensureWsToken);
  const setConnection = useUiStore((s) => s.connection.setConnection);
  const bumpAttempt = useUiStore((s) => s.connection.bumpAttempt);
  const setTaskSeq = useUiStore((s) => s.connection.setTaskSeq);
  const enabled = opts.enabled !== false && Boolean(taskId);

  // opts.onEvent is read via a ref-free closure; we deliberately exclude it
  // from the effect deps so a parent passing an inline callback doesn't
  // tear the socket down on every render. Callers needing fresh closure
  // values should gate via refs inside their callback.
  useEffect(() => {
    if (!enabled || !taskId) return;

    let client: WsClient | null = null;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    /** Tracks whether the server actively rejected auth on the last
     *  attempt (vs. a network/heartbeat failure). When set, the next
     *  connect() invocation force-refreshes the token so a stolen/rotated
     *  credential doesn't loop until MAX_ATTEMPTS. */
    let lastAttemptWasAuthError = false;

    const handleEvent = (env: TaskEventEnvelope): void => {
      // Anchor for reconnect replay — highest sequence seen wins.
      setTaskSeq(taskId, env.sequence);
      // Refresh list + detail so the UI reflects new status/usage. React
      // Query dedupes the invalidations; the cost is one refetch each.
      qc.invalidateQueries({ queryKey: ['tasks'] });
      qc.invalidateQueries({ queryKey: ['tasks', taskId] });

      // US5 / T116 — invalidate the reflection-rounds cache for the
      // task's latest version on three signals: a reflection round
      // completes, a fresh draft is generated, or the article reaches
      // WAITING_REVIEW. The last is the authoritative refresh — by the
      // time ARTICLE_WAITING_REVIEW fires every round is committed, so it
      // cures the "尚无 AI 自评轮次" stale-empty state that lingered until a
      // manual page refresh (intermediate REFLECTION_COMPLETED frames can
      // race the worker's transaction commit and refetch empty). Resolves
      // the version id from the cached task detail so we don't have to
      // plumb a second prop down.
      if (
        env.type === 'REFLECTION_COMPLETED' ||
        env.type === 'DRAFT_GENERATED' ||
        env.type === 'ARTICLE_WAITING_REVIEW'
      ) {
        // Prefer the version id carried IN the event payload — it is always
        // the version the event is about. Falling back to the detail cache's
        // latest_version.id lost on rework: the detail refetch lags the WS
        // event, so we'd invalidate the *previous* version's rounds and the
        // new rework version's AI self-score never refreshed ("尚无 AI 自评轮次").
        const payloadVersionId = (env.payload as { article_version_id?: string } | null)?.article_version_id;
        const detail = qc.getQueryData<{ latest_version?: { id?: string } }>(['tasks', taskId]);
        const versionId = payloadVersionId ?? detail?.latest_version?.id;
        if (versionId) {
          qc.invalidateQueries({ queryKey: ['article-versions', versionId, 'reflection-rounds'] });
          qc.invalidateQueries({ queryKey: ['article-versions', versionId] });
        }
      }

      // Stage timeline (2026-07): STAGE_STARTED / STAGE_COMPLETED invalidate
      // the per-run stages query so the timeline refreshes live. The CoT
      // itself is NOT in the event payload (too large + the redact layer
      // would drop it) — the invalidation triggers a REST refetch that
      // carries reasoning_content.
      if (env.type === 'STAGE_STARTED' || env.type === 'STAGE_COMPLETED') {
        if (env.run_id) {
          qc.invalidateQueries({ queryKey: ['tasks', taskId, 'runs', env.run_id, 'stages'] });
        }
        // STAGE_COMPLETED: 分段生成的逐段 stream 已完成、持久化正文已落库 →
        // 丢弃 stream 缓存,让 StageArticlePreview 切回 useParagraphs(version_id)。
        if (env.type === 'STAGE_COMPLETED' && env.run_id) {
          qc.removeQueries({ queryKey: ['runs', env.run_id, 'paragraphs-stream'] });
        }
      }

      // 发布 (PUBLISH_*): PublishJob 状态变化 → invalidate 单 job + 列表 (进度刷新)。
      // 事件挂 task WS 流 (task COMPLETED 后 WS 仍连, design §7.3); 轮询兜底。
      // 2026-08-01: 顺手修旧缺口 —— KEYS.publishJobs(taskId, versionId) 列表 endpoint
      // 此前只靠 usePublishRender/usePublishConfirm mutation invalidate, WS 路径
      // 漏; 三阶段流水线要求 publish/preprocess/render/oneclick 都失效列表,
      // 否则前端轮询间隔外看到陈旧 job。
      if (
        env.type === 'PUBLISH_PREPROCESS_STARTED' ||
        env.type === 'PUBLISH_PREPROCESS_DONE' ||
        env.type === 'PUBLISH_PREPROCESS_FAILED' ||
        env.type === 'PUBLISH_RENDERED' ||
        env.type === 'PUBLISH_BEAUTIFIED' ||
        env.type === 'PUBLISH_DONE' ||
        env.type === 'PUBLISH_FAILED'
      ) {
        const payload = env.payload as
          | { publish_job_id?: string; article_version_id?: string }
          | null;
        const jobId = payload?.publish_job_id;
        const versionId = payload?.article_version_id;
        if (jobId) {
          qc.invalidateQueries({ queryKey: ['publish', 'jobs', jobId] });
        }
        // 列表 endpoint (KEYS.publishJobs) key 含 taskId + versionId 两段;
        // env.task_id 是 WS envelope 顶层字段 (不在 payload).
        if (env.task_id && versionId) {
          qc.invalidateQueries({
            queryKey: ['tasks', env.task_id, 'article-versions', versionId, 'publish', 'jobs'],
          });
        }
      }

      // 分段生成 (paragraph_mode=True): 每段就绪即累积到 stream 缓存,前端
      // StageArticlePreview 逐段浮现。version 在拼完后才创建,故按 run_id 累积;
      // DRAFT_GENERATED/STAGE_COMPLETED 后用 useParagraphs(version_id) 对账。
      if (env.type === 'PARAGRAPH_STREAMED' && env.run_id) {
        const key = ['runs', env.run_id, 'paragraphs-stream'];
        const prev = (qc.getQueryData<ParagraphDto[]>(key) ?? []) as ParagraphDto[];
        const p = env.payload as { paragraph_id?: string; ordinal?: number; content_md?: string };
        qc.setQueryData<ParagraphDto[]>(key, [
          ...prev,
          {
            id: '',
            paragraph_id: String(p.paragraph_id ?? ''),
            ordinal: Number(p.ordinal ?? 0),
            content_md: String(p.content_md ?? ''),
          },
        ]);
      }

      // Human review submitted: the backend appends a synthetic REVIEWED
      // stage row to this run's stages, and the observability snapshot's
      // latest_decision flips too. Invalidate both so the timeline's
      // 「已审核」 node + the review panel refresh in real time. Without
      // this an APPROVE moves the task to COMPLETED (which stops stage
      // polling) and the node only appears after a manual page refresh.
      if (env.type === 'REVIEW_SUBMITTED' && env.run_id) {
        qc.invalidateQueries({ queryKey: ['tasks', taskId, 'runs', env.run_id, 'stages'] });
        qc.invalidateQueries({ queryKey: ['observability', taskId] });
      }

      // Self-evolving style: backend ``diagnose_style`` worker fans out
      // STYLE_DIAGNOSIS_COMPLETED *after* the proposal row commits, so any
      // refetch triggered by this event will see the PENDING proposal. We
      // MUST invalidate both the proposals list AND the versions list:
      //   - proposals drives the review queue card;
      //   - versions drives the diff right-column
      //     (``StyleEvolutionProposals`` looks up
      //      ``versions.find(v => v.id === p.proposed_version_id)`` to show
      //      the candidate description against the current one). STYLE root
      //      cause creates a dormant AI version, so without invalidating
      //      versions the card appears with an empty diff.
      if (env.type === 'STYLE_DIAGNOSIS_COMPLETED') {
        const p = env.payload as { style_id?: string; proposed_version_id?: string | null } | null;
        if (p?.style_id) {
          void qc.invalidateQueries({ queryKey: ['styles', p.style_id, 'evolution', 'proposals'] });
          if (p.proposed_version_id) {
            void qc.invalidateQueries({ queryKey: ['styles', p.style_id, 'versions'] });
          }
        }
      }

      // 人工改正文:后端在 PATCH 成功时发 ARTICLE_BODY_EDITED 事件,带
      // article_version_id。多端/多 tab 打开同一任务时,本端 mutation 已
      // 自己的 invalidate,但其他端必须靠 WS 同步。payload 取与 REFLECTION
      // 等事件同一约定 ``env.payload.article_version_id``。
      if (env.type === 'ARTICLE_BODY_EDITED') {
        const payloadVersionId = (env.payload as { article_version_id?: string } | null)
          ?.article_version_id;
        if (payloadVersionId) {
          void qc.invalidateQueries({
            queryKey: ['article-versions', payloadVersionId, 'paragraphs'],
          });
        }
      }

      if (TERMINAL_EVENT_TYPES.has(env.type)) {
        try {
          void message.info(`任务状态：${EVENT_LABEL[env.type] ?? env.type}`);
        } catch {
          // Static message outside App context — non-fatal, events still flow.
        }
      }
      opts.onEvent?.(env);
    };

    const connect = async (): Promise<void> => {
      // Bounded-retry path shared by token-acquisition failures AND socket
      // disconnects. Increments ``attempts``, shows RECONNECTING with
      // exponential backoff, and only gives up (FAILED) once MAX_ATTEMPTS
      // is reached. Without this, a single failed ``POST /auth/ws-token``
      // (web process bounce, transient network, brief 5xx) permanently
      // wedged the socket in FAILED with no retry — the "无法获取 WS 令牌
      // → 只能刷新页面" trap. Returns true when a retry was scheduled
      // (caller must bail out and wait for the timer); false once we've
      // given up or the effect was cancelled.
      // ``reason`` is ``string | undefined`` because ``onDisconnected``'s
      // signature is ``(reason?: string)``; ``setConnection``'s ``error``
      // is likewise optional, so undefined flows through unchanged.
      const scheduleRetryOrFail = (reason: string | undefined): boolean => {
        if (cancelled) return false;
        attempts += 1;
        bumpAttempt();
        if (attempts >= MAX_ATTEMPTS) {
          setConnection('FAILED', { error: reason });
          return false;
        }
        setConnection('RECONNECTING', { error: reason });
        timer = setTimeout(() => {
          void connect();
        }, backoffDelay(attempts));
        return true;
      };

      if (cancelled) return;
      let token = wsToken;
      if (!token) {
        token = await ensureWsToken();
      }
      if (cancelled) return;
      if (!token) {
        scheduleRetryOrFail('无法获取 WS 令牌');
        return;
      }

      // Reconnect anchor: replay everything after the last sequence we saw.
      const since = useUiStore.getState().connection.perTaskLastSeq[taskId];
      // ``force: true`` when the previous attempt was an auth error so we
      // never burn a backoff slot on a token the server has already told
      // us is invalid. A cached token that ``ensureWsToken`` itself flagged
      // as expired also short-circuits here automatically.
      const needFresh = lastAttemptWasAuthError || attempts > 0;
      if (needFresh) {
        token = await ensureWsToken({ force: true });
      }
      if (cancelled) return;
      if (!token) {
        scheduleRetryOrFail('无法获取 WS 令牌');
        return;
      }
      lastAttemptWasAuthError = false;
      setConnection(attempts === 0 ? 'CONNECTING' : 'RECONNECTING');

      client = openTaskStream(
        taskId,
        token,
        {
          onConnected: () => {
            attempts = 0;
            setConnection('OPEN');
          },
          onEvent: handleEvent,
          // Server explicitly rejected auth (invalid / expired token) — the
          // next reconnect must refresh. Closing the socket is the
          // server's job; we just tag for the next ``connect()``.
          onError: (code) => {
            if (
              code === 'WS_TOKEN_EXPIRED' ||
              code === 'WS_TOKEN_INVALID' ||
              code === 'WS_TOKEN_MALFORMED'
            ) {
              lastAttemptWasAuthError = true;
            }
          },
          onDisconnected: (reason) => {
            // Same bounded-retry path as token-acquisition failures above
            // (increment → back off → FAILED at MAX_ATTEMPTS).
            scheduleRetryOrFail(reason);
          },
        },
        { since },
      );
    };

    void connect();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
      client?.close();
      setConnection('CLOSED');
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId, enabled, wsToken]);
}
