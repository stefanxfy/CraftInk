/** Lightweight typed WebSocket client for /ws/tasks/{id}.

Wire protocol (matches the backend ``ws.py``):

  Client connects:  GET /ws/tasks/{taskId}?token=<WsToken>&since=<N>
  Server → client:
    {"event_name": "ws_connected", "event": {...}}        handshake ack
    {"event_name": "task_event",   "event": <envelope>, "source": "backlog"|"live"}
    {"op": "ping"}                                          server-driven heartbeat (every 30s)
    {"op": "error", "code": "...", "message": "..."}       protocol error (may not close)
  Client → server:
    {"op": "pong"}                                          heartbeat reply (within 5s of a ping)
    {"op": "ping"}                                          optional client liveness probe

The critical liveness rule: the server sends ``ping`` every 30s and closes
the socket if no ``pong`` arrives within 5s. This client AUTO-REPLIES with
``pong`` so a healthy connection is never dropped — callers do not need to
wire their own heartbeat. A client-initiated ``sendPing`` is exposed for
optional liveness probing but is not required.
*/

import type { TaskEventEnvelope } from '../../types';

export type WsHandlers = {
  onEvent?: (envelope: TaskEventEnvelope) => void;
  onConnected?: () => void;
  onDisconnected?: (reason?: string) => void;
  onError?: (code: string, message: string) => void;
};

export type WsClient = {
  close(): void;
  sendPing(): void;
};

export interface OpenTaskStreamOptions {
  /** Replay backlog starting after this sequence number on reconnect.
   *  Omit / undefined → pure live tail. */
  since?: number;
}

const WS_BASE = (process.env.NEXT_PUBLIC_WS_BASE_URL ?? 'ws://localhost:8000/ws').replace(/\/$/, '');

export function openTaskStream(
  taskId: string,
  token: string,
  handlers: WsHandlers = {},
  opts: OpenTaskStreamOptions = {},
): WsClient {
  const params = new URLSearchParams();
  params.set('token', token);
  if (opts.since != null) params.set('since', String(opts.since));
  const url = `${WS_BASE}/tasks/${taskId}?${params.toString()}`;
  const ws = new WebSocket(url);
  let closed = false;

  const safeSend = (payload: string): void => {
    try {
      ws.send(payload);
    } catch {
      /* socket may be closing — ignore */
    }
  };

  ws.addEventListener('open', () => handlers.onConnected?.());
  ws.addEventListener('close', (e) => {
    closed = true;
    handlers.onDisconnected?.(e.reason || (e.code ? `code ${e.code}` : 'closed'));
  });
  ws.addEventListener('error', () => {
    // The error event carries no useful detail in browsers; a close event
    // follows and reports the real reason. Avoid double-firing onDisconnected
    // by only surfacing it here when close hasn't yet fired.
    if (!closed) handlers.onDisconnected?.('error');
  });
  ws.addEventListener('message', (event) => {
    let data: Record<string, unknown>;
    try {
      data = JSON.parse(event.data as string) as Record<string, unknown>;
    } catch {
      // Non-JSON keep-alive frame — ignore.
      return;
    }

    if (data.event_name === 'task_event' && data.event) {
      handlers.onEvent?.(data.event as TaskEventEnvelope);
      return;
    }
    if (data.op === 'ping') {
      // Server-driven heartbeat: reply pong within 5s or the server closes.
      safeSend(JSON.stringify({ op: 'pong' }));
      return;
    }
    if (data.op === 'error') {
      handlers.onError?.(
        (data.code as string) ?? 'UNKNOWN',
        (data.message as string) ?? '',
      );
      return;
    }
    // ws_connected + future control frames: onConnected already fired on open.
  });

  return {
    close: () => {
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    },
    sendPing: () => safeSend(JSON.stringify({ op: 'ping' })),
  };
}
