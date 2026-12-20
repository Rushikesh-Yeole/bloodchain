import type {
  ApiError,
  ChaosResult,
  ChaosType,
  LockResult,
  RaceResult,
  ResetResult,
  StartResult,
  State,
  SweepResult,
} from './types';

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string;
  readonly conflict_reason?: string;

  constructor(message: string, status: number, code: string, conflict_reason?: string) {
    super(message);
    this.name = 'ApiRequestError';
    this.status = status;
    this.code = code;
    this.conflict_reason = conflict_reason;
  }
}

const rawBaseUrl = typeof import.meta.env.VITE_API_URL === 'string'
  ? import.meta.env.VITE_API_URL.trim().replace(/\/+$/, '')
  : '';

function validateBaseUrl(url: string): { baseUrl: string | null; configError: string | null } {
  if (!url) {
    return {
      baseUrl: null,
      configError: 'Missing VITE_API_URL. Set frontend/.env to your deployed HTTPS API Gateway URL (no trailing slash).',
    };
  }
  if (url.includes('<') || url.includes('>') || /\s/.test(url)) {
    return {
      baseUrl: null,
      configError: `Invalid VITE_API_URL ("${url}"). Replace placeholder values with your live HTTPS API Gateway URL.`,
    };
  }
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return {
      baseUrl: null,
      configError: `Invalid VITE_API_URL ("${url}"). Expected a valid https:// URL.`,
    };
  }
  if (parsed.protocol !== 'https:' || !parsed.hostname) {
    return {
      baseUrl: null,
      configError: `Invalid VITE_API_URL protocol ("${parsed.protocol}"). VITE_API_URL must use https://.`,
    };
  }
  return { baseUrl: url, configError: null };
}

const apiConfig = validateBaseUrl(rawBaseUrl);

export function getApiConfigError(): string | null {
  return apiConfig.configError;
}

function requireBaseUrl(): string {
  if (!apiConfig.baseUrl) {
    throw new ApiRequestError(
      apiConfig.configError ?? 'VITE_API_URL is not configured.',
      0,
      'CONFIG_ERROR'
    );
  }
  return apiConfig.baseUrl;
}

async function parseErrorResponse(res: Response): Promise<ApiRequestError> {
  const text = await res.text();
  if (text) {
    try {
      const parsed = JSON.parse(text) as Partial<ApiError>;
      if (typeof parsed.error === 'string' && parsed.error.length > 0) {
        return new ApiRequestError(
          parsed.error,
          res.status,
          typeof parsed.code === 'string' && parsed.code.length > 0 ? parsed.code : `HTTP_${res.status}`,
          typeof parsed.conflict_reason === 'string' ? parsed.conflict_reason : undefined
        );
      }
    } catch {
      // Non-JSON error payload; fall through with raw snippet.
    }
    const snippet = text.replace(/\s+/g, ' ').trim().slice(0, 160);
    return new ApiRequestError(
      `HTTP ${res.status}: ${snippet || res.statusText || 'Request failed'}`,
      res.status,
      `HTTP_${res.status}`
    );
  }
  return new ApiRequestError(
    `HTTP ${res.status}: ${res.statusText || 'Request failed'}`,
    res.status,
    `HTTP_${res.status}`
  );
}

async function requestJson<T>(
  path: string,
  init: { method: 'GET' | 'POST'; body?: unknown; signal?: AbortSignal }
): Promise<T> {
  const baseUrl = requireBaseUrl();
  const headers: Record<string, string> = {};
  const fetchInit: RequestInit = {
    method: init.method,
    headers,
    signal: init.signal,
    cache: 'no-store',
  };
  if (init.method === 'POST') {
    headers['Content-Type'] = 'application/json';
    fetchInit.body = JSON.stringify(init.body ?? {});
  }
  const res = await fetch(`${baseUrl}${path}`, fetchInit);
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const text = await res.text();
  if (!text) {
    throw new ApiRequestError(`Empty JSON response from ${path}`, res.status, 'INVALID_JSON');
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiRequestError(`Malformed JSON response from ${path}`, res.status, 'INVALID_JSON');
  }
}

export function getState(signal?: AbortSignal): Promise<State> {
  return requestJson<State>('/api/state', { method: 'GET', signal });
}

export function sweep(): Promise<SweepResult> {
  return requestJson<SweepResult>('/api/sweep', { method: 'POST', body: {} });
}

export function reset(): Promise<ResetResult> {
  return requestJson<ResetResult>('/api/reset', { method: 'POST', body: {} });
}

export function raceDemo(unit_id = 'UNIT-PRBC-102'): Promise<RaceResult> {
  return requestJson<RaceResult>('/api/race-demo', {
    method: 'POST',
    body: { unit_id },
  });
}

export function lock(
  unit_id: string,
  request_id: string,
  hospital_id: string
): Promise<LockResult> {
  return requestJson<LockResult>('/api/lock', {
    method: 'POST',
    body: { unit_id, request_id, hospital_id },
  });
}

export function start(unit_id: string, seal_code?: string): Promise<StartResult> {
  const payload = seal_code ? { unit_id, seal_code } : { unit_id };
  return requestJson<StartResult>('/api/transfers/start', {
    method: 'POST',
    body: payload,
  });
}

export function chaos(unit_id: string, type: ChaosType, value?: number): Promise<ChaosResult> {
  const payload = value === undefined ? { unit_id, type } : { unit_id, type, value };
  return requestJson<ChaosResult>('/api/transfers/chaos', {
    method: 'POST',
    body: payload,
  });
}

export function consoleUrl(arn: string, region: string): string {
  return `https://${region}.console.aws.amazon.com/states/home?region=${region}#/v2/executions/details/${arn}`;
}
