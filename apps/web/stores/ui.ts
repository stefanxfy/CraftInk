'use client';

import { create } from 'zustand';

/** WebSocket connection lifecycle (T105 / SC-005 "30s 恢复"). */
export type ConnectionState =
  | 'IDLE' // no active subscription
  | 'CONNECTING' // first attempt in flight
  | 'OPEN' // live, server-acknowledged
  | 'RECONNECTING' // backoff retry in progress (attempts < MAX)
  | 'FAILED' // exhausted retries — banner tells the user to refresh
  | 'CLOSED'; // intentional teardown (unmount / task switch)

export interface ConnectionSlice {
  state: ConnectionState;
  attempts: number;
  lastError?: string;
  /** Per-task last-seen event sequence, used as the ``?since=`` anchor on
   *  reconnect so the server replays the backlog we missed while offline. */
  perTaskLastSeq: Record<string, number>;
  setConnection: (state: ConnectionState, opts?: { error?: string }) => void;
  bumpAttempt: () => void;
  resetConnection: () => void;
  setTaskSeq: (taskId: string, seq: number) => void;
}

interface UiState {
  /** Sidebar collapsed state. */
  sidebarCollapsed: boolean;
  toggleSidebar: () => void;
  setSidebar: (collapsed: boolean) => void;

  /** Active workspace root key — used by Topbar to highlight current section. */
  activeModule: 'tasks' | 'styles' | 'knowledge' | 'review' | 'settings';
  setActiveModule: (key: UiState['activeModule']) => void;

  /** Pending destructive confirmation text shown in ConfirmDestructiveModal. */
  destructivePrompt: { id: string; label: string; onConfirm: () => void } | null;
  confirmDestructive: (id: string, label: string, onConfirm: () => void) => void;
  dismissDestructive: () => void;

  /** WebSocket connection state machine (T105). */
  connection: ConnectionSlice;
}

export const useUiStore = create<UiState>((set) => ({
  sidebarCollapsed: false,
  toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  setSidebar: (collapsed) => set({ sidebarCollapsed: collapsed }),
  activeModule: 'tasks',
  setActiveModule: (key) => set({ activeModule: key }),
  destructivePrompt: null,
  confirmDestructive: (id, label, onConfirm) =>
    set({ destructivePrompt: { id, label, onConfirm } }),
  dismissDestructive: () => set({ destructivePrompt: null }),

  connection: {
    state: 'IDLE',
    attempts: 0,
    perTaskLastSeq: {},
    setConnection: (next, opts) =>
      set((s) => ({
        connection: {
          ...s.connection,
          state: next,
          lastError: opts?.error ?? s.connection.lastError,
          // CONNECTING/OPEN/CLOSED reset the attempt counter; only
          // RECONNECTING/FAILED preserve it for the banner UI.
          attempts: next === 'CONNECTING' || next === 'OPEN' || next === 'IDLE' || next === 'CLOSED' ? 0 : s.connection.attempts,
        },
      })),
    bumpAttempt: () =>
      set((s) => ({ connection: { ...s.connection, attempts: s.connection.attempts + 1 } })),
    resetConnection: () =>
      set((s) => ({ connection: { ...s.connection, state: 'IDLE', attempts: 0, lastError: undefined } })),
    setTaskSeq: (taskId, seq) =>
      set((s) => ({
        connection: {
          ...s.connection,
          perTaskLastSeq: {
            ...s.connection.perTaskLastSeq,
            [taskId]: Math.max(seq, s.connection.perTaskLastSeq[taskId] ?? 0),
          },
        },
      })),
  },
}));
