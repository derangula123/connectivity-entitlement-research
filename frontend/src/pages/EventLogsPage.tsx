import React, { useEffect, useState } from 'react';
import {
  ScrollText,
  Search,
  Filter,
  RefreshCw,
  Download,
  Radio,
  FileCheck2,
  AlertOctagon,
  Clock,
  ArrowUpDown,
} from 'lucide-react';
import { getGatewaySessionRun, formatBytes, formatDate } from '../services/api';
import { StatusBadge } from '../components/StatusBadge';
import { ExportCsvButton } from '../components/ExportCsvButton';
import { DataTable, Column } from '../components/DataTable';
import { AuthorizationHistoryTable } from '../components/AuthorizationHistoryTable';
import { GatewaySessionEvent, ConsumptionTransaction } from '../types';

export const EventLogsPage: React.FC = () => {
  const [activeTab, setActiveTab] = useState<'gateway' | 'transactions'>('gateway');
  const [terminationFilter, setTerminationFilter] = useState<string>('all');
  const [methodFilter, setMethodFilter] = useState<string>('all');
  const [transactions, setTransactions] = useState<ConsumptionTransaction[]>([]);
  const [totalTransactions, setTotalTransactions] = useState<number | null>(null);
  const [historyRefreshSignal, setHistoryRefreshSignal] = useState(0);

  const [gatewayRunId, setGatewayRunId] = useState('');
  const [gatewayRun, setGatewayRun] =
    useState<Awaited<ReturnType<typeof getGatewaySessionRun>> | null>(null);
  const [gatewayLoading, setGatewayLoading] = useState(true);
  const [gatewayError, setGatewayError] = useState('');
  const [gatewayRefresh, setGatewayRefresh] = useState(0);

  function refetchGw() {
    setGatewayRefresh((value) => value + 1);
  }

  useEffect(() => {
    const controller = new AbortController();
    setGatewayLoading(true);
    setGatewayError('');

    getGatewaySessionRun(gatewayRunId, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setGatewayRun(result);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setGatewayError(
            error instanceof Error ? error.message : 'Could not load gateway sessions.',
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setGatewayLoading(false);
      });

    return () => controller.abort();
  }, [gatewayRunId, gatewayRefresh]);

  const gatewaySessions =
    gatewayLoading || gatewayError ? [] : gatewayRun?.sessions ?? [];

  const terminationReasons = Array.from(new Set(
    gatewaySessions.map((session) => session.termination_reason).filter(Boolean),
  )).sort();

  // Filter gateway sessions
  const filteredSessions = gatewaySessions.filter((session) => {
    const reason = session.termination_reason ?? '';
    const matchesTermination =
      terminationFilter === 'all' ||
      (terminationFilter === 'exhausted'
        ? reason.includes('exhausted') || reason.includes('quota')
        : reason === terminationFilter);

    return matchesTermination &&
      (methodFilter === 'all' || session.method === methodFilter);
  });

  const sessionColumns: Column<GatewaySessionEvent>[] = [
    {
      key: 'timestamp',
      header: 'Timestamp',
      render: (s) => (
        <span className="font-mono text-slate-300 text-xs">
          {formatDate(s.closed_at || s.started_at || s.connected_at)}
        </span>
      ),
      sortable: true,
    },
    {
      key: 'client_ip',
      header: 'Client',
      render: (s) => (
        <span className="font-mono text-xs text-slate-200">
          {s.client_ip}{s.client_port ? `:${s.client_port}` : ''}
        </span>
      ),
    },
    {
      key: 'requested_host',
      header: 'Target Host & Method',
      render: (s) => (
        <div>
          {s.method && (
            <span className="font-mono text-[10px] uppercase font-bold text-brand-300 px-1 py-0.5 rounded bg-slate-900 border border-slate-800 mr-1.5">
              {s.method}
            </span>
          )}
          <span className="font-mono text-xs text-slate-200">
            {s.destination_host || s.requested_host || 'N/A'}
          </span>
        </div>
      ),
    },
    {
      key: 'bytes_total',
      header: 'Payload Transfer',
      render: (s) => {
        const total = s.total_forwarded_bytes ?? s.bytes_total ?? 0;
        const up = s.upload_forwarded_bytes ?? s.bytes_uploaded ?? 0;
        const down = s.download_forwarded_bytes ?? s.bytes_downloaded ?? 0;
        return (
          <div className="font-mono text-xs text-slate-200">
            <strong>{formatBytes(total)}</strong>
            <span className="text-[10px] text-slate-400 block">
              &uarr;{formatBytes(up)} &darr;{formatBytes(down)}
            </span>
          </div>
        );
      },
    },
    {
      key: 'authorized_bytes_total',
      header: 'Authorized',
      render: (s) => {
        const auth = s.upload_authorized_bytes !== undefined
          ? (s.upload_authorized_bytes + (s.download_authorized_bytes || 0))
          : (s.authorized_bytes_total ?? 0);
        return (
          <div className="font-mono text-xs text-slate-400">
            <span>{formatBytes(auth)}</span>
            <span className="text-[10px] text-slate-500 block">
              {s.authorization_calls} checks
            </span>
          </div>
        );
      },
    },
    {
      key: 'duration_seconds',
      header: 'Duration',
      render: (s) => (
        <span className="font-mono text-xs text-slate-400">
          {s.duration_seconds < 1 ? `${Math.round(s.duration_seconds * 1000)}ms` : `${s.duration_seconds.toFixed(2)}s`}
        </span>
      ),
    },
    {
      key: 'termination_reason',
      header: 'Enforcement Termination Event',
      render: (s) => (
        <span
          className={`font-mono text-[11px] px-2 py-0.5 rounded border ${
            s.termination_reason === 'connection_closed'
              ? 'bg-slate-900 text-slate-300 border-slate-800'
              : s.termination_reason.includes('quota')
              ? 'bg-rose-950/70 text-rose-300 border-rose-800/40 font-semibold'
              : 'bg-amber-950/70 text-amber-300 border-amber-800/40'
          }`}
        >
          {s.termination_reason}
        </span>
      ),
    },
  ];

  const sessionExportCols = [
    { key: 'session_id', label: 'Session ID' },
    { key: 'connected_at', label: 'Connected At' },
    { key: 'closed_at', label: 'Closed At' },
    { key: 'client_ip', label: 'Client IP' },
    { key: 'client_port', label: 'Client Port' },
    { key: 'method', label: 'Method' },
    { key: 'requested_host', label: 'Requested Host' },
    { key: 'bytes_total', label: 'Total Bytes' },
    { key: 'authorized_bytes_total', label: 'Authorized Bytes' },
    { key: 'termination_reason', label: 'Termination Reason' },
    { key: 'delegation_ref', label: 'Delegation Ref' },
  ];

  const txExportCols = [
    { key: 'transaction_ref', label: 'Transaction Ref' },
    { key: 'created_at', label: 'Created At' },
    { key: 'delegation_ref', label: 'Delegation Ref' },
    { key: 'enforcement_point', label: 'Enforcement Point' },
    { key: 'requested_bytes', label: 'Requested Bytes' },
    { key: 'authorized_bytes', label: 'Authorized Bytes' },
    { key: 'outcome', label: 'Decision Outcome' },
    { key: 'latency_ms', label: 'Latency (ms)' },
  ];

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-brand-950 border border-brand-800 text-brand-300">
              Audit Logs & Telemetry
            </span>
            <span className="text-xs text-slate-400 font-mono">Gateway & Transaction History</span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight text-white mt-1">
            Event & Gateway Session Logs
          </h2>
          <p className="text-xs text-slate-400 mt-0.5">
            Inspect live connection events, traffic measurements, and quota authorization decisions.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <ExportCsvButton
            filename={activeTab === 'gateway' ? 'gateway_sessions_log' : 'authorization_history_current_page'}
            data={activeTab === 'gateway' ? filteredSessions : transactions || []}
            columns={activeTab === 'gateway' ? sessionExportCols : txExportCols}
            label={activeTab === 'transactions' ? 'Export Current Page CSV' : undefined}
          />
          <button
            onClick={() => {
              refetchGw();
              setHistoryRefreshSignal((current) => current + 1);
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-800 hover:bg-slate-800 text-slate-300 transition-colors"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-800 pb-2">
        <button
          onClick={() => setActiveTab('gateway')}
          className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all ${
            activeTab === 'gateway'
              ? 'bg-brand-600/20 text-brand-300 border border-brand-500/40 shadow-sm'
              : 'text-slate-400 hover:text-slate-200'
          }`}
        >
          <Radio className="w-4 h-4" />
          Gateway Proxy Sessions ({gatewaySessions?.length || 0})
        </button>

        <button
          onClick={() => setActiveTab('transactions')}
          className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all ${
            activeTab === 'transactions'
              ? 'bg-brand-600/20 text-brand-300 border border-brand-500/40 shadow-sm'
              : 'text-slate-400 hover:text-slate-200'
          }`}
        >
          <FileCheck2 className="w-4 h-4" />
          PostgreSQL Authorization Decisions
          {totalTransactions !== null ? ` (${totalTransactions})` : ''}
        </button>
      </div>

      {/* Gateway Sessions View */}
      {activeTab === 'gateway' && (
        <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <label className="block space-y-1 text-sm text-slate-300">
              <span className="block">Gateway run</span>
              <select
                value={gatewayRunId}
                onChange={(event) => {
                  setGatewayLoading(true);
                  setGatewayRunId(event.target.value);
                  setTerminationFilter('all');
                  setMethodFilter('all');
                }}
                className="max-w-full rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1"
              >
                <option value="">Latest recorded run</option>
                {gatewayRun?.runs.map((id) => (
                  <option key={id} value={id}>
                    {id === 'legacy' ? 'Legacy log' : id}
                  </option>
                ))}
              </select>
          </label>

          {gatewayLoading && <p role="status">Loading gateway sessions…</p>}
          {gatewayError && <p role="alert" className="text-amber-300">{gatewayError}</p>}
          {/* Filters Bar */}
          <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-800/80">
            <div className="flex items-center gap-3 text-xs">
              <span className="text-slate-400 font-mono">Filters:</span>
              <select
                value={terminationFilter}
                onChange={(e) => setTerminationFilter(e.target.value)}
                className="px-2.5 py-1 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none"
              >
                <option value="all">All Termination Events</option>
                <option value="exhausted">Quota Exhaustion / Rejection</option>
                {terminationReasons.map((reason) => (
                  <option key={reason} value={reason}>{reason}</option>
                ))}
              </select>

              <select
                value={methodFilter}
                onChange={(e) => setMethodFilter(e.target.value)}
                className="px-2.5 py-1 bg-slate-900 border border-slate-800 rounded-lg text-slate-200 font-mono focus:outline-none"
              >
                <option value="all">All HTTP Methods</option>
                <option value="CONNECT">CONNECT (HTTPS)</option>
                <option value="GET">GET (HTTP)</option>
                <option value="POST">POST (HTTP)</option>
              </select>
            </div>

            <span className="text-xs font-mono text-slate-400">
              {filteredSessions.length} of {gatewaySessions.length} sessions
              {gatewayRun?.selected_run && (
                <span>
                  {' · '}
                  {gatewayRun.selected_run === 'legacy'
                    ? 'Legacy log'
                    : gatewayRun.selected_run}
                </span>
              )}
            </span>
          </div>

          <DataTable
            key={`${gatewayRun?.selected_run ?? ''}:${terminationFilter}:${methodFilter}`}
            maxRows={50}
            paginate
            data={filteredSessions}
            columns={sessionColumns}
            keyExtractor={(s: GatewaySessionEvent, idx?: number) => s.session_id || s.started_at || String(idx)}
            emptyMessage="No gateway sessions match filter criteria"
            searchFilter={(s, q) =>
              (s.destination_host?.toLowerCase().includes(q) ?? false) ||
              (s.requested_host?.toLowerCase().includes(q) ?? false) ||
              s.client_ip.toLowerCase().includes(q) ||
              s.termination_reason.toLowerCase().includes(q)
            }
          />
        </div>
      )}

      {/* PostgreSQL Transactions View */}
      {activeTab === 'transactions' && (
        <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
          <div className="flex items-center justify-between pb-2 border-b border-slate-800/80">
            <div>
              <h3 className="text-sm font-semibold text-white">Database Authorization Audit Records</h3>
              <p className="text-xs text-slate-400">Records logged to PostgreSQL table <code className="text-slate-300 font-mono">consumption_transactions</code></p>
            </div>
            <span className="text-xs font-mono text-emerald-400 bg-emerald-950 px-2 py-0.5 rounded border border-emerald-800">
              ACID Auditing
            </span>
          </div>

          <AuthorizationHistoryTable
            refreshSignal={historyRefreshSignal}
            onPageData={setTransactions}
            onTotalChange={setTotalTransactions}
          />
        </div>
      )}
    </div>
  );
};
