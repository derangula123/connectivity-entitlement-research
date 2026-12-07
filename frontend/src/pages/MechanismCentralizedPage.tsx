import React, { useEffect, useState } from 'react';
import {
  Activity,
  Server,
  ShieldCheck,
  Zap,
  PlusCircle,
  Ban,
  ArrowRight,
  RefreshCw,
  Info,
  Clock,
  Layers,
  Play,
  Radio,
  Square,
  Wifi,
} from 'lucide-react';
import { usePolling } from '../hooks/usePolling';
import {
  getDelegations,
  getTransactions,
  createAccount,
  createDelegation,
  requestConsumption,
  revokeDelegation,
  formatBytes,
  formatDate,
  DurationUnit,
  getGatewayInterfaces,
  getGatewayAdminSession,
  getManagedGatewayStatus,
  GatewayApiError,
  loginGatewayAdmin,
  logoutGatewayAdmin,
  startManagedGateway,
  stopManagedGateway,
} from '../services/api';
import { StatusBadge } from '../components/StatusBadge';
import { QuotaProgressBar } from '../components/QuotaProgressBar';
import { DataTable, Column } from '../components/DataTable';
import { AuthorizationHistoryTable } from '../components/AuthorizationHistoryTable';
import {
  Delegation,
  GatewayNetworkInterface,
  ManagedGatewayStatus,
} from '../types';

function isPositiveNumber(value: string): boolean {
  const parsed = Number(value);
  return value.trim() !== '' && Number.isFinite(parsed) && parsed > 0;
}

function isDurationUnit(value: string): value is DurationUnit {
  return value === 'minutes' || value === 'hours' || value === 'days';
}

function isValidPort(value: string): boolean {
  const port = Number(value);
  return Number.isInteger(port) && port >= 1 && port <= 65535;
}

function expiryPreview(duration: string, unit: DurationUnit): string | null {
  if (!isPositiveNumber(duration)) return null;

  const unitMilliseconds: Record<DurationUnit, number> = {
    minutes: 60_000,
    hours: 3_600_000,
    days: 86_400_000,
  };
  const expiry = new Date(Date.now() + Number(duration) * unitMilliseconds[unit]);
  if (Number.isNaN(expiry.getTime())) return null;

  return expiry.toLocaleString('en-GB', {
    timeZone: 'UTC',
    dateStyle: 'medium',
    timeStyle: 'medium',
  });
}

function formatExpiryUTC(value: string | null | undefined): string {
  if (!value) return 'N/A';
  const expiry = new Date(value);
  if (Number.isNaN(expiry.getTime())) return value;
  return `${expiry.toLocaleString('en-GB', {
    timeZone: 'UTC',
    dateStyle: 'medium',
    timeStyle: 'medium',
  })} UTC`;
}

export const MechanismCentralizedPage: React.FC = () => {
  const [adminAuthState, setAdminAuthState] = useState<
    'checking' | 'authenticated' | 'required' | 'unavailable'
  >('checking');
  const [gatewayAdminToken, setGatewayAdminToken] = useState('');
  const [csrfToken, setCsrfToken] = useState('');
  const [adminAuthError, setAdminAuthError] = useState<string | null>(null);
  const [historyRefreshSignal, setHistoryRefreshSignal] = useState(0);
  const [completedSessionPage, setCompletedSessionPage] = useState(1);
  const completedSessionPageSize = 10;
  const { data: delegations, loading: loadingDels, refetch: refetchDels } = usePolling(getDelegations, 3000);
  const {
    data: transactions,
    loading: loadingTx,
    error: transactionsError,
    refetch: refetchTx,
  } = usePolling(getTransactions, 3000);
  const fetchManagedGatewayStatus = async () => {
    try {
      return await getManagedGatewayStatus();
    } catch (error) {
      if (error instanceof GatewayApiError && error.status === 401) {
        setCsrfToken('');
        setAdminAuthState('required');
        setAdminAuthError('Administrator session expired. Sign in again to continue.');
      }
      throw error;
    }
  };
  const {
    data: managedGateway,
    error: managedGatewayError,
    refetch: refetchManagedGateway,
  } = usePolling<ManagedGatewayStatus>(
    fetchManagedGatewayStatus,
    2000,
    adminAuthState === 'authenticated'
  );

  useEffect(() => {
    let active = true;
    void getGatewayAdminSession()
      .then((session) => {
        if (!active) return;
        setCsrfToken(session.csrf_token);
        setAdminAuthState('authenticated');
        setAdminAuthError(null);
      })
      .catch((error: unknown) => {
        if (!active) return;
        if (error instanceof GatewayApiError && error.status === 401) {
          setAdminAuthState('required');
          return;
        }
        setAdminAuthState('unavailable');
        setAdminAuthError(
          error instanceof Error ? error.message : 'Could not verify the administrator session.'
        );
      });
    return () => {
      active = false;
    };
  }, []);

  // Form states
  const [selectedDelRef, setSelectedDelRef] = useState<string>('');
  const [newOwnerId, setNewOwnerId] = useState('');
  const [newOwnerQuotaMb, setNewOwnerQuotaMb] = useState('500');
  const [newOwnerValidityDuration, setNewOwnerValidityDuration] = useState('2');
  const [newOwnerValidityUnit, setNewOwnerValidityUnit] = useState<DurationUnit>('hours');
  const [delegatorId, setDelegatorId] = useState('phone-test-owner');
  const [delegateeId, setDelegateeId] = useState('phone-test-user');
  const [delegationQuotaMb, setDelegationQuotaMb] = useState('750');
  const [delegationValidityDuration, setDelegationValidityDuration] = useState('2');
  const [delegationValidityUnit, setDelegationValidityUnit] = useState<DurationUnit>('hours');
  const [consumeBytesGb, setConsumeBytesGb] = useState('0.05');
  const [enforcementPoint, setEnforcementPoint] = useState('B1');
  const [gatewayHost, setGatewayHost] = useState('0.0.0.0');
  const [androidProxyHost, setAndroidProxyHost] = useState('');
  const [gatewayPort, setGatewayPort] = useState('8888');
  const [gatewayClientIp, setGatewayClientIp] = useState('');
  const [gatewayEnforcementPoint, setGatewayEnforcementPoint] = useState('B1');
  const [networkInterfaces, setNetworkInterfaces] = useState<GatewayNetworkInterface[]>([]);
  const [isLoadingInterfaces, setIsLoadingInterfaces] = useState(false);
  const [gatewayAction, setGatewayAction] = useState<'starting' | 'stopping' | null>(null);
  const [gatewayMessage, setGatewayMessage] = useState<{ text: string; isError?: boolean } | null>(null);

  // Action status
  const [actionStatus, setActionStatus] = useState<{ msg: string; isError?: boolean } | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const selectedDelegation = delegations?.find((d) => d.delegation_ref === selectedDelRef) || delegations?.[0];
  const accountExpiryPreview = expiryPreview(newOwnerValidityDuration, newOwnerValidityUnit);
  const delegationExpiryPreview = expiryPreview(delegationValidityDuration, delegationValidityUnit);
  // hasManagedGatewayStatus is true when we have *data* (even if the last
  // poll also produced an error — a transient failure must not hide
  // previously-fetched telemetry).
  const hasManagedGatewayStatus = adminAuthState === 'authenticated'
    && managedGateway !== null;
  // The gateway is "running" only when the backend explicitly says so.
  const gatewayIsRunning = hasManagedGatewayStatus
    && managedGateway?.running === true
    && managedGateway.state === 'running';
  const gatewayIsBusy = gatewayAction !== null
    || (hasManagedGatewayStatus && managedGateway?.state === 'stopping');
  const gatewayCanStop = gatewayIsRunning
    || (hasManagedGatewayStatus && (
      managedGateway?.state === 'starting'
      || managedGateway?.state === 'unresponsive'
    ));
  // Status label: show the latest *data* state when available, even if the
  // most-recent poll errored, so the display does not flicker to
  // "Status unavailable" on every transient backend delay.
  const gatewayStatusLabel = adminAuthState === 'checking'
    ? 'Checking administrator session'
    : adminAuthState === 'required'
    ? 'Unauthorized'
    : adminAuthState !== 'authenticated'
    ? 'Status unavailable'
    : managedGateway?.state
    ?? (managedGatewayError ? 'Status unavailable' : 'Checking backend status');
  const gatewayRunDelegation = hasManagedGatewayStatus && managedGateway?.configuration
    ? delegations?.find((d) => d.delegation_ref === managedGateway.configuration?.delegation_ref)
    : undefined;
  const activeGatewaySessions = hasManagedGatewayStatus ? managedGateway?.active_sessions || [] : [];
  const completedSessions = hasManagedGatewayStatus ? managedGateway?.recent_sessions || [] : [];
  const completedSessionPages = Math.max(1, Math.ceil(completedSessions.length / completedSessionPageSize));
  const currentCompletedSessionPage = Math.min(completedSessionPage, completedSessionPages);
  const visibleCompletedSessions = completedSessions.slice(
    (currentCompletedSessionPage - 1) * completedSessionPageSize,
    currentCompletedSessionPage * completedSessionPageSize
  );
  const activeGatewayTotals = activeGatewaySessions.reduce(
    (totals, session) => ({
      uploaded: totals.uploaded + session.upload_forwarded_bytes,
      downloaded: totals.downloaded + session.download_forwarded_bytes,
      authorized: totals.authorized + session.upload_authorized_bytes + session.download_authorized_bytes,
    }),
    { uploaded: 0, downloaded: 0, authorized: 0 }
  );
  const gatewayTransactions = hasManagedGatewayStatus ? transactions?.filter(
    (transaction) =>
      transaction.delegation_ref === managedGateway?.configuration?.delegation_ref
      && transaction.enforcement_point === managedGateway?.configuration?.enforcement_point
  ).slice(0, 5) || [] : [];

  const handleGatewayAdminLogin = async (event: React.FormEvent) => {
    event.preventDefault();
    setAdminAuthError(null);
    try {
      const session = await loginGatewayAdmin(gatewayAdminToken);
      setCsrfToken(session.csrf_token);
      setAdminAuthState('authenticated');
      setGatewayAdminToken('');
      setNetworkInterfaces([]);
      setGatewayMessage(null);
    } catch (error) {
      setAdminAuthError(
        error instanceof Error ? error.message : 'Administrator login failed.'
      );
    } finally {
      setGatewayAdminToken('');
    }
  };

  const handleGatewayAdminLogout = async () => {
    try {
      await logoutGatewayAdmin(csrfToken);
      setCsrfToken('');
      setGatewayAdminToken('');
      setNetworkInterfaces([]);
      setAdminAuthState('required');
      setAdminAuthError(null);
    } catch (error) {
      if (error instanceof GatewayApiError && error.status === 401) {
        setCsrfToken('');
        setAdminAuthState('required');
        setAdminAuthError('Administrator session has expired. Sign in again if access is needed.');
      } else {
        setGatewayMessage({
          text: error instanceof Error ? error.message : 'Could not log out.',
          isError: true,
        });
      }
    }
  };

  const handleRetryAdminSession = async () => {
    setAdminAuthState('checking');
    setAdminAuthError(null);
    try {
      const session = await getGatewayAdminSession();
      setCsrfToken(session.csrf_token);
      setAdminAuthState('authenticated');
    } catch (error) {
      if (error instanceof GatewayApiError && error.status === 401) {
        setAdminAuthState('required');
      } else {
        setAdminAuthState('unavailable');
        setAdminAuthError(
          error instanceof Error ? error.message : 'Could not verify the administrator session.'
        );
      }
    }
  };

  const handleDetectInterfaces = async () => {
    if (adminAuthState !== 'authenticated') {
      setGatewayMessage({ text: 'Administrator authentication is required.', isError: true });
      return;
    }
    setIsLoadingInterfaces(true);
    setGatewayMessage(null);
    try {
      const detected = await getGatewayInterfaces();
      setNetworkInterfaces(detected);
      if (detected.length === 0) {
        setGatewayMessage({ text: 'No active non-loopback IPv4 interfaces were found.' });
      }
    } catch (err) {
      setGatewayMessage({
        text: err instanceof Error ? err.message : 'Could not detect network interfaces.',
        isError: true,
      });
    } finally {
      setIsLoadingInterfaces(false);
    }
  };

  const handleStartGateway = async () => {
    if (adminAuthState !== 'authenticated') {
      setGatewayMessage({ text: 'Administrator authentication is required.', isError: true });
      return;
    }
    if (!selectedDelegation || selectedDelegation.status !== 'active') {
      setGatewayMessage({ text: 'Select an active delegation before starting the M1 gateway.', isError: true });
      return;
    }
    if (!gatewayHost.trim() || !gatewayClientIp.trim() || !isValidPort(gatewayPort)) {
      setGatewayMessage({ text: 'Enter a gateway host, Android client IP, and valid port (1–65535).', isError: true });
      return;
    }
    setGatewayAction('starting');
    setGatewayMessage(null);
    try {
      const status = await startManagedGateway(csrfToken, {
        host: gatewayHost.trim(),
        port: Number(gatewayPort),
        enforcement_point: gatewayEnforcementPoint.trim(),
        client_ip: gatewayClientIp.trim(),
        delegation_ref: selectedDelegation.delegation_ref,
      });
      setGatewayMessage({
        text: `M1 gateway is operational (PID ${status.process_id ?? 'unavailable'}).`,
      });
      await refetchManagedGateway();
    } catch (err) {
      setGatewayMessage({
        text: err instanceof Error ? err.message : 'Could not start the gateway.',
        isError: true,
      });
      await refetchManagedGateway();
    } finally {
      setGatewayAction(null);
    }
  };

  const handleStopGateway = async () => {
    if (adminAuthState !== 'authenticated') {
      setGatewayMessage({ text: 'Administrator authentication is required.', isError: true });
      return;
    }
    setGatewayAction('stopping');
    setGatewayMessage(null);
    try {
      await stopManagedGateway(csrfToken);
      setGatewayMessage({ text: 'The managed M1 gateway has stopped.' });
      await refetchManagedGateway();
    } catch (err) {
      setGatewayMessage({
        text: err instanceof Error ? err.message : 'Could not stop the managed gateway.',
        isError: true,
      });
      await refetchManagedGateway();
    } finally {
      setGatewayAction(null);
    }
  };

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newOwnerId.trim()) {
      setActionStatus({ msg: 'Owner ID is required.', isError: true });
      return;
    }
    if (!isPositiveNumber(newOwnerQuotaMb)) {
      setActionStatus({ msg: 'Quota must be a positive number of MB.', isError: true });
      return;
    }
    if (!isPositiveNumber(newOwnerValidityDuration)) {
      setActionStatus({ msg: 'Validity duration must be a positive number.', isError: true });
      return;
    }
    setIsSubmitting(true);
    setActionStatus(null);
    try {
      const account = await createAccount(
        newOwnerId,
        newOwnerQuotaMb,
        newOwnerValidityDuration,
        newOwnerValidityUnit
      );
      setActionStatus({
        msg: `Account "${newOwnerId}" provisioned with ${newOwnerQuotaMb} MB; expires ${formatExpiryUTC(account.expires_at)}.`,
      });
      setNewOwnerId('');
    } catch (err: any) {
      setActionStatus({ msg: err.message, isError: true });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCreateDelegation = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isPositiveNumber(delegationQuotaMb)) {
      setActionStatus({ msg: 'Delegated quota must be a positive number of MB.', isError: true });
      return;
    }
    if (!isPositiveNumber(delegationValidityDuration)) {
      setActionStatus({ msg: 'Validity duration must be a positive number.', isError: true });
      return;
    }
    setIsSubmitting(true);
    setActionStatus(null);
    try {
      const res = await createDelegation(
        delegatorId,
        delegateeId,
        delegationQuotaMb,
        delegationValidityDuration,
        delegationValidityUnit
      );
      setActionStatus({
        msg: `Delegation created: ${res.delegation_ref}; expires ${formatExpiryUTC(res.expires_at)}.`,
      });
      refetchDels();
    } catch (err: any) {
      setActionStatus({ msg: err.message, isError: true });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleAuthorizeConsumption = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDelegation) return;
    setIsSubmitting(true);
    setActionStatus(null);
    try {
      const res = await requestConsumption(
        selectedDelegation.delegation_ref,
        parseFloat(consumeBytesGb),
        enforcementPoint
      );
      setActionStatus({
        msg: `Authorized: ${formatBytes(res.authorized_bytes)} of ${formatBytes(res.requested_bytes)} (Outcome: ${res.outcome}) in ${res.latency_ms?.toFixed(1)} ms.`,
        isError: res.outcome === 'rejected',
      });
      refetchDels();
      refetchTx();
    } catch (err: any) {
      setActionStatus({ msg: err.message, isError: true });
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleRevoke = async (ref: string) => {
    if (!confirm(`Are you sure you want to revoke delegation ${ref}?`)) return;
    setIsSubmitting(true);
    setActionStatus(null);
    try {
      await revokeDelegation(ref, 'centralized', [enforcementPoint]);
      setActionStatus({ msg: `Delegation ${ref.slice(0, 8)}... successfully revoked.` });
      refetchDels();
    } catch (err: any) {
      setActionStatus({ msg: err.message, isError: true });
    } finally {
      setIsSubmitting(false);
    }
  };

  const delegationColumns: Column<Delegation>[] = [
    {
      key: 'delegation_ref',
      header: 'Delegation Ref',
      render: (d) => (
        <div>
          <button
            onClick={() => setSelectedDelRef(d.delegation_ref)}
            className={`font-mono text-xs font-semibold hover:underline text-left ${
              (selectedDelegation?.delegation_ref === d.delegation_ref) ? 'text-brand-300' : 'text-slate-200'
            }`}
          >
            {d.delegation_ref}
          </button>
          <div className="text-[10px] text-slate-400 mt-0.5">
            {d.delegator_id} &rarr; {d.delegatee_id}
          </div>
        </div>
      ),
    },
    {
      key: 'allocated_quota_bytes',
      header: 'Quota (Alloc / Consumed)',
      render: (d) => (
        <div className="w-36">
          <QuotaProgressBar
            allocatedBytes={d.allocated_quota_bytes}
            consumedBytes={d.consumed_quota_bytes}
            showDetails={false}
          />
          <div className="flex justify-between text-[10px] font-mono text-slate-400 mt-1">
            <span>{formatBytes(d.consumed_quota_bytes)}</span>
            <span>{formatBytes(d.allocated_quota_bytes)}</span>
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (d) => <StatusBadge status={d.status} />,
      sortable: true,
    },
    {
      key: 'expires_at',
      header: 'Expires At',
      render: (d) => <span className="font-mono text-[11px] text-slate-400">{formatDate(d.expires_at)}</span>,
    },
    {
      key: 'actions',
      header: 'Action',
      render: (d) => (
        d.status === 'active' ? (
          <button
            onClick={() => handleRevoke(d.delegation_ref)}
            disabled={isSubmitting}
            className="px-2 py-1 bg-rose-950/60 hover:bg-rose-900 border border-rose-800/40 text-rose-300 rounded text-[11px] font-mono flex items-center gap-1 transition-colors"
          >
            <Ban className="w-3 h-3" />
            Revoke
          </button>
        ) : (
          <span className="text-[10px] font-mono text-slate-500 italic">No action</span>
        )
      ),
    },
  ];

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-emerald-950 border border-emerald-800 text-emerald-300">
              Fully Implemented
            </span>
            <span className="text-xs text-slate-400 font-mono">Mechanism 1: Centralized Accounting</span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight text-white mt-1">
            Mechanism 1 — Centralized Quota Management
          </h2>
          <p className="text-xs text-slate-400 mt-0.5">
            Every access request or traffic chunk is synchronously authorized against PostgreSQL using row-level locking (<code className="text-slate-300 font-mono">FOR UPDATE</code>).
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => {
              refetchDels();
              refetchTx();
              setHistoryRefreshSignal((current) => current + 1);
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-800 hover:bg-slate-800 text-slate-300 transition-colors"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh Tables
          </button>
        </div>
      </div>

      {/* Action Notification Banner */}
      {actionStatus && (
        <div
          className={`p-3.5 rounded-xl border text-xs font-mono flex items-center justify-between ${
            actionStatus.isError
              ? 'bg-rose-950/70 border-rose-800 text-rose-200'
              : 'bg-emerald-950/70 border-emerald-800 text-emerald-200'
          }`}
        >
          <span>{actionStatus.msg}</span>
          <button onClick={() => setActionStatus(null)} className="text-slate-400 hover:text-white font-bold ml-2">
            &times;
          </button>
        </div>
      )}

      {/* Mechanism Architecture Card */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-3">
        <div className="flex items-center gap-2 text-brand-300 font-semibold text-sm">
          <Info className="w-4 h-4" />
          Enforcement Semantics & Trade-offs
        </div>
        <p className="text-xs text-slate-300 leading-relaxed">
          Centralized Quota Management provides <strong>strict quota bounds (0% overshoot)</strong> and <strong>instant revocation (0 ms propagation delay)</strong> because no state is retained locally at edge enforcement points. However, every forwarded packet chunk or authorization call incurs a round-trip network hop to PostgreSQL, creating coordination bottlenecks under high concurrency or cross-domain latency.
        </p>
      </div>

      {/* Interactive Controls Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Create Quota Account */}
        <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <div className="flex items-center gap-2 text-white font-semibold text-sm">
            <PlusCircle className="w-4 h-4 text-brand-400" />
            Provision Quota Account
          </div>
          <form onSubmit={handleCreateAccount} className="space-y-3 text-xs">
            <div>
              <label className="block text-slate-400 mb-1 font-mono">Owner Identifier</label>
              <input
                type="text"
                value={newOwnerId}
                onChange={(e) => setNewOwnerId(e.target.value)}
                placeholder="e.g. phone-test-owner"
                required
                className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1 font-mono">Initial Quota (MB)</label>
              <input
                type="number"
                step="any"
                min="0"
                value={newOwnerQuotaMb}
                onChange={(e) => setNewOwnerQuotaMb(e.target.value)}
                required
                className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
              />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Validity Duration</label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  value={newOwnerValidityDuration}
                  onChange={(e) => setNewOwnerValidityDuration(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Unit</label>
                <select
                  value={newOwnerValidityUnit}
                  onChange={(e) => {
                    if (isDurationUnit(e.target.value)) setNewOwnerValidityUnit(e.target.value);
                  }}
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                >
                  <option value="minutes">Minutes</option>
                  <option value="hours">Hours</option>
                  <option value="days">Days</option>
                </select>
              </div>
            </div>
            <p className="text-[11px] text-slate-400">
              {isPositiveNumber(newOwnerQuotaMb) && accountExpiryPreview
                ? `Quota: ${newOwnerQuotaMb} MB · Valid for ${newOwnerValidityDuration} ${newOwnerValidityUnit} · Expires ${accountExpiryPreview} UTC`
                : 'Enter a positive quota and validity duration.'}
            </p>
            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full py-2 bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white rounded-lg font-medium transition-colors"
            >
              Provision Account
            </button>
          </form>
        </div>

        {/* Create Delegation */}
        <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <div className="flex items-center gap-2 text-white font-semibold text-sm">
            <Layers className="w-4 h-4 text-brand-400" />
            Create Entitlement Delegation
          </div>
          <form onSubmit={handleCreateDelegation} className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Delegator ID</label>
                <input
                  type="text"
                  value={delegatorId}
                  onChange={(e) => setDelegatorId(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Delegatee ID</label>
                <input
                  type="text"
                  value={delegateeId}
                  onChange={(e) => setDelegateeId(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
            </div>
            <div>
              <label className="block text-slate-400 mb-1 font-mono">Quota (MB)</label>
              <input
                type="number"
                step="any"
                min="0"
                value={delegationQuotaMb}
                onChange={(e) => setDelegationQuotaMb(e.target.value)}
                required
                className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
              />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Validity Duration</label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  value={delegationValidityDuration}
                  onChange={(e) => setDelegationValidityDuration(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Unit</label>
                <select
                  value={delegationValidityUnit}
                  onChange={(e) => {
                    if (isDurationUnit(e.target.value)) setDelegationValidityUnit(e.target.value);
                  }}
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                >
                  <option value="minutes">Minutes</option>
                  <option value="hours">Hours</option>
                  <option value="days">Days</option>
                </select>
              </div>
            </div>
            <p className="text-[11px] text-slate-400">
              {isPositiveNumber(delegationQuotaMb) && delegationExpiryPreview
                ? `Quota: ${delegationQuotaMb} MB · Valid for ${delegationValidityDuration} ${delegationValidityUnit} · Expires ${delegationExpiryPreview} UTC (may be earlier if the account expires first)`
                : 'Enter a positive quota and validity duration.'}
            </p>
            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full py-2 bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white rounded-lg font-medium transition-colors"
            >
              Delegate Quota
            </button>
          </form>
        </div>

        {/* Test Central Consumption Request */}
        <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <div className="flex items-center gap-2 text-white font-semibold text-sm">
            <Zap className="w-4 h-4 text-emerald-400" />
            Test Central Authorization
          </div>
          <form onSubmit={handleAuthorizeConsumption} className="space-y-3 text-xs">
            <div>
              <label className="block text-slate-400 mb-1 font-mono">Target Delegation</label>
              <select
                value={selectedDelegation?.delegation_ref || ''}
                onChange={(e) => setSelectedDelRef(e.target.value)}
                className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
              >
                {delegations?.map((d) => (
                  <option key={d.delegation_ref} value={d.delegation_ref}>
                    {d.delegation_ref.slice(0, 12)}... ({d.status}, rem: {formatBytes(Math.max(0, d.allocated_quota_bytes - d.consumed_quota_bytes))})
                  </option>
                ))}
              </select>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Request (GB)</label>
                <input
                  type="number"
                  step="0.01"
                  min="0.001"
                  value={consumeBytesGb}
                  onChange={(e) => setConsumeBytesGb(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1 font-mono">Enforcement</label>
                <input
                  type="text"
                  value={enforcementPoint}
                  onChange={(e) => setEnforcementPoint(e.target.value)}
                  required
                  className="w-full px-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none focus:border-brand-500"
                />
              </div>
            </div>
            <button
              type="submit"
              disabled={isSubmitting || !selectedDelegation}
              className="w-full py-2 bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white rounded-lg font-medium transition-colors"
            >
              Simulate Authorize Request
            </button>
          </form>
        </div>
      </div>

      <section className="glass-card rounded-xl p-4 border shadow-lg space-y-3">
        <div className="flex flex-col lg:flex-row lg:items-start lg:justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 text-white font-semibold">
              <Wifi className="w-4 h-4 text-brand-400" />
              Live Gateway Control
              <span className="rounded border border-brand-800 bg-brand-950 px-2 py-0.5 text-[10px] font-mono text-brand-300">
                M1 ONLY
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Start or stop the managed centralized proxy. M2 and M3 mobile gateway enforcement is not implemented.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <StatusBadge status={gatewayIsRunning ? 'running' : gatewayStatusLabel} variant="system" />
            {gatewayIsRunning && (
              <span className="text-xs font-mono text-slate-400">
                PID {managedGateway?.process_id ?? 'unavailable'}
              </span>
            )}
          </div>
        </div>

        {adminAuthState === 'required' && (
          <form
            onSubmit={handleGatewayAdminLogin}
            className="rounded-lg border border-amber-800/50 bg-amber-950/30 p-3 text-xs text-amber-100"
          >
            <div className="font-semibold">Local administrator sign-in required</div>
            <p className="mt-1 text-amber-100/80">
              Enter the backend-configured administrator token from this computer. It is sent only to the backend
              to establish an expiring HttpOnly session.
            </p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <input
                type="password"
                autoComplete="off"
                value={gatewayAdminToken}
                onChange={(event) => setGatewayAdminToken(event.target.value)}
                placeholder="Backend administrator token"
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 font-mono text-sm text-slate-200 focus:border-brand-500 focus:outline-none"
              />
              <button
                type="submit"
                disabled={!gatewayAdminToken}
                className="rounded-lg bg-brand-700 px-4 py-2 font-semibold text-white hover:bg-brand-600 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Sign in
              </button>
            </div>
            {adminAuthError && (
              <p className="mt-2 text-rose-200">{adminAuthError}</p>
            )}
          </form>
        )}
        {adminAuthState === 'checking' && (
          <div className="rounded-lg border border-slate-700 bg-slate-900/70 p-3 text-xs text-slate-300">
            Restoring the local administrator session…
          </div>
        )}
        {adminAuthState === 'unavailable' && (
          <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-800 bg-rose-950/50 p-3 text-xs text-rose-200">
            <span>
              Status unavailable. Could not verify administrator authentication: {adminAuthError || 'backend unavailable'}
            </span>
            <button
              type="button"
              onClick={handleRetryAdminSession}
              className="shrink-0 rounded border border-rose-700 px-3 py-1.5 hover:bg-rose-900/60"
            >
              Retry
            </button>
          </div>
        )}
        {adminAuthState === 'authenticated' && (
          <div className="flex items-center justify-between gap-3 rounded-lg border border-emerald-800/50 bg-emerald-950/30 p-3 text-xs text-emerald-200">
            <span>Administrator session active. Gateway execution continues independently of this page.</span>
            <button
              type="button"
              onClick={handleGatewayAdminLogout}
              className="gateway-logout-button shrink-0 rounded border border-rose-700 bg-white px-3 py-1.5 text-rose-800 hover:bg-rose-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-rose-700"
            >
              Log out
            </button>
          </div>
        )}

        {gatewayMessage && (
          <div className={`rounded-lg border p-3 text-xs font-mono ${
            gatewayMessage.isError
              ? 'border-rose-800 bg-rose-950/50 text-rose-200'
              : 'border-emerald-800 bg-emerald-950/50 text-emerald-200'
          }`}>
            {gatewayMessage.text}
          </div>
        )}
        {managedGatewayError && adminAuthState === 'authenticated' && (
          <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-800 bg-rose-950/50 p-3 text-xs text-rose-200">
            <span>
              Status unavailable. Gateway status could not be retrieved: {managedGatewayError.message}
              {' '}Check the backend/process error and retry; this is not confirmation that the gateway is stopped.
            </span>
            <button
              type="button"
              onClick={() => void refetchManagedGateway()}
              className="shrink-0 rounded border border-rose-700 px-3 py-1.5 hover:bg-rose-900/60"
            >
              Retry status
            </button>
          </div>
        )}

        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div className="space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-end gap-2">
              <div className="flex-1">
                <label className="mb-1 block text-slate-400 font-mono text-xs">Detected laptop interfaces</label>
                <select
                  defaultValue=""
                  onChange={(event) => {
                    const selectedInterface = networkInterfaces.find(
                      (item) => item.ip_address === event.target.value
                    );
                    if (selectedInterface) {
                      setGatewayHost(selectedInterface.ip_address);
                      setAndroidProxyHost(selectedInterface.ip_address);
                    }
                  }}
                  disabled={adminAuthState !== 'authenticated' || isLoadingInterfaces}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
                >
                  <option value="">Select a detected interface/IP</option>
                  {networkInterfaces.map((item) => (
                    <option key={`${item.name}-${item.ip_address}`} value={item.ip_address}>
                      {item.name} — {item.ip_address}
                    </option>
                  ))}
                </select>
              </div>
              <button
                type="button"
                onClick={handleDetectInterfaces}
                disabled={adminAuthState !== 'authenticated' || isLoadingInterfaces}
                className="inline-flex items-center justify-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${isLoadingInterfaces ? 'animate-spin' : ''}`} />
                Detect interfaces
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-slate-400 font-mono text-xs">Gateway bind host</label>
                <input
                  value={gatewayHost}
                  onChange={(event) => setGatewayHost(event.target.value)}
                  placeholder="Choose a detected IP or enter a bind address"
                  disabled={gatewayIsBusy || gatewayIsRunning}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none disabled:opacity-60"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400 font-mono text-xs">Android proxy hostname</label>
                <input
                  value={androidProxyHost}
                  onChange={(event) => setAndroidProxyHost(event.target.value)}
                  placeholder="Select laptop hotspot interface or enter IP"
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label className="mb-1 block text-slate-400 font-mono text-xs">Allowed Android client IP</label>
                <input
                  value={gatewayClientIp}
                  onChange={(event) => setGatewayClientIp(event.target.value)}
                  placeholder="Detect on the phone's Wi-Fi details"
                  disabled={gatewayIsBusy || gatewayIsRunning}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none disabled:opacity-60"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400 font-mono text-xs">Gateway port</label>
                <input
                  type="number"
                  min="1"
                  max="65535"
                  step="1"
                  value={gatewayPort}
                  onChange={(event) => setGatewayPort(event.target.value)}
                  disabled={gatewayIsBusy || gatewayIsRunning}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none disabled:opacity-60"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400 font-mono text-xs">Enforcement point</label>
                <input
                  value={gatewayEnforcementPoint}
                  onChange={(event) => setGatewayEnforcementPoint(event.target.value)}
                  disabled={gatewayIsBusy || gatewayIsRunning}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none disabled:opacity-60"
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block text-slate-400 font-mono text-xs">M1 delegation</label>
              <select
                value={selectedDelegation?.delegation_ref || ''}
                onChange={(event) => setSelectedDelRef(event.target.value)}
                disabled={gatewayIsBusy || gatewayIsRunning}
                className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-xs text-slate-200 focus:border-brand-500 focus:outline-none disabled:opacity-60"
              >
                <option value="">Select an existing delegation</option>
                {delegations?.map((delegation) => (
                  <option key={delegation.delegation_ref} value={delegation.delegation_ref}>
                    {delegation.delegation_ref} · {delegation.status} · remaining {formatBytes(delegation.remaining_bytes)}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex flex-col sm:flex-row gap-2">
              <button
                type="button"
                onClick={handleStartGateway}
                disabled={
                  gatewayIsBusy
                  || gatewayIsRunning
                  || !hasManagedGatewayStatus
                  || managedGateway?.state !== 'stopped'
                  || !selectedDelegation
                  || selectedDelegation.status !== 'active'
                  || !gatewayHost.trim()
                  || !gatewayClientIp.trim()
                  || !gatewayEnforcementPoint.trim()
                  || !isValidPort(gatewayPort)
                }
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg bg-emerald-700 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-600 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Play className="h-4 w-4" />
                {gatewayAction === 'starting' ? 'Starting…' : 'Start Gateway'}
              </button>
              <button
                type="button"
                onClick={handleStopGateway}
                disabled={!gatewayCanStop || gatewayIsBusy || !hasManagedGatewayStatus}
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg border border-rose-800 bg-rose-950/60 px-4 py-2.5 text-sm font-semibold text-rose-200 hover:bg-rose-900/70 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Square className="h-4 w-4" />
                {gatewayAction === 'stopping' ? 'Stopping…' : 'Stop Gateway'}
              </button>
            </div>
          </div>

          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[11px] uppercase tracking-wide text-slate-500">Managed process</div>
                <div className="mt-1 font-mono text-sm text-slate-200">
                  {gatewayIsRunning ? `PID ${managedGateway?.process_id}` : gatewayStatusLabel}
                </div>
                {gatewayIsRunning && managedGateway?.configuration && (
                  <div className="mt-1 break-all font-mono text-[10px] text-slate-400">
                    {managedGateway.configuration.host}:{managedGateway.configuration.port}
                  </div>
                )}
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[11px] uppercase tracking-wide text-slate-500">Delegation / revocation</div>
                <div className="mt-1 text-sm text-slate-200">
                  {gatewayRunDelegation?.status || 'Not available'}
                </div>
                {gatewayRunDelegation && (
                  <div className="mt-1 font-mono text-[10px] text-slate-400">
                    Remaining {formatBytes(gatewayRunDelegation.remaining_bytes)}
                    {gatewayRunDelegation.revoked_at ? ` · revoked ${formatDate(gatewayRunDelegation.revoked_at)}` : ''}
                  </div>
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[10px] uppercase text-slate-500">Active sessions</div>
                <div className="mt-1 font-mono text-lg text-white">
                  {hasManagedGatewayStatus ? activeGatewaySessions.length : '—'}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[10px] uppercase text-slate-500">Active upload</div>
                <div className="mt-1 font-mono text-sm text-white">
                  {hasManagedGatewayStatus ? formatBytes(activeGatewayTotals.uploaded) : '—'}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[10px] uppercase text-slate-500">Active download</div>
                <div className="mt-1 font-mono text-sm text-white">
                  {hasManagedGatewayStatus ? formatBytes(activeGatewayTotals.downloaded) : '—'}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="text-[10px] uppercase text-slate-500">Active authorized</div>
                <div className="mt-1 font-mono text-sm text-white">
                  {hasManagedGatewayStatus ? formatBytes(activeGatewayTotals.authorized) : '—'}
                </div>
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
                <Activity className="h-3.5 w-3.5 text-brand-400" />
                Measured active-session authorization
              </div>
              <div className="mt-2 text-xs text-slate-400">
                {hasManagedGatewayStatus
                  ? `${formatBytes(activeGatewayTotals.authorized)} authorized bytes in active sessions.`
                  : 'Active-session measurements are unavailable until gateway status is confirmed.'}
              </div>
              <div className="mt-2 space-y-1">
                {activeGatewaySessions.map((session) => (
                  <div key={session.session_id} className="break-all font-mono text-[10px] text-slate-400">
                    {session.client_ip} → {session.destination_host} · upload {formatBytes(session.upload_forwarded_bytes)}
                    {' '}· download {formatBytes(session.download_forwarded_bytes)}
                    {' '}· authorized {formatBytes(session.upload_authorized_bytes + session.download_authorized_bytes)}
                  </div>
                ))}
                {hasManagedGatewayStatus && activeGatewaySessions.length === 0 && (
                  <div className="text-[11px] text-slate-500">No active proxied client sessions currently measured.</div>
                )}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
              <div className="mb-2 text-xs font-semibold text-slate-200">Cumulative run traffic</div>
              {hasManagedGatewayStatus && managedGateway?.cumulative_traffic ? (
                <div className="grid grid-cols-2 gap-2 text-xs text-slate-400 sm:grid-cols-4">
                  <div>Upload <span className="font-mono text-white">{formatBytes(managedGateway.cumulative_traffic.uploaded_bytes)}</span></div>
                  <div>Download <span className="font-mono text-white">{formatBytes(managedGateway.cumulative_traffic.downloaded_bytes)}</span></div>
                  <div>Forwarded <span className="font-mono text-white">{formatBytes(managedGateway.cumulative_traffic.forwarded_bytes)}</span></div>
                  <div>Authorized <span className="font-mono text-white">{formatBytes(managedGateway.cumulative_traffic.authorized_bytes)}</span></div>
                </div>
              ) : (
                <div className="text-xs text-slate-500">Cumulative counters unavailable until gateway status is confirmed.</div>
              )}
              <div className="mt-2 text-[10px] text-slate-500">
                Includes completed sessions and current active-session bytes; it is separate from the active-session measurements above.
              </div>
            </div>


          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
            <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
              <div className="mb-2 text-xs font-semibold text-slate-200">Recent M1 authorization outcomes</div>
              <div className="space-y-1">
                {gatewayTransactions.map((transaction) => (
                  <div key={transaction.transaction_ref} className="flex items-center justify-between gap-3 text-[11px]">
                    <span className="font-mono text-slate-400">
                      {formatDate(transaction.created_at)} · {formatBytes(transaction.authorized_bytes)} / {formatBytes(transaction.requested_bytes)}
                    </span>
                    <StatusBadge status={transaction.outcome} variant="outcome" />
                  </div>
                ))}
                {gatewayTransactions.length === 0 && (
                  <div className="text-[11px] text-slate-500">
                    {loadingTx
                      ? 'Loading saved M1 authorization outcomes…'
                      : transactionsError
                      ? `Authorization outcomes unavailable: ${transactionsError.message}`
                      : 'No M1 authorization records for this gateway delegation yet.'}
                  </div>
                )}
              </div>
            </div>

            {gatewayIsRunning && (
              <details className="group rounded-lg border border-blue-800/50 bg-blue-950/30 p-3 text-xs text-blue-100">
                <summary className="flex cursor-pointer list-none items-center gap-2 font-semibold [&::-webkit-details-marker]:hidden">
                  <Radio className="h-3.5 w-3.5" />
                  Android Wi-Fi proxy setup
                  <span className="ml-auto text-[11px] text-blue-200/70 group-open:hidden">Show instructions ▾</span>
                  <span className="ml-auto hidden text-[11px] text-blue-200/70 group-open:inline">Hide instructions ▴</span>
                </summary>
                <ol className="mt-2 list-decimal space-y-1 pl-4 text-blue-100/80">
                  <li>Connect Android to the laptop’s Mobile Hotspot.</li>
                  <li>Edit that Wi-Fi network’s proxy settings and choose <strong>Manual</strong>.</li>
                  <li>Set hostname to <code className="font-mono">{androidProxyHost || 'the detected laptop hotspot IP'}</code> and port to <code className="font-mono">{managedGateway?.configuration?.port}</code>.</li>
                  <li>Save, then generate ordinary HTTP/HTTPS traffic from an app that honors the Wi-Fi proxy.</li>
                </ol>
                <p className="mt-2 text-[11px] text-blue-100/70">
                  Only traffic actually routed through this proxy is quota-enforced. This does not control all Android
                  internet traffic, VPN traffic, UDP, or applications that bypass the configured proxy.
                </p>
              </details>
            )}

        </div>

        <div className="space-y-4">
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
              <div className="mb-2 text-xs font-semibold text-slate-200">Recent managed gateway logs</div>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] text-slate-400">
                {hasManagedGatewayStatus && managedGateway?.recent_logs?.length
                  ? managedGateway.recent_logs.join('\n')
                  : hasManagedGatewayStatus
                  ? 'No managed gateway log entries are available.'
                  : 'Gateway logs unavailable until status is confirmed.'}
              </pre>
            </div>
            {hasManagedGatewayStatus && (
              <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                  <div className="text-xs font-semibold text-slate-200">
                    Completed sessions ({managedGateway?.completed_session_count ?? 0} in this run)
                  </div>
                  <span className="text-[10px] text-slate-400 font-mono">
                    {completedSessions.length} available in recent history
                  </span>
                </div>
                <div className="overflow-x-auto rounded border border-slate-800">
                  <table className="w-full min-w-[570px] text-left text-[11px]">
                    <thead className="bg-slate-950/80 text-slate-400">
                      <tr>
                        <th className="px-2 py-2 font-medium">Closed / started</th>
                        <th className="px-2 py-2 font-medium">Client</th>
                        <th className="px-2 py-2 font-medium text-right">Upload</th>
                        <th className="px-2 py-2 font-medium text-right">Download</th>
                        <th className="px-2 py-2 font-medium">Termination</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70 font-mono text-slate-300">
                      {visibleCompletedSessions.map((session) => (
                        <tr key={session.session_id} className="hover:bg-slate-800/40">
                          <td className="px-2 py-1.5 whitespace-nowrap">{session.closed_at || session.started_at || 'N/A'}</td>
                          <td className="px-2 py-1.5 whitespace-nowrap">{session.client_ip}</td>
                          <td className="px-2 py-1.5 text-right whitespace-nowrap">{formatBytes(session.upload_forwarded_bytes ?? 0)}</td>
                          <td className="px-2 py-1.5 text-right whitespace-nowrap">{formatBytes(session.download_forwarded_bytes ?? 0)}</td>
                          <td className="px-2 py-1.5 break-words">{session.termination_reason || 'N/A'}</td>
                        </tr>
                      ))}
                      {completedSessions.length === 0 && (
                        <tr><td colSpan={5} className="px-2 py-4 text-center text-slate-500">No completed gateway sessions in recent history.</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
                {completedSessions.length > completedSessionPageSize && (
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="font-mono text-slate-400">
                      Showing {(currentCompletedSessionPage - 1) * completedSessionPageSize + 1}–{Math.min(currentCompletedSessionPage * completedSessionPageSize, completedSessions.length)} of {completedSessions.length}
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      <button type="button" disabled={currentCompletedSessionPage === 1}
                        onClick={() => setCompletedSessionPage(currentCompletedSessionPage - 1)}
                        className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40">Previous</button>
                      {Array.from({ length: completedSessionPages }, (_, index) => index + 1)
                        .filter((page) => page === 1 || page === completedSessionPages || Math.abs(page - currentCompletedSessionPage) <= 1)
                        .map((page, index, pages) => (
                          <React.Fragment key={page}>
                            {index > 0 && page - pages[index - 1] > 1 && <span className="px-1 text-slate-500">…</span>}
                            <button type="button" onClick={() => setCompletedSessionPage(page)}
                              aria-label={`Completed sessions page ${page}`}
                              aria-current={page === currentCompletedSessionPage ? 'page' : undefined}
                              className={`min-w-7 rounded border px-2 py-1 ${page === currentCompletedSessionPage ? 'border-brand-500 bg-brand-900/40 text-brand-200' : 'border-slate-700 text-slate-300 hover:bg-slate-800'}`}>{page}</button>
                          </React.Fragment>
                        ))}
                      <button type="button" disabled={currentCompletedSessionPage === completedSessionPages}
                        onClick={() => setCompletedSessionPage(currentCompletedSessionPage + 1)}
                        className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40">Next</button>
                    </div>
                  </div>
                )}
                {(managedGateway?.completed_session_count ?? 0) > completedSessions.length && (
                  <p className="mt-2 text-[10px] text-slate-500">The backend currently exposes only recent sessions. Pagination covers these available records, not the full run history.</p>
                )}
              </div>
            )}
        </div>
      </section>

      {/* Delegations Table */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Central Entitlement Delegations</h3>
            <p className="text-xs text-slate-400">All registered delegation grants and their real consumption state</p>
          </div>
          <span className="text-xs font-mono text-slate-400 bg-slate-900 px-2 py-0.5 rounded border border-slate-800">
            {delegations?.length || 0} delegations
          </span>
        </div>

        <DataTable
          data={delegations || []}
          maxRows={50}
          paginate
          columns={delegationColumns}
          keyExtractor={(d) => d.delegation_ref}
          emptyMessage="No delegations created in database"
          searchFilter={(d, q) =>
            d.delegation_ref.toLowerCase().includes(q) ||
            d.delegator_id.toLowerCase().includes(q) ||
            d.delegatee_id.toLowerCase().includes(q)
          }
        />
      </div>

      {/* Authorization History */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Enforcement Transactions Log</h3>
            <p className="text-xs text-slate-400">Complete, newest-first audit history (<code className="text-slate-300 font-mono">consumption_transactions</code>)</p>
          </div>
        </div>

        <AuthorizationHistoryTable refreshSignal={historyRefreshSignal} />
      </div>
    </div>
  );
};
