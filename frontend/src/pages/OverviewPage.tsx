import React from 'react';
import {
  Users,
  HardDrive,
  CheckCircle2,
  PieChart as PieIcon,
  ShieldAlert,
  ArrowUpRight,
  Radio,
  FileText,
} from 'lucide-react';
import { ResponsiveContainer, PieChart, Pie, Cell, Tooltip } from 'recharts';
import { usePolling } from '../hooks/usePolling';
import { getOverview, formatBytes, formatDate } from '../services/api';
import { MetricCard } from '../components/MetricCard';
import { QuotaProgressBar } from '../components/QuotaProgressBar';
import { StatusBadge } from '../components/StatusBadge';
import { DataTable, Column } from '../components/DataTable';
import { ConsumptionTransaction, GatewaySessionEvent } from '../types';

export const OverviewPage: React.FC = () => {
  const { data, loading, error, refetch } = usePolling(getOverview, 3000);

  const totalAlloc = data?.total_allocated_bytes || 0;
  const totalConsumed = data?.total_consumed_bytes || 0;
  const totalRemaining = Math.max(0, totalAlloc - totalConsumed);

  const pieData = [
    { name: 'Consumed Quota', value: totalConsumed, color: '#f43f5e' },
    { name: 'Remaining Available', value: totalRemaining, color: '#10b981' },
  ];

  const transactionColumns: Column<ConsumptionTransaction>[] = [
    {
      key: 'created_at',
      header: 'Timestamp (UTC)',
      render: (t) => <span className="font-mono text-slate-300">{formatDate(t.created_at)}</span>,
      sortable: true,
    },
    {
      key: 'enforcement_point',
      header: 'Point',
      render: (t) => <span className="font-mono text-brand-300 font-semibold">{t.enforcement_point}</span>,
    },
    {
      key: 'requested_bytes',
      header: 'Requested',
      render: (t) => <span className="font-mono">{formatBytes(t.requested_bytes)}</span>,
    },
    {
      key: 'authorized_bytes',
      header: 'Authorized',
      render: (t) => <span className="font-mono font-medium text-slate-200">{formatBytes(t.authorized_bytes)}</span>,
    },
    {
      key: 'outcome',
      header: 'Decision',
      render: (t) => <StatusBadge status={t.outcome} variant="outcome" />,
    },
    {
      key: 'latency_ms',
      header: 'Latency',
      render: (t) => <span className="font-mono text-slate-400">{t.latency_ms ? `${t.latency_ms.toFixed(1)} ms` : '—'}</span>,
    },
  ];

  const gatewayColumns: Column<GatewaySessionEvent>[] = [
    {
      key: 'timestamp',
      header: 'Time (UTC)',
      render: (s) => <span className="font-mono text-slate-300">{formatDate(s.closed_at || s.started_at || s.connected_at)}</span>,
    },
    {
      key: 'client_ip',
      header: 'Client / Target',
      render: (s) => (
        <div>
          <div className="font-mono text-slate-200 font-medium">{s.client_ip}</div>
          <div className="font-mono text-[10px] text-slate-400 truncate max-w-xs">
            {s.destination_host || `${s.method || ''} ${s.requested_host || ''}`}
          </div>
        </div>
      ),
    },
    {
      key: 'transferred',
      header: 'Transferred',
      render: (s) => {
        const total = s.total_forwarded_bytes ?? s.bytes_total ?? 0;
        return (
          <span className="font-mono text-slate-200 font-medium">
            {formatBytes(total)}
          </span>
        );
      },
    },
    {
      key: 'authorized',
      header: 'Authorized',
      render: (s) => {
        const auth = s.upload_authorized_bytes !== undefined
          ? (s.upload_authorized_bytes + (s.download_authorized_bytes || 0))
          : (s.authorized_bytes_total ?? 0);
        return <span className="font-mono text-slate-400">{formatBytes(auth)}</span>;
      },
    },
    {
      key: 'termination_reason',
      header: 'Termination Code',
      render: (s) => (
        <span
          className={`font-mono text-[11px] px-2 py-0.5 rounded border ${
            s.termination_reason === 'connection_closed'
              ? 'bg-slate-900 text-slate-300 border-slate-800'
              : s.termination_reason.includes('quota')
              ? 'bg-rose-950/60 text-rose-300 border-rose-800/40'
              : 'bg-amber-950/60 text-amber-300 border-amber-800/40'
          }`}
        >
          {s.termination_reason || 'unknown'}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Page Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-brand-950 border border-brand-800 text-brand-300">
              Live Research State
            </span>
            <span className="text-xs text-slate-400 font-mono">
              {error
                ? 'Managed M1 Gateway status unavailable'
                : data?.gateway_status === 'running'
                ? `Enforcement: ${data.gateway_enforcement_point} (Managed M1 Gateway)`
                : `Managed M1 Gateway ${data?.gateway_status || 'status unavailable'}`}
            </span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight text-white mt-1">
            System Overview & Entitlement Accounting
          </h2>
          <p className="text-xs text-slate-400 mt-0.5">
            Real-time accounting of delegated connectivity entitlements across PostgreSQL and active gateway proxies.
          </p>
        </div>

        {/* Gateway quick info */}
        <div className="flex items-center gap-3 bg-slate-900 border border-slate-800 p-3 rounded-xl">
          <div className={`p-2 rounded-lg border ${
            data?.gateway_status === 'running'
              ? 'bg-emerald-950/70 border-emerald-800/40 text-emerald-400'
              : 'bg-slate-950 border-slate-800 text-slate-500'
          }`}>
            <Radio className={`w-5 h-5 ${data?.gateway_status === 'running' ? 'animate-pulse' : ''}`} />
          </div>
          <div className="text-xs font-mono">
            <div className="text-slate-400">
              Managed M1 Proxy {data?.gateway_port ? `:${data.gateway_port}` : ''}
              {' · '}{data?.gateway_status || 'unknown'}
            </div>
            <div className="text-slate-200 font-semibold truncate max-w-xs">
              Ref: {data?.gateway_active_delegation_ref ? `${data.gateway_active_delegation_ref.slice(0, 8)}...` : 'None active'}
            </div>
          </div>
        </div>
      </div>

      {/* Primary Telemetry Metric Cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        <MetricCard
          title="Active Delegations"
          value={data?.active_delegations_count ?? (loading ? '...' : 0)}
          subtitle="Currently active in PostgreSQL"
          icon={Users}
          dataSource="live"
        />

        <MetricCard
          title="Total Allocated Quota"
          value={formatBytes(totalAlloc)}
          subtitle={`Across ${data?.accounts_count ?? 1} quota accounts`}
          icon={HardDrive}
          dataSource="live"
        />

        <MetricCard
          title="Consumed Quota"
          value={formatBytes(totalConsumed)}
          subtitle={`${totalAlloc > 0 ? ((totalConsumed / totalAlloc) * 100).toFixed(1) : 0}% aggregate consumption`}
          icon={CheckCircle2}
          dataSource="live"
        />

        <MetricCard
          title="Remaining Quota"
          value={formatBytes(totalRemaining)}
          subtitle="Available for delegation/enforcement"
          icon={PieIcon}
          dataSource="derived"
        />
      </div>

      {/* Aggregate Quota Progress & Distribution */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-white">Aggregate Quota Consumption</h3>
              <p className="text-xs text-slate-400">Sum of all active and expired delegations stored centrally</p>
            </div>
            <span className="text-xs font-mono text-slate-400 bg-slate-900 px-2 py-1 rounded border border-slate-800">
              Live Database
            </span>
          </div>

          <QuotaProgressBar
            allocatedBytes={totalAlloc}
            consumedBytes={totalConsumed}
            label="Central Account Allocation vs Consumed"
          />

          <div className="p-3 bg-slate-900/60 rounded-lg border border-slate-800/80 text-xs text-slate-300 space-y-1">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <ShieldAlert className="w-4 h-4 text-brand-400" />
              Entitlement Invariant
            </div>
            <p className="text-slate-400 leading-relaxed">
              In this architecture, <code className="text-slate-300 font-mono">consumed_quota_bytes &le; allocated_quota_bytes</code> is enforced at the database transaction layer with row-level locks (<code className="text-slate-300 font-mono">FOR UPDATE</code>).
            </p>
          </div>
        </div>

        {/* Visual Pie Breakdown */}
        <div className="glass-card rounded-xl p-5 border shadow-lg flex flex-col justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Entitlement Distribution</h3>
            <p className="text-xs text-slate-400">Consumed vs Remaining Quota</p>
          </div>

          <div className="h-44 w-full flex items-center justify-center">
            {totalAlloc > 0 ? (
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={pieData}
                    cx="50%"
                    cy="50%"
                    innerRadius={45}
                    outerRadius={65}
                    paddingAngle={4}
                    dataKey="value"
                  >
                    {pieData.map((entry, index) => (
                      <Cell key={`cell-${index}`} fill={entry.color} stroke="var(--chart-stroke)" strokeWidth={2} />
                    ))}
                  </Pie>
                  <Tooltip
                    formatter={(val: any) => formatBytes(Number(val))}
                    contentStyle={{
                      backgroundColor: 'var(--tooltip-bg)',
                      borderColor: 'var(--tooltip-border)',
                      color: 'var(--tooltip-text)',
                      fontSize: '12px',
                    }}
                  />
                </PieChart>
              </ResponsiveContainer>
            ) : (
              <div className="text-xs text-slate-500 italic">No allocations recorded yet</div>
            )}
          </div>

          <div className="flex justify-around text-xs font-mono pt-2 border-t border-slate-800/80">
            <div className="flex items-center gap-1.5 text-rose-400">
              <span className="w-2 h-2 rounded-full bg-rose-500" />
              <span>Consumed</span>
            </div>
            <div className="flex items-center gap-1.5 text-emerald-400">
              <span className="w-2 h-2 rounded-full bg-emerald-500" />
              <span>Remaining</span>
            </div>
          </div>
        </div>
      </div>

      {/* Recent Access Decisions (PostgreSQL Transactions) */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Recent Quota Access Decisions</h3>
            <p className="text-xs text-slate-400">Recent consumption authorizations recorded in PostgreSQL</p>
          </div>
          <span className="text-xs font-mono text-emerald-400 bg-emerald-950/60 px-2 py-0.5 rounded border border-emerald-800/40">
            Live PostgreSQL
          </span>
        </div>

        <DataTable
          data={data?.recent_transactions || []}
          columns={transactionColumns}
          keyExtractor={(t) => t.id || t.transaction_ref}
          emptyMessage="No authorization transactions recorded yet"
          maxRows={10}
        />
      </div>

      {/* Gateway Real Activity (From internet_gateway_results.jsonl) */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Observed Gateway Proxy Sessions</h3>
            <p className="text-xs text-slate-400">Real Wi-Fi proxy traffic logged by the port 8888 internet gateway</p>
          </div>
          <span className="text-xs font-mono text-blue-400 bg-blue-950/60 px-2 py-0.5 rounded border border-blue-800/40">
            Observed Gateway Results
          </span>
        </div>

        <DataTable
          data={data?.recent_gateway_sessions || []}
          columns={gatewayColumns}
          keyExtractor={(s) => s.session_id || s.started_at || String(Math.random())}
          emptyMessage="No gateway sessions recorded in internet_gateway_results.jsonl yet"
          maxRows={10}
        />
      </div>
    </div>
  );
};
