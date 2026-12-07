import React, { useEffect, useRef, useState } from 'react';
import { getAuthorizationHistory, formatBytes, formatDate } from '../services/api';
import { AuthorizationHistoryPage, ConsumptionTransaction } from '../types';
import { StatusBadge } from './StatusBadge';
import { Column, DataTable } from './DataTable';

interface AuthorizationHistoryTableProps {
  refreshSignal?: number;
  onPageData?: (items: ConsumptionTransaction[]) => void;
  onTotalChange?: (total: number) => void;
}

const transactionColumns: Column<ConsumptionTransaction>[] = [
  {
    key: 'created_at',
    header: 'Timestamp',
    render: (transaction) => (
      <span className="font-mono text-slate-300">{formatDate(transaction.created_at)}</span>
    ),
  },
  {
    key: 'transaction_ref',
    header: 'Transaction Ref',
    render: (transaction) => (
      <span className="font-mono text-xs text-slate-300">{transaction.transaction_ref}</span>
    ),
  },
  {
    key: 'enforcement_point',
    header: 'Point',
    render: (transaction) => (
      <span className="font-mono text-brand-300 font-bold">{transaction.enforcement_point}</span>
    ),
  },
  {
    key: 'delegation_ref',
    header: 'Delegation Ref',
    render: (transaction) => (
      <span className="font-mono text-xs text-slate-300">
        {transaction.delegation_ref || 'N/A'}
      </span>
    ),
  },
  {
    key: 'requested_bytes',
    header: 'Requested',
    render: (transaction) => (
      <span className="font-mono">{formatBytes(transaction.requested_bytes)}</span>
    ),
  },
  {
    key: 'authorized_bytes',
    header: 'Authorized',
    render: (transaction) => (
      <span className="font-mono font-medium text-slate-200">
        {formatBytes(transaction.authorized_bytes)}
      </span>
    ),
  },
  {
    key: 'outcome',
    header: 'Decision',
    render: (transaction) => <StatusBadge status={transaction.outcome} variant="outcome" />,
  },
  {
    key: 'latency_ms',
    header: 'Latency',
    render: (transaction) => (
      <span className="font-mono text-slate-400">{transaction.latency_ms?.toFixed(1)} ms</span>
    ),
  },
];

function visiblePages(page: number, pageCount: number): Array<number | 'ellipsis'> {
  if (pageCount <= 7) {
    return Array.from({ length: pageCount }, (_, index) => index + 1);
  }
  if (page <= 4) return [1, 2, 3, 4, 5, 'ellipsis', pageCount];
  if (page >= pageCount - 3) {
    return [1, 'ellipsis', pageCount - 4, pageCount - 3, pageCount - 2, pageCount - 1, pageCount];
  }
  return [1, 'ellipsis', page - 1, page, page + 1, 'ellipsis', pageCount];
}

export const AuthorizationHistoryTable: React.FC<AuthorizationHistoryTableProps> = ({
  refreshSignal = 0,
  onPageData,
  onTotalChange,
}) => {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<25 | 50 | 100>(50);
  const [refreshCounter, setRefreshCounter] = useState(0);
  const [response, setResponse] = useState<{
    key: string;
    data?: AuthorizationHistoryPage;
    error?: string;
  } | null>(null);
  const snapshotId = useRef<number | null>(null);
  const requestKey = `${page}:${pageSize}:${refreshSignal}:${refreshCounter}`;
  const loading = response?.key !== requestKey;
  const history = response?.key === requestKey ? response.data || null : null;
  const error = response?.key === requestKey ? response.error || null : null;

  useEffect(() => {
    let active = true;
    void getAuthorizationHistory(page, pageSize, snapshotId.current)
      .then((result) => {
        if (!active) return;
        snapshotId.current = result.snapshot_id;
        setResponse({ key: requestKey, data: result });
        onPageData?.(result.items);
        onTotalChange?.(result.total);
      })
      .catch((requestError: unknown) => {
        if (!active) return;
        setResponse({
          key: requestKey,
          error: requestError instanceof Error
            ? requestError.message
            : 'Could not load authorization history.',
        });
      });
    return () => {
      active = false;
    };
  }, [page, pageSize, refreshSignal, refreshCounter, requestKey, onPageData, onTotalChange]);

  const total = history?.total ?? 0;
  const isCurrentPageLoaded = history?.page === page && history.page_size === pageSize;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const rangeStart = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const rangeEnd = Math.min(page * pageSize, total);

  const changePageSize = (value: string) => {
    const newSize = Number(value);
    if (newSize !== 25 && newSize !== 50 && newSize !== 100) return;
    snapshotId.current = null;
    setPage(1);
    setPageSize(newSize);
  };

  const refresh = () => {
    snapshotId.current = null;
    setPage(1);
    setRefreshCounter((current) => current + 1);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs text-slate-400">
          Newest first · stable by timestamp and transaction ID
        </div>
        <label className="flex items-center gap-2 text-xs text-slate-400">
          Rows per page
          <select
            value={pageSize}
            onChange={(event) => changePageSize(event.target.value)}
            className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 font-mono text-slate-200 focus:outline-none focus:ring-1 focus:ring-brand-500"
          >
            <option value={25}>25</option>
            <option value={50}>50</option>
            <option value={100}>100</option>
          </select>
        </label>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-rose-800 bg-rose-950/50 p-3 text-xs text-rose-200">
          {error}
          <button
            type="button"
            onClick={refresh}
            className="ml-3 rounded border border-rose-700 px-2 py-1 hover:bg-rose-900/60"
          >
            Retry
          </button>
        </div>
      )}

      <DataTable
        data={error || !history || !isCurrentPageLoaded ? [] : history.items}
        columns={transactionColumns}
        keyExtractor={(transaction) => transaction.id || transaction.transaction_ref}
        emptyMessage={loading ? 'Loading authorization records…' : 'No consumption transactions recorded in PostgreSQL'}
      />

      <div className="flex flex-col gap-3 px-1 text-[11px] text-slate-500 sm:flex-row sm:items-center sm:justify-between">
        <span aria-live="polite">
          {error
            ? 'Authorization history unavailable'
            : loading && !isCurrentPageLoaded
            ? 'Loading authorization history…'
            : `Showing ${rangeStart}-${rangeEnd} of ${total} authorization records`}
        </span>
        <nav className="flex flex-wrap items-center gap-1" aria-label="Authorization history pages">
          <button
            type="button"
            onClick={() => setPage((current) => Math.max(1, current - 1))}
            disabled={page <= 1 || loading}
            className="rounded-md border border-slate-700 px-2.5 py-1.5 text-slate-300 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Previous
          </button>
          {visiblePages(page, pageCount).map((pageNumber, index) => (
            pageNumber === 'ellipsis'
              ? <span key={`ellipsis-${index}`} className="px-1">…</span>
              : (
                <button
                  key={pageNumber}
                  type="button"
                  onClick={() => setPage(pageNumber)}
                  disabled={loading}
                  aria-current={pageNumber === page ? 'page' : undefined}
                  className={`min-w-8 rounded-md border px-2 py-1.5 font-mono ${
                    pageNumber === page
                      ? 'border-brand-500 bg-brand-600/20 text-brand-300'
                      : 'border-slate-700 text-slate-300 hover:bg-slate-800'
                  } disabled:cursor-not-allowed disabled:opacity-50`}
                >
                  {pageNumber}
                </button>
              )
          ))}
          <button
            type="button"
            onClick={() => setPage((current) => Math.min(pageCount, current + 1))}
            disabled={page >= pageCount || loading}
            className="rounded-md border border-slate-700 px-2.5 py-1.5 text-slate-300 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Next
          </button>
        </nav>
      </div>
    </div>
  );
};
