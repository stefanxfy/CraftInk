/** Axios-based API client. Wire-format contract = `{ data, error, meta? }` from contracts. */
import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios';

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000/v1';

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details?: Record<string, unknown>;
  constructor(message: string, code: string, status: number, details?: Record<string, unknown>) {
    super(message);
    this.code = code;
    this.status = status;
    this.details = details ?? {};
  }
}

declare module 'axios' {
  export interface AxiosRequestConfig {
    skipErrorTransform?: boolean;
  }
}

export const apiClient: AxiosInstance = axios.create({
  baseURL: API_BASE,
  withCredentials: false,
  headers: { 'Content-Type': 'application/json' },
  // Long LLM-bound calls (e.g. /styles/extract) can run well past a
  // minute. This is the single global client-level timeout — there are
  // no per-request overrides anywhere in the app.
  timeout: 120_000,
});

apiClient.interceptors.request.use(async (cfg) => {
  if (typeof window !== 'undefined') {
    const token = window.localStorage.getItem('craftink.ws_token');
    if (token && cfg.headers) cfg.headers['X-WS-Token'] = token;
  }
  return cfg;
});

apiClient.interceptors.response.use(
  (response) => response,
  (error: AxiosError<{ error?: { code: string; message: string; details?: Record<string, unknown> } }>) => {
    if (error.config?.skipErrorTransform) {
      return Promise.reject(error);
    }
    if (error.response?.data?.error) {
      const { code, message, details } = error.response.data.error;
      return Promise.reject(new ApiError(message ?? 'API error', code ?? 'UNKNOWN', error.response.status ?? 500, details));
    }
    return Promise.reject(new ApiError(error.message ?? 'Network error', 'NETWORK_ERROR', 0));
  },
);

export async function apiGet<T>(url: string, params?: Record<string, unknown>, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.get(url, { params, ...config });
  return res.data?.data ?? res.data;
}
export async function apiPost<T>(url: string, body?: unknown, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.post(url, body, config);
  return res.data?.data ?? res.data;
}
/**
 * POST a multipart/form-data body (e.g. ZIP upload). Lets the caller pass a
 * `FormData` instance directly so the browser can attach files with their
 * proper Content-Type / filename headers. Unwraps the standard envelope.
 */
export async function apiFormPost<T>(url: string, form: FormData, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.post(url, form, {
    ...config,
    headers: {
      // Explicit empty Content-Type so axios sets the boundary.
      'Content-Type': 'multipart/form-data',
      ...(config?.headers ?? {}),
    },
  });
  return res.data?.data ?? res.data;
}
export async function apiPatch<T>(url: string, body?: unknown, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.patch(url, body, config);
  return res.data?.data ?? res.data;
}
export async function apiPut<T>(url: string, body?: unknown, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.put(url, body, config);
  return res.data?.data ?? res.data;
}
export async function apiDelete<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
  const res = await apiClient.delete(url, config);
  return res.data?.data ?? res.data ?? ({} as T);
}
