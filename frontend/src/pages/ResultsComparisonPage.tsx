import { useEffect, useState } from 'react';
import {
  Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { downloadCsv } from '../services/api';

type ResultRow = {
  mechanism: string;
  repetition: string;
  request_count: string;
  authorized_total_bytes: string;
  quota_overshoot_bytes: string;
  accounting_difference_bytes: string;
  wall_latency_median_ms: string;
  requests_per_second: string;
};

type WorkloadResults = {
  runs: string[];
  selected_run: string | null;
  rows: ResultRow[];
  csv: string;
};

const labels: Partial<Record<string, string>> = {
  centralized: 'M1 — Centralized',
  exclusive_partition: 'M2 — Exclusive Partitioning',
  voucher: 'M3 — Voucher',
};

const apiBase = import.meta.env.VITE_API_BASE_URL || '/api';

export function ResultsComparisonPage() {
  const [run, setRun] = useState('');
  const [data, setData] = useState<WorkloadResults | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    const query = run ? `?${new URLSearchParams({ run })}` : '';

    async function loadResults() {
      setLoading(true);
      setError('');

      try {
        const response = await fetch(
          `${apiBase}/experiments/workload-results${query}`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error(`Could not load results (${response.status}).`);
        const result: WorkloadResults = await response.json();
        if (!controller.signal.aborted) setData(result);
      } catch (cause) {
        if (!controller.signal.aborted) {
          setError(cause instanceof Error ? cause.message : 'Could not load results.');
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }

    void loadResults();
    return () => controller.abort();
  }, [run]);

  const chartRows = (data?.rows ?? []).map((row) => ({
    trial: `${row.mechanism} · ${row.request_count} requests · run ${row.repetition}`,
    latency: Number(row.wall_latency_median_ms),
  }));

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <h2 className="text-2xl font-bold text-white">Results &amp; Comparison</h2>

      <div className="flex flex-wrap items-end gap-3">
        <label className="space-y-1 text-sm text-slate-300">
          <span className="block">Saved workload benchmark</span>
          <select
            value={run || data?.selected_run || ''}
            onChange={(event) => setRun(event.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-900 p-2"
          >
            {!data?.runs.length && <option value="">No saved runs</option>}
            {data?.runs.map((name) => (
              <option key={name} value={name}>{name}</option>
            ))}
          </select>
        </label>

        <button
          type="button"
          disabled={loading || !!error || !data?.selected_run}
          onClick={() => {
            if (data?.selected_run) {
              downloadCsv(`${data.selected_run}-summary.csv`, data.csv);
            }
          }}
          className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300 disabled:opacity-50"
        >
          Export CSV
        </button>
      </div>

      {loading && <p role="status">Loading benchmark results…</p>}
      {error && <p role="alert" className="text-amber-300">{error}</p>}
      {!loading && !error && !data?.rows.length && (
        <p className="text-slate-400">No workload measurements were found for this run.</p>
      )}

      {!loading && !error && !!data?.rows.length && (
        <>
          <section className="glass-card overflow-x-auto rounded-xl border p-4">
            <table className="w-full text-left text-sm text-slate-300">
              <thead className="border-b border-slate-700">
                <tr>
                  {[
                    'Mechanism', 'Repetition', 'Requests', 'Authorized (B)',
                    'Overshoot (B)', 'Accounting difference (B)',
                    'Median request latency (ms)', 'Throughput (req/s)',
                  ].map((heading) => (
                    <th key={heading} scope="col" className="p-2">{heading}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row) => (
                  <tr
                    key={`${row.mechanism}-${row.request_count}-${row.repetition}`}
                    className="border-b border-slate-800"
                  >
                    <td className="p-2">{labels[row.mechanism] ?? row.mechanism}</td>
                    <td className="p-2">{row.repetition}</td>
                    <td className="p-2">{row.request_count}</td>
                    <td className="p-2">{Number(row.authorized_total_bytes).toLocaleString()}</td>
                    <td className="p-2">{row.quota_overshoot_bytes}</td>
                    <td className="p-2">{row.accounting_difference_bytes}</td>
                    <td className="p-2">{Number(row.wall_latency_median_ms).toFixed(2)}</td>
                    <td className="p-2">{Number(row.requests_per_second).toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="glass-card rounded-xl border p-4">
            <h3 className="mb-3 font-semibold text-white">Median Request Latency (ms)</h3>
            <div className="h-72">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartRows}>
                  <CartesianGrid vertical={false} stroke="#334155" />
                  <XAxis dataKey="trial" hide />
                  <YAxis tick={{ fill: '#94a3b8' }} />
                  <Tooltip formatter={(value) => `${Number(value).toFixed(2)} ms`} />
                  <Bar dataKey="latency" name="Median latency" fill="#38bdf8" />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <p className="text-xs text-slate-400">
              Each bar is one benchmark trial. Hover over a bar to see its mechanism,
              request count, and repetition.
            </p>
          </section>

          <p className="text-sm text-slate-400">
            Revocation delay and coordination bytes per request were not measured in this workload.
          </p>
        </>
      )}
    </div>
  );
}