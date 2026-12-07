import {
  AuthorizationHistoryPage,
  BackendHealth,
  ConsumptionTransaction,
  Delegation,
  GatewayAdminSession,
  GatewayNetworkInterface,
  GatewaySessionEvent,
  ManagedGatewayStatus,
  MechanismComparisonMetric,
  QuotaAccount,
  QuotaPartition,
  SystemOverview,
  Voucher,
} from '../types';

const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api';
export type DurationUnit = 'minutes' | 'hours' | 'days';

export class GatewayApiError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = 'GatewayApiError';
  }
}

export async function checkBackendHealth(): Promise<BackendHealth> {
  const result: BackendHealth = {
    backend: 'offline',
    database: 'unknown',
    gateway: 'unreachable',
    timestamp: new Date().toISOString(),
  };

  try {
    const res = await fetch(`${API_BASE}/health`, { signal: AbortSignal.timeout(3000) });
    if (res.ok) {
      result.backend = 'online';
      const data = await res.json();
      result.version = data.version || '0.1.0';
    }
  } catch {
    result.backend = 'offline';
  }

  try {
    const dbRes = await fetch(`${API_BASE}/db-health`, { signal: AbortSignal.timeout(3000) });
    if (dbRes.ok) {
      result.database = 'connected';
    } else {
      result.database = 'disconnected';
    }
  } catch {
    result.database = 'disconnected';
  }

  try {
    const gwRes = await fetch(`${API_BASE}/gateway/status`, {
      credentials: 'include',
      signal: AbortSignal.timeout(3000),
    });
    if (gwRes.ok) {
      const gwData = await gwRes.json();
      result.gateway = gwData.state || (gwData.running ? 'running' : 'stopped');
    } else if (gwRes.status === 401) {
      result.gateway = 'unauthorized';
    } else {
      result.gateway = 'status unavailable';
    }
  } catch {
    result.gateway = 'status unavailable';
  }

  return result;
}

export async function getOverview(): Promise<SystemOverview> {
  const res = await fetch(`${API_BASE}/overview`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load system overview: ${res.statusText}`);
  }
  return res.json();
}

export async function getDelegations(): Promise<Delegation[]> {
  const res = await fetch(`${API_BASE}/delegations`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load delegations: ${res.statusText}`);
  }
  return res.json();
}

export async function getAccount(ownerId: string): Promise<QuotaAccount> {
  const res = await fetch(`${API_BASE}/accounts/${encodeURIComponent(ownerId)}`, {
    signal: AbortSignal.timeout(5000),
  });
  if (!res.ok) {
    throw new Error(`Failed to load account for ${ownerId}: ${res.statusText}`);
  }
  return res.json();
}

export async function createAccount(
  ownerId: string,
  initialQuotaMb: string,
  validityDuration: string,
  validityUnit: DurationUnit
): Promise<QuotaAccount> {
  const res = await fetch(`${API_BASE}/accounts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      owner_id: ownerId,
      initial_quota_mb: initialQuotaMb,
      validity_duration: validityDuration,
      validity_unit: validityUnit,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || 'Failed to create quota account');
  }
  return res.json();
}

export async function createDelegation(
  delegatorId: string,
  delegateeId: string,
  quotaMb: string,
  validityDuration: string,
  validityUnit: DurationUnit
): Promise<Delegation> {
  const res = await fetch(`${API_BASE}/delegations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      delegator_id: delegatorId,
      delegatee_id: delegateeId,
      quota_mb: quotaMb,
      validity_duration: validityDuration,
      validity_unit: validityUnit,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || 'Failed to create delegation');
  }
  return res.json();
}

export async function requestConsumption(
  delegationRef: string,
  requestedGb: number,
  enforcementPoint: string = 'B1'
): Promise<any> {
  const res = await fetch(`${API_BASE}/consumption`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      delegation_ref: delegationRef,
      requested_gb: requestedGb,
      enforcement_point: enforcementPoint,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || 'Consumption authorization failed');
  }
  return res.json();
}

export async function revokeDelegation(
  delegationRef: string,
  mechanism: 'centralized' | 'exclusive_partition' | 'voucher',
  enforcementPoints: string[] = []
): Promise<any> {
  const res = await fetch(`${API_BASE}/delegations/${delegationRef}/revoke`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      mechanism,
      enforcement_points: enforcementPoints,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || 'Revocation request failed');
  }
  return res.json();
}

export async function getTransactions(): Promise<ConsumptionTransaction[]> {
  const res = await fetch(`${API_BASE}/transactions`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load transactions: ${res.statusText}`);
  }
  return res.json();
}

export async function getAuthorizationHistory(
  page: number,
  pageSize: 25 | 50 | 100,
  snapshotId: number | null,
): Promise<AuthorizationHistoryPage> {
  const query = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  });
  if (snapshotId !== null) query.set('snapshot_id', String(snapshotId));

  const res = await fetch(`${API_BASE}/transactions/history?${query}`, {
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) {
    throw new Error(`Failed to load authorization history: ${res.statusText}`);
  }
  return res.json();
}

export async function getPartitions(): Promise<QuotaPartition[]> {
  const res = await fetch(`${API_BASE}/partitions`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load partitions: ${res.statusText}`);
  }
  return res.json();
}

export async function allocateM2Partition(
  delegationRef: string,
  enforcementPoint: string,
  quotaBytes: number,
  csrfToken: string
) {
  const response = await fetch(
    '/api/partitions/allocate',
    {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        'X-Gateway-CSRF': csrfToken,
      },
      body: JSON.stringify({
        delegation_ref: delegationRef,
        enforcement_point: enforcementPoint,
        quota_bytes: quotaBytes,
      }),
    }
  );

  if (!response.ok) {
    const error = await response.json();
    throw new Error(
      error.detail || 'Failed to allocate M2 partition'
    );
  }

  return response.json();
}

export async function syncM2Partition(
  delegationRef: string,
  enforcementPoint: string,
  csrfToken: string
) {
  const response = await fetch('/api/partitions/sync', {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      'X-Gateway-CSRF': csrfToken,
    },
    body: JSON.stringify({
      delegation_ref: delegationRef,
      enforcement_point: enforcementPoint,
    }),
  });

  if (!response.ok) {
    const error = await response.json();
    throw new Error(
      error.detail || 'Failed to synchronize M2 partition'
    );
  }

  return response.json();
}

export function issueM3Voucher(
  delegationRef: string,
  enforcementPoint: string,
  valueBytes: number,
  csrfToken: string,
): Promise<Pick<Voucher, 'voucher_ref' | 'value_bytes'>> {
  return gatewayAdminRequest<Pick<Voucher, 'voucher_ref' | 'value_bytes'>>(
    '/vouchers/issue',
    csrfToken,
    {
      method: 'POST',
      body: JSON.stringify({
        delegation_ref: delegationRef,
        enforcement_point: enforcementPoint,
        value_bytes: valueBytes,
      }),
    },
  );
}

interface M3RedemptionResult {
  outcome: 'approved' | 'partially_approved' | 'rejected';
  requested_bytes: number;
  authorized_bytes: number;
  voucher_remaining_bytes: number;
}

export function redeemM3Voucher(
  voucherRef: string,
  enforcementPoint: string,
  requestedBytes: number,
  csrfToken: string,
): Promise<M3RedemptionResult> {
  return gatewayAdminRequest<M3RedemptionResult>(
    '/vouchers/redeem',
    csrfToken,
    {
      method: 'POST',
      body: JSON.stringify({
        voucher_ref: voucherRef,
        enforcement_point: enforcementPoint,
        requested_bytes: requestedBytes,
      }),
    },
  );
}

interface M3VoucherSyncResult {
  transactions_synchronized: number;
  central_consumed_quota_bytes: number;
}

export function syncM3Vouchers(
  delegationRef: string,
  enforcementPoint: string,
  csrfToken: string,
): Promise<M3VoucherSyncResult> {
  return gatewayAdminRequest<M3VoucherSyncResult>(
    '/vouchers/sync',
    csrfToken,
    {
      method: 'POST',
      body: JSON.stringify({
        delegation_ref: delegationRef,
        enforcement_point: enforcementPoint,
      }),
    },
  );
}

export function revokeM2Delegation(delegationRef: string, csrfToken: string) {
  return gatewayAdminRequest<{
    status: 'revoked' | 'revocation_pending';
    pending_enforcement_points: string[];
  }>(
    `/partitions/delegations/${encodeURIComponent(delegationRef)}/revoke`,
    csrfToken,
    { method: 'POST' },
  );
}


export function revokeM3Delegation(delegationRef: string, csrfToken: string) {
  return gatewayAdminRequest<{
    status: 'revoked' | 'revocation_pending';
    pending_enforcement_points: string[];
  }>(
    `/vouchers/delegations/${encodeURIComponent(delegationRef)}/revoke`,
    csrfToken,
    { method: 'POST' },
  );
}



export async function getVouchers(): Promise<Voucher[]> {
  const res = await fetch(`${API_BASE}/vouchers`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load vouchers: ${res.statusText}`);
  }
  return res.json();
}


interface GatewaySessionRun {
  runs: string[];
  selected_run: string | null;
  sessions: GatewaySessionEvent[];
}

export async function getGatewaySessionRun(
  runId: string,
  signal: AbortSignal,
): Promise<GatewaySessionRun> {
  const query = runId ? `?${new URLSearchParams({ run_id: runId })}` : '';
  const response = await fetch(`${API_BASE}/gateway/session-runs${query}`, {
    signal,
  });

  if (!response.ok) {
    throw new Error(`Could not load gateway sessions (${response.status}).`);
  }

  return response.json();
}

export async function getGatewaySessions(): Promise<GatewaySessionEvent[]> {
  const res = await fetch(`${API_BASE}/gateway/sessions`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load gateway sessions: ${res.statusText}`);
  }
  return res.json();
}

async function gatewayAdminRequest<T>(
  path: string,
  csrfToken?: string,
  init: RequestInit = {},
): Promise<T> {
  const method = (init.method || 'GET').toUpperCase();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      ...init.headers,
      ...(method !== 'GET' && method !== 'HEAD' && csrfToken
        ? { 'X-Gateway-CSRF': csrfToken }
        : {}),
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
    },
    signal: init.signal || AbortSignal.timeout(8000),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new GatewayApiError(
      err.detail || `Gateway request failed: ${res.statusText}`,
      res.status,
    );
  }
  return res.json();
}

export async function getGatewayAdminSession(): Promise<GatewayAdminSession> {
  return gatewayAdminRequest<GatewayAdminSession>('/gateway/admin/session');
}

export async function loginGatewayAdmin(token: string): Promise<GatewayAdminSession> {
  return gatewayAdminRequest<GatewayAdminSession>(
    '/gateway/admin/login',
    undefined,
    { method: 'POST', body: JSON.stringify({ token }) },
  );
}

export async function logoutGatewayAdmin(csrfToken: string): Promise<void> {
  await gatewayAdminRequest<{ authenticated: false }>(
    '/gateway/admin/logout',
    csrfToken,
    { method: 'POST', body: '{}' },
  );
}

export async function getGatewayInterfaces(): Promise<GatewayNetworkInterface[]> {
  const result = await gatewayAdminRequest<{ interfaces: GatewayNetworkInterface[] }>(
    '/gateway/interfaces'
  );
  return result.interfaces;
}

export async function getManagedGatewayStatus(): Promise<ManagedGatewayStatus> {
  return gatewayAdminRequest<ManagedGatewayStatus>(
    '/gateway/control/status',
    undefined,
    // Allow 12 s: backend STATUS_LOCK_WAIT (1.5 s) + operation_timeout (8 s)
    // + FastAPI overhead, so a slow CIM call does not cause the frontend to
    // abort and immediately re-queue a new overlapping request.
    { signal: AbortSignal.timeout(12_000) }
  );
}

export async function startManagedGateway(
  csrfToken: string,
  configuration: {
    host: string;
    port: number;
    enforcement_point: string;
    client_ip: string;
    delegation_ref: string;
    mechanism?: 'centralized' | 'exclusive_partition' | 'voucher';
    voucher_ref?: string;
  }
): Promise<ManagedGatewayStatus> {
  return gatewayAdminRequest<ManagedGatewayStatus>(
    '/gateway/start',
    csrfToken,
    { method: 'POST', body: JSON.stringify(configuration) }
  );
}

export async function stopManagedGateway(
  csrfToken: string
): Promise<ManagedGatewayStatus> {
  return gatewayAdminRequest<ManagedGatewayStatus>(
    '/gateway/stop',
    csrfToken,
    { method: 'POST', body: '{}' }
  );
}

export async function getComparisonMetrics(): Promise<MechanismComparisonMetric[]> {
  const res = await fetch(`${API_BASE}/experiments/comparison`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Failed to load comparison metrics: ${res.statusText}`);
  }
  return res.json();
}

// Utility formatting functions
export function formatBytes(bytes: number | null | undefined, decimals = 2): string {
  if (bytes === null || bytes === undefined || isNaN(bytes)) return 'N/A';
  if (bytes === 0) return '0 B';
  const k = 1000; // metric SI standard for networking
  const dm = decimals < 0 ? 0 : decimals;
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  if (i < 0) return `${bytes} B`;
  const idx = Math.min(i, sizes.length - 1);
  return `${parseFloat((bytes / Math.pow(k, idx)).toFixed(dm))} ${sizes[idx]}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return 'N/A';
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(2)} s`;
  const mins = Math.floor(seconds / 60);
  const secs = (seconds % 60).toFixed(1);
  return `${mins}m ${secs}s`;
}

export function formatDate(isoString: string | null | undefined): string {
  if (!isoString) return 'N/A';
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return isoString;
    return d.toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  } catch {
    return isoString;
  }
}

export function downloadCsv(filename: string, content: string): void {
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.setAttribute('href', url);
  link.setAttribute('download', filename);
  link.style.visibility = 'hidden';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}
