import React, { useEffect, useState } from 'react';
import {
  Layers,
  Shield,
  RefreshCw,
  PlusCircle,
  Database,
  ArrowRightLeft,
  AlertTriangle,
  Info,
  Server,
} from 'lucide-react';
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, Legend } from 'recharts';
import { usePolling } from '../hooks/usePolling';
import {
  getPartitions,
  getDelegations,
  allocateM2Partition,
  syncM2Partition,
  revokeM2Delegation,
  formatBytes,
  formatDate,
  getGatewayAdminSession,
  loginGatewayAdmin,
  logoutGatewayAdmin,
  getGatewayInterfaces,
  getManagedGatewayStatus,
  startManagedGateway,
  stopManagedGateway,
  GatewayApiError,
} from '../services/api';
import { StatusBadge } from '../components/StatusBadge';
import { QuotaProgressBar } from '../components/QuotaProgressBar';
import { DataTable, Column } from '../components/DataTable';
import { QuotaPartition } from '../types';

export const MechanismPartitionPage: React.FC = () => {
  const { data: partitions, loading, refetch: refetchPartitions } = usePolling(getPartitions, 3000);
  const { data: delegations } = usePolling(getDelegations, 3000);
  const {
    data: m2ManagedGateway,
    error: m2ManagedGatewayError,
    refetch: refetchM2ManagedGateway,
  } = usePolling(getManagedGatewayStatus, 5000);

  const [simDelegationRef, setSimDelegationRef] = useState('');
  const [simEnforcementPoint, setSimEnforcementPoint] = useState('B1');
  const [simPartitionGb, setSimPartitionGb] = useState('0.5');
  const [m2GatewayHost, setM2GatewayHost] = useState('');
  const [m2GatewayPort, setM2GatewayPort] = useState('8888');
  const [m2ClientIp, setM2ClientIp] = useState('');
  const [m2EnforcementPoint, setM2EnforcementPoint] = useState('');
  const [m2DelegationRef, setM2DelegationRef] = useState('');
  const [m2AllocationDelegationRef, setM2AllocationDelegationRef] = useState('');
  const [m2AllocationEnforcementPoint, setM2AllocationEnforcementPoint] = useState('');
  const [m2PartitionQuotaMb, setM2PartitionQuotaMb] = useState('100');

  const [m2AllocatingPartition, setM2AllocatingPartition] = useState(false);

  const [m2AllocationMessage, setM2AllocationMessage] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);
  const [m2AdminAuthState, setM2AdminAuthState] = useState<
    'checking' | 'required' | 'authenticated' | 'unavailable'
  >('checking');

  const [m2AdminToken, setM2AdminToken] = useState('');
  const [m2CsrfToken, setM2CsrfToken] = useState('');
  const [m2AdminAuthError, setM2AdminAuthError] = useState<string | null>(null);
  const [m2NetworkInterfaces, setM2NetworkInterfaces] = useState<
  { name: string; ip_address: string }[]
  >([]);

  const [m2LoadingInterfaces, setM2LoadingInterfaces] = useState(false);
  const [m2Revoking, setM2Revoking] = useState(false);
  const [m2GatewayAction, setM2GatewayAction] = useState<
  'starting' | 'stopping' | null
  >(null);

  const [m2GatewayMessage, setM2GatewayMessage] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);
  // Restore the existing gateway administrator session
  useEffect(() => {
    let cancelled = false;

    const checkAdminSession = async () => {
      try {
        const session = await getGatewayAdminSession();

        if (!cancelled) {
          setM2CsrfToken(session.csrf_token);
          setM2AdminAuthState('authenticated');
          setM2AdminAuthError(null);
        }
      } catch (error) {
        if (cancelled) return;

        if (error instanceof GatewayApiError && error.status === 401) {
          setM2AdminAuthState('required');
        } else {
          setM2AdminAuthState('unavailable');
          setM2AdminAuthError(
            error instanceof Error
              ? error.message
              : 'Could not verify administrator session.'
          );
        }
      }
    };

    void checkAdminSession();

    return () => {
      cancelled = true;
    };
  }, []);
const m2GatewayIsRunning = m2ManagedGateway?.running === true;

const m2GatewayIsBusy = m2GatewayAction !== null;
const m2ActiveGatewayMechanism =
  m2ManagedGateway?.configuration?.mechanism;
// Check whether the running gateway belongs to Mechanism 2
const m2GatewayIsActive =
  m2GatewayIsRunning && m2ActiveGatewayMechanism === 'M2';

// Prevent M2 controls from interfering with an active M1 gateway
const m1GatewayIsActive =
  m2GatewayIsRunning && m2ActiveGatewayMechanism === 'M1';
const handleM2AdminLogin = async (e: React.FormEvent) => {
  e.preventDefault();
  setM2AdminAuthError(null);

  try {
    const session = await loginGatewayAdmin(m2AdminToken);
    setM2CsrfToken(session.csrf_token);
    setM2AdminAuthState('authenticated');
    setM2AdminAuthError(null);
  } catch (error) {
    setM2AdminAuthState('required');
    setM2AdminAuthError(
      error instanceof Error
        ? error.message
        : 'Administrator login failed.'
    );
  } finally {
    setM2AdminToken('');
  }
};
const handleM2AdminLogout = async () => {
  try {
    await logoutGatewayAdmin(m2CsrfToken);

    setM2CsrfToken('');
    setM2AdminToken('');
    setM2NetworkInterfaces([]);
    setM2AdminAuthState('required');
    setM2AdminAuthError(null);
  } catch (error) {
    if (error instanceof GatewayApiError && error.status === 401) {
      setM2CsrfToken('');
      setM2AdminAuthState('required');
      setM2AdminAuthError('Administrator session has expired.');
    } else {
      setM2GatewayMessage({
        text: error instanceof Error
          ? error.message
          : 'Could not log out.',
        isError: true,
      });
    }
  }
};
const handleM2DetectInterfaces = async () => {
  if (m2AdminAuthState !== 'authenticated') {
    setM2GatewayMessage({
      text: 'Administrator authentication is required.',
      isError: true,
    });
    return;
  }

  setM2LoadingInterfaces(true);
  setM2GatewayMessage(null);

  try {
    const interfaces = await getGatewayInterfaces();
    setM2NetworkInterfaces(interfaces);

    if (interfaces.length === 0) {
      setM2GatewayMessage({
        text: 'No active network interfaces were detected.',
      });
    }
  } catch (error) {
    setM2GatewayMessage({
      text: error instanceof Error
        ? error.message
        : 'Could not detect network interfaces.',
      isError: true,
    });
  } finally {
    setM2LoadingInterfaces(false);
  }
};
const handleM2AllocatePartition = async () => {
  setM2AllocationMessage(null);

  const quotaMb = Number(m2PartitionQuotaMb);
  const quotaBytes = Math.round(quotaMb * 1_000_000);

  if (!m2AllocationDelegationRef || !m2AllocationEnforcementPoint.trim()) {
    setM2AllocationMessage({
      text: 'Select a delegation for the new partition and enter an enforcement point.',
      isError: true,
    });
    return;
  }

  if (!Number.isSafeInteger(quotaBytes) || quotaBytes <= 0) {
    setM2AllocationMessage({
      text: 'Enter a valid partition quota greater than zero.',
      isError: true,
    });
    return;
  }

  setM2AllocatingPartition(true);

  try {
    await allocateM2Partition(
      m2AllocationDelegationRef,
      m2AllocationEnforcementPoint.trim(),
      quotaBytes,
      m2CsrfToken
    );
    await refetchPartitions();
    setM2AllocationMessage({
      text: 'M2 partition allocated and activated successfully.',
    });
  } catch (error) {
    setM2AllocationMessage({
      text:
        error instanceof Error
          ? error.message
          : 'Failed to allocate M2 partition.',
      isError: true,
    });
  } finally {
    setM2AllocatingPartition(false);
  }
};

const handleM2SyncPartition = async () => {
  if (!m2DelegationRef || !m2EnforcementPoint) {
    alert('Please select an M2 partition first.');
    return;
  }

  try {
    const result = await syncM2Partition(
      m2DelegationRef,
      m2EnforcementPoint,
      m2CsrfToken
    );

    await refetchPartitions();

    alert(
      `M2 synchronization successful!\n` +
      `Consumed: ${(result.local_consumed_quota_bytes / 1_000_000).toFixed(2)} MB\n` +
      `Transactions synchronized: ${result.transactions_synchronized}`
    );
  } catch (error) {
    alert(
      error instanceof Error
        ? error.message
        : 'M2 synchronization failed.'
    );
  }
};

const handleM2StartGateway = async () => {
  if (m2AdminAuthState !== 'authenticated') {
    setM2GatewayMessage({
      text: 'Administrator authentication is required.',
      isError: true,
    });
    return;
  }

  if (m2GatewayIsRunning || m2GatewayIsBusy || m2ManagedGatewayError) {
    setM2GatewayMessage({
      text: 'Gateway is already running, busy, or its status is unavailable.',
      isError: true,
    });
    return;
  }

  const port = Number(m2GatewayPort);

  if (
    !m2GatewayHost.trim() ||
    !m2ClientIp.trim() ||
    !m2EnforcementPoint.trim() ||
    !m2DelegationRef.trim() ||
    !Number.isInteger(port) ||
    port < 1 ||
    port > 65535
  ) {
    setM2GatewayMessage({
      text: 'Provide a gateway host, Android client IP, valid port, and M2 partition.',
      isError: true,
    });
    return;
  }

  const selectedPartition = partitions?.find(
    (p) =>
      p.delegation_ref === m2DelegationRef &&
      p.enforcement_point === m2EnforcementPoint &&
      p.status === 'active' &&
      Number(p.allocated_quota_bytes) > Number(p.consumed_quota_bytes)
  );

  if (!selectedPartition) {
    setM2GatewayMessage({
      text: 'Select an active M2 partition with remaining quota.',
      isError: true,
    });
    return;
  }

  setM2GatewayAction('starting');
  setM2GatewayMessage(null);

  try {
    const status = await startManagedGateway(m2CsrfToken, {
      host: m2GatewayHost.trim(),
      port,
      client_ip: m2ClientIp.trim(),
      enforcement_point: selectedPartition.enforcement_point,
      delegation_ref: selectedPartition.delegation_ref!,
      mechanism: 'exclusive_partition',
    });

    setM2GatewayMessage({
      text: `M2 gateway started successfully (PID ${status.process_id ?? 'unavailable'}).`,
    });

    await refetchM2ManagedGateway();
  } catch (error) {
    setM2GatewayMessage({
      text: error instanceof Error ? error.message : 'Could not start M2 gateway.',
      isError: true,
    });

    await refetchM2ManagedGateway();
  } finally {
    setM2GatewayAction(null);
  }
};

const handleM2RevokeDelegation = async () => {
  const ref = m2ManagedGateway?.configuration?.delegation_ref;
  if (!m2GatewayIsActive || !ref || !m2CsrfToken || m2Revoking) return;

  setM2Revoking(true);
  setM2GatewayMessage(null);
  try {
    const result = await revokeM2Delegation(ref, m2CsrfToken);
    const pending = result.pending_enforcement_points;
    setM2GatewayMessage({
      text: pending.length
        ? `Revocation is pending at ${pending.join(', ')}. Click revoke again to retry.`
        : 'Revocation applied at every recorded M2 enforcement point.',
      isError: pending.length > 0,
    });
    await Promise.allSettled([refetchPartitions(), refetchM2ManagedGateway()]);
  } catch (error) {
    setM2GatewayMessage({
      text: error instanceof Error ? error.message : 'Could not revoke the M2 delegation.',
      isError: true,
    });
  } finally {
    setM2Revoking(false);
  }
};


const handleM2StopGateway = async () => {
  if (m2AdminAuthState !== 'authenticated') {
    setM2GatewayMessage({
      text: 'Administrator authentication is required.',
      isError: true,
    });
    return;
  }

  // Never stop an M1 gateway from the M2 page
  if (
    !m2GatewayIsActive ||
    m2GatewayIsBusy ||
    m2ManagedGatewayError
  ) {
    setM2GatewayMessage({
      text: 'No active M2 gateway is available to stop.',
      isError: true,
    });
    return;
  }

  setM2GatewayAction('stopping');
  setM2GatewayMessage(null);

  try {
    await stopManagedGateway(m2CsrfToken);

    setM2GatewayMessage({
      text: 'M2 gateway stopped successfully.',
    });

    await refetchM2ManagedGateway();
  } catch (error) {
    setM2GatewayMessage({
      text: error instanceof Error
        ? error.message
        : 'Could not stop M2 gateway.',
      isError: true,
    });

    await refetchM2ManagedGateway();
  } finally {
    setM2GatewayAction(null);
  }
};
  const totalPartitionedBytes = partitions?.reduce((acc, p) => acc + Number(p.allocated_quota_bytes), 0) || 0;
  const totalConsumedBytes = partitions?.reduce((acc, p) => acc + Number(p.consumed_quota_bytes), 0) || 0;
  // Chart data for partition allocations
  const chartData = (partitions || []).map((p) => ({
    name: `${p.enforcement_point} (Part #${p.id})`,
    Allocated: Number(p.allocated_quota_bytes) / 1_000_000_000,
    Consumed: Number(p.consumed_quota_bytes) / 1_000_000_000,
    Remaining: Math.max(0, Number(p.allocated_quota_bytes) - Number(p.consumed_quota_bytes)) / 1_000_000_000,
  }));

  const partitionColumns: Column<QuotaPartition>[] = [
    {
      key: 'id',
      header: 'Partition ID',
      render: (p) => <span className="font-mono text-slate-200 font-semibold">#{p.id}</span>,
      sortable: true,
    },
    {
      key: 'enforcement_point',
      header: 'Enforcement Point',
      render: (p) => <span className="font-mono text-brand-300 font-semibold">{p.enforcement_point}</span>,
    },
    {
      key: 'delegation_id',
      header: 'Delegation Link',
      render: (p) => (
        <span className="font-mono text-[11px] text-slate-400">
          ID: {p.delegation_id} {p.delegation_ref ? `(${p.delegation_ref.slice(0, 8)}...)` : ''}
        </span>
      ),
    },
    {
      key: 'allocated_quota_bytes',
      header: 'Partition Usage',
      render: (p) => (
        <div className="w-44">
          <QuotaProgressBar
            allocatedBytes={p.allocated_quota_bytes}
            consumedBytes={p.consumed_quota_bytes}
            showDetails={false}
          />
          <div className="flex justify-between text-[10px] font-mono text-slate-400 mt-1">
            <span>{formatBytes(p.consumed_quota_bytes)}</span>
            <span>{formatBytes(p.allocated_quota_bytes)}</span>
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (p) => <StatusBadge status={p.status} />,
      sortable: true,
    },
    {
      key: 'updated_at',
      header: 'Last Sync',
      render: (p) => <span className="font-mono text-[11px] text-slate-400">{formatDate(p.updated_at || p.created_at)}</span>,
    },
  ];

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-blue-950 border border-blue-800 text-blue-300">
              Backend Service Implemented
            </span>
            <span className="text-xs text-slate-400 font-mono">Mechanism 2: Exclusive Partitioning</span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight text-white mt-1">
            Mechanism 2 — Exclusive Quota Partitioning
          </h2>
          <p className="text-xs text-slate-400 mt-0.5">
            Pre-allocates bounded, non-overlapping slices of an entitlement to edge nodes for fast local authorization and asynchronous batch synchronization.
          </p>
        </div>

        <button
          onClick={() => refetch()}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-800 hover:bg-slate-800 text-slate-300 transition-colors"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh Partitions
        </button>
      </div>

      {/* Architectural Explanation */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-3">
        <div className="flex items-center gap-2 text-brand-300 font-semibold text-sm">
          <Info className="w-4 h-4" />
          Independent Enforcement Semantics & Design
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs text-slate-300 pt-1">
          <div className="p-3 bg-slate-900/60 rounded-lg border border-slate-800 space-y-1">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <Server className="w-4 h-4 text-brand-400" />
              1. Central Quota Slicing
            </div>
            <p className="text-slate-400">
              PostgreSQL allocates mutually exclusive byte partitions (<code className="text-slate-300 font-mono">quota_partitions</code>) to specific enforcement points (e.g. Point B1).
            </p>
          </div>
          <div className="p-3 bg-slate-900/60 rounded-lg border border-slate-800 space-y-1">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <Database className="w-4 h-4 text-emerald-400" />
              2. Local SQLite Authorization
            </div>
            <p className="text-slate-400">
              Edge points authorize requests entirely locally via <code className="text-slate-300 font-mono">local_partition_store.py</code> with sub-millisecond latency and zero central hops.
            </p>
          </div>
          <div className="p-3 bg-slate-900/60 rounded-lg border border-slate-800 space-y-1">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <ArrowRightLeft className="w-4 h-4 text-purple-400" />
              3. Batch Reconciliation
            </div>
            <p className="text-slate-400">
              Periodically or upon partition exhaustion, local logs are flushed back to the central database using idempotent transactions.
            </p>
          </div>
        </div>
      </div>
      {/* M2 Android Gateway Control */}
      <section className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">
              M2 — Live Android Gateway Control
            </h3>
            <p className="text-xs text-slate-400 mt-1">
              Android traffic authorization using exclusive local SQLite partitions.
            </p>
          </div>

          <StatusBadge
            status={m2GatewayIsActive ? 'running' : m1GatewayIsActive ? 'M1 active' : 'stopped'}
            variant="system"
          />
        </div>
      {/* Gateway administrator authentication */}
      {m2AdminAuthState === 'checking' && (
        <p className="text-xs text-slate-400">
          Checking administrator session...
        </p>
      )}

      {m2AdminAuthState === 'required' && (
        <form onSubmit={handleM2AdminLogin} className="flex flex-wrap items-center gap-3">
          <input
            type="password"
            value={m2AdminToken}
            onChange={(e) => setM2AdminToken(e.target.value)}
            placeholder="Administrator token"
            required
            className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
          />
          <button
            type="submit"
            className="rounded-lg bg-blue-700 px-4 py-2 text-xs font-semibold text-white"
          >
            Administrator Login
          </button>
        </form>
      )}

      {m2AdminAuthState === 'authenticated' && (
        <div className="flex items-center gap-3">
          <span className="text-xs text-emerald-400">
            Administrator authenticated
          </span>
          <button
            type="button"
            onClick={handleM2AdminLogout}
            className="rounded-lg border border-slate-600 px-3 py-2 text-xs text-slate-300"
          >
            Logout
          </button>
        </div>
      )}

      {m2AdminAuthState === 'unavailable' && (
        <p className="text-xs text-rose-400">
          Administrator service unavailable.
        </p>
      )}

      {m2AdminAuthError && (
        <p className="text-xs text-rose-400">
          {m2AdminAuthError}
        </p>
      )}
      {/* Network interface detection */}
      {m2AdminAuthState === 'authenticated' && (
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <label className="text-xs font-semibold text-slate-300">
              Gateway Network Interface
            </label>

            <button
              type="button"
              onClick={handleM2DetectInterfaces}
              disabled={m2LoadingInterfaces || m2GatewayIsBusy}
              className="rounded-lg border border-slate-600 px-3 py-2 text-xs text-slate-300 disabled:opacity-50"
            >
              {m2LoadingInterfaces ? 'Detecting...' : 'Detect Interfaces'}
            </button>
          </div>

          <select
            value={m2GatewayHost}
            onChange={(e) => setM2GatewayHost(e.target.value)}
            disabled={m2GatewayIsRunning || m2GatewayIsBusy}
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
          >
            <option value="">Select a network interface</option>

            {m2NetworkInterfaces.map((networkInterface) => (
              <option
                key={`${networkInterface.name}-${networkInterface.ip_address}`}
                value={networkInterface.ip_address}
              >
                {networkInterface.name} — {networkInterface.ip_address}
              </option>
            ))}
          </select>

          <p className="text-xs text-slate-400">
            Select the laptop IP address reachable from your Android device.
          </p>
        </div>
      )}
      {/* Android client and gateway port configuration */}
      {m2AdminAuthState === 'authenticated' && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="space-y-2">
            <label className="text-xs font-semibold text-slate-300">
              Android Client IP Address
            </label>
            <input
              type="text"
              value={m2ClientIp}
              onChange={(e) => setM2ClientIp(e.target.value)}
              placeholder="Enter Android Wi-Fi IP"
              disabled={m2GatewayIsRunning || m2GatewayIsBusy}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
            />
          </div>

          <div className="space-y-2">
            <label className="text-xs font-semibold text-slate-300">
              Gateway Proxy Port
            </label>
            <input
              type="number"
              min="1"
              max="65535"
              value={m2GatewayPort}
              onChange={(e) => setM2GatewayPort(e.target.value)}
              disabled={m2GatewayIsRunning || m2GatewayIsBusy}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
            />
          </div>
        </div>
      )}
      {/* M2 local quota partition selection */}
      {m2AdminAuthState === 'authenticated' && (
        <div className="space-y-2">
          <label className="text-xs font-semibold text-slate-300">
            M2 Local Quota Partition
          </label>

          <select
            value={`${m2DelegationRef}|${m2EnforcementPoint}`}
            onChange={(e) => {
              const selected = partitions?.find(
                (p) =>
                  `${p.delegation_ref}|${p.enforcement_point}` === e.target.value
              );

              setM2DelegationRef(selected?.delegation_ref ?? '');
              setM2EnforcementPoint(selected?.enforcement_point ?? '');
            }}
            disabled={m2GatewayIsRunning || m2GatewayIsBusy}
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
          >
            <option value="|">Select an active partition</option>

            {partitions
              ?.filter(
                (p) =>
                  p.status === 'active' &&
                  Number(p.allocated_quota_bytes) >
                    Number(p.consumed_quota_bytes)
              )
              .map((p) => (
                <option
                  key={p.id}
                  value={`${p.delegation_ref}|${p.enforcement_point}`}
                >
                  {p.enforcement_point} — {formatBytes(
                    Number(p.allocated_quota_bytes) -
                      Number(p.consumed_quota_bytes)
                  )} remaining
                </option>
              ))}
          </select>

          <p className="text-xs text-slate-400">
            Select the local quota partition that will authorize Android traffic.
          </p>
        </div>
      )}
        {m2GatewayMessage && (
          <div className={`rounded-lg border p-3 text-xs ${
            m2GatewayMessage.isError
              ? 'border-rose-800 text-rose-300'
              : 'border-emerald-800 text-emerald-300'
          }`}>
            {m2GatewayMessage.text}
          </div>
        )}

        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            onClick={handleM2StartGateway}
            disabled={
              m2AdminAuthState !== 'authenticated' ||
              m2GatewayIsRunning ||
              m2GatewayIsBusy ||
              !!m2ManagedGatewayError
            }
            className="px-4 py-2 rounded-lg bg-emerald-700 text-white text-xs font-semibold disabled:opacity-50"
          >
            Start M2 Gateway
          </button>

          <button
            type="button"
            onClick={handleM2StopGateway}
            disabled={
              m2AdminAuthState !== 'authenticated' ||
              !m2GatewayIsActive ||
              m2GatewayIsBusy ||
              !!m2ManagedGatewayError
            }
            className="px-4 py-2 rounded-lg bg-rose-700 text-white text-xs font-semibold disabled:opacity-50"
          >
            Stop M2 Gateway
          </button>

          <button
            type="button"
            onClick={handleM2RevokeDelegation}
            disabled={
              m2AdminAuthState !== 'authenticated' ||
              !m2GatewayIsActive ||
              !m2ManagedGateway?.configuration?.delegation_ref ||
              m2GatewayIsBusy ||
              m2Revoking ||
              !!m2ManagedGatewayError
            }
            className="px-4 py-2 rounded-lg border border-rose-700 text-rose-300 text-xs font-semibold disabled:opacity-50"
          >
            {m2Revoking ? 'Applying revocation…' : 'Revoke M2 Gateway Delegation'}
          </button>


          <button
            type="button"
            onClick={handleM2SyncPartition}
            disabled={
              !m2DelegationRef ||
              !m2EnforcementPoint ||
              m2GatewayIsRunning ||
              m2GatewayIsBusy
            }
            className="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white font-semibold rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            Synchronize M2 Partition
          </button>



        </div>
      </section>
      <div className="space-y-2">
        <div className="space-y-2">
          <label className="block text-sm font-medium">
            Delegation for New M2 Partition
          </label>

          <select
            value={m2AllocationDelegationRef}
            onChange={(e) => setM2AllocationDelegationRef(e.target.value)}
            className="w-full rounded-md border px-3 py-2"
          >
            <option value="">Select a delegation</option>

            {delegations
              ?.filter((d) => d.status === 'active')
              .map((d) => (
                <option key={d.delegation_ref} value={d.delegation_ref}>
                  {d.delegatee_id} — {formatBytes(d.remaining_bytes)} remaining
                </option>
              ))}
          </select>
        </div>
        <div className="space-y-2">
          <label
            htmlFor="m2-allocation-enforcement-point"
            className="block text-sm font-medium"
          >
            New M2 Enforcement Point
          </label>

          <input
            id="m2-allocation-enforcement-point"
            type="text"
            value={m2AllocationEnforcementPoint}
            onChange={(e) => setM2AllocationEnforcementPoint(e.target.value)}
            className="w-full rounded-md border px-3 py-2"
            placeholder="e.g. M2-ANDROID-B2"
          />
        </div>
        <label htmlFor="m2-partition-quota" className="block text-sm font-medium">
          M2 Partition Quota (MB)
        </label>
        <input
          id="m2-partition-quota"
          type="number"
          min="0.001"
          step="0.001"
          value={m2PartitionQuotaMb}
          onChange={(e) => setM2PartitionQuotaMb(e.target.value)}
          className="w-full rounded-md border px-3 py-2"
          placeholder="Enter quota in MB"
        />
      </div>
      <div className="space-y-2">
        <button
          type="button"
          onClick={handleM2AllocatePartition}
          disabled={
            m2AllocatingPartition ||
            m2AdminAuthState !== 'authenticated' ||
            !m2AllocationDelegationRef ||
            !m2AllocationEnforcementPoint.trim()
          }
          className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50"
        >
          {m2AllocatingPartition
            ? 'Allocating Partition...'
            : 'Allocate M2 Partition'}
        </button>

        {m2AllocationMessage && (
          <p
            className={`text-sm ${
              m2AllocationMessage.isError
                ? 'text-red-600'
                : 'text-green-600'
            }`}
          >
            {m2AllocationMessage.text}
          </p>
        )}
      </div>
      {/* Aggregate Partition Overview */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Allocated Partitions</div>
          <div className="text-2xl font-bold font-mono text-white">{formatBytes(totalPartitionedBytes)}</div>
          <div className="text-xs text-slate-400">Across {partitions?.length || 0} active partitions</div>
        </div>
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Consumed Across Partitions</div>
          <div className="text-2xl font-bold font-mono text-rose-400">{formatBytes(totalConsumedBytes)}</div>
          <div className="text-xs text-slate-400">
            {totalPartitionedBytes > 0 ? ((totalConsumedBytes / totalPartitionedBytes) * 100).toFixed(1) : 0}% aggregate partition consumption
          </div>
        </div>
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Local Isolation Bound</div>
          <div className="text-2xl font-bold font-mono text-emerald-400">
            {formatBytes(Math.max(0, totalPartitionedBytes - totalConsumedBytes))}
          </div>
          <div className="text-xs text-slate-400">Remaining local edge authorization headroom</div>
        </div>
      </div>

      {/* Visual Chart of Partition Allocations */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Partition Allocation & Remaining Headroom</h3>
            <p className="text-xs text-slate-400">Per-enforcement-point exclusive slice sizes (GB)</p>
          </div>
          <span className="text-xs font-mono text-slate-400 bg-slate-900 px-2 py-0.5 rounded border border-slate-800">
            Live Partition Table
          </span>
        </div>

        <div className="h-64 w-full">
          {chartData.length > 0 ? (
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 10, right: 20, left: 0, bottom: 20 }}>
                <XAxis dataKey="name" stroke="#64748b" fontSize={11} />
                <YAxis stroke="#64748b" fontSize={11} unit=" GB" />
                <Tooltip
                  formatter={(val: any) => `${Number(val).toFixed(2)} GB`}
                  contentStyle={{
                    backgroundColor: 'var(--tooltip-bg)',
                    borderColor: 'var(--tooltip-border)',
                    color: 'var(--tooltip-text)',
                    fontSize: '12px',
                  }}
                />
                <Legend wrapperStyle={{ fontSize: '12px', paddingTop: '10px' }} />
                <Bar dataKey="Consumed" fill="#f43f5e" stackId="a" radius={[0, 0, 0, 0]} />
                <Bar dataKey="Remaining" fill="#10b981" stackId="a" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          ) : (
            <div className="h-full flex items-center justify-center text-xs text-slate-500 italic">
              No partitions currently provisioned in database table `quota_partitions`.
            </div>
          )}
        </div>
      </div>

      {/* Partitions Data Table */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Exclusive Partition Allocations</h3>
            <p className="text-xs text-slate-400">Records from PostgreSQL <code className="text-slate-300 font-mono">quota_partitions</code></p>
          </div>
          <span className="text-xs font-mono text-slate-400 bg-slate-900 px-2 py-0.5 rounded border border-slate-800">
            {partitions?.length || 0} partitions
          </span>
        </div>

        <DataTable
          data={partitions || []}
          maxRows={10}
          paginate
          columns={partitionColumns}
          keyExtractor={(p) => p.id}
          emptyMessage="No exclusive quota partitions allocated yet"
        />
      </div>

      {/* Experiment & Exhaustion Semantics Note */}
      <div className="p-4 bg-slate-900/60 rounded-xl border border-slate-800 text-xs text-slate-300 space-y-2">
        <div className="flex items-center gap-2 font-semibold text-amber-400">
          <AlertTriangle className="w-4 h-4" />
          Exhaustion & Revocation Semantics in Partitioning
        </div>
        <p className="text-slate-400 leading-relaxed">
          When an edge node reaches its partition limit, it encounters <strong>local allocation exhaustion</strong> even if the delegator has unallocated quota centrally. To handle revocation, the central coordinator issues a revocation request, but edge points continue authorizing until the next sync cycle or explicit notification (<code className="text-slate-300 font-mono">POST /delegations/&#123;ref&#125;/propagate-revocation</code>).
        </p>
      </div>
    </div>
  );
};
