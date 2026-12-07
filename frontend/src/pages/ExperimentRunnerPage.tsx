import { useState } from 'react';
import { Check, Copy, Sliders, Terminal } from 'lucide-react';

const scenarios = [
  {
    id: 'quota_enforcement',
    title: '1. Quota Enforcement',
    coverage: 'M1 Centralized · M2 Exclusive Partitioning · M3 Voucher',
    description: 'Run the default workload for the selected mechanism or compare all three.',
    script: 'experiments/run_workload_experiments.py',
    defaultRepetitions: 5,
  },
  {
    id: 'quota_exhaustion',
    title: '2. Quota Exhaustion',
    coverage: 'M1 Centralized · M2 Exclusive Partitioning · M3 Voucher',
    description: 'Check that each mechanism stops authorizing usage when its quota is exhausted.',
    script: 'backend/test_quota_exhaustion.py',
    defaultRepetitions: null,
  },
  {
    id: 'delegation_revocation',
    title: '3. Delegation Revocation',
    coverage: 'M3 Voucher',
    description: 'Check that voucher revocation blocks further redemption and preserves previously redeemed usage.',
    script: 'backend/test_revocation.py',
    defaultRepetitions: null,
  },
  {
    id: 'expiration',
    title: '4. Entitlement Expiration',
    coverage: 'M1 Centralized',
    description: 'Check that an expired delegation is rejected and authorizes zero bytes.',
    script: 'backend/test_expiration.py',
    defaultRepetitions: null,
  },
  {
    id: 'concurrent_consumption',
    title: '5. Concurrent Multi-Client Consumption',
    coverage: 'M1 Centralized',
    description: 'Send concurrent authorization requests from B1 and B2 and measure whether total authorization exceeds the available quota.',
    script: 'backend/run_concurrency_experiments.py',
    defaultRepetitions: null,
  },
  {
    id: 'cross_domain_coordination',
    title: '6. Cross-Domain Coordination & Reconciliation',
    coverage: 'M2 Exclusive Partitioning · M3 Voucher',
    description: 'Compare how partition and voucher usage is reconciled across enforcement points.',
    script: 'experiments/run_reconciliation_experiments.py',
    defaultRepetitions: 1,
  },
];

const inputClass =
  'w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-200 focus:border-brand-500 focus:outline-none';

const mechanismLabels: Record<string, string> = {
  centralized: 'M1 — Centralized',
  exclusive_partition: 'M2 — Exclusive Partitioning',
  voucher: 'M3 — Voucher',
};

export const ExperimentRunnerPage = () => {
  const [scenarioId, setScenarioId] = useState(scenarios[0].id);
  const [mechanism, setMechanism] = useState('all');
  const [repetitions, setRepetitions] = useState('');
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'error'>('idle');

  const scenario = scenarios.find((item) => item.id === scenarioId) ?? scenarios[0];
  const supportsRepetitions = scenario.defaultRepetitions !== null;
  const repetitionCount =
    repetitions === '' ? scenario.defaultRepetitions : Number(repetitions);
  const validRepetitions =
    !supportsRepetitions ||
    (repetitionCount !== null &&
      Number.isSafeInteger(repetitionCount) &&
      repetitionCount >= 1);

  const baseCommand =
    `& ".\\backend\\.venv\\Scripts\\python.exe" "${scenario.script}"`;

  const mechanismArg =
    scenario.id === 'quota_enforcement' && mechanism !== 'all'
      ? ` --mechanism ${mechanism}`
      : '';

  const outputDirArg =
    scenario.id === 'quota_enforcement'
      ? ' --output-dir "experiments/results/ui-benchmark-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"'
      : '';

  const command = supportsRepetitions
    ? `${baseCommand} --repetitions ${repetitionCount}${mechanismArg}${outputDirArg}`
    : baseCommand;
  async function handleCopy() {
    if (!validRepetitions) return;

    try {
      await navigator.clipboard.writeText(command);
      setCopyStatus('copied');
    } catch {
      setCopyStatus('error');
    }
  }

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="border-b border-slate-800 pb-4">
        <h2 className="text-2xl font-bold tracking-tight text-white">
          Experiment Runner
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          Choose a research scenario and copy its PowerShell command.
        </p>
      </header>

      <div className="grid gap-6 lg:grid-cols-3">
        <section className="glass-card space-y-4 rounded-xl border p-5 shadow-lg lg:col-span-2">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
            <Sliders className="h-4 w-4 text-brand-400" />
            Experiment Parameters
          </h3>

          <div className="space-y-2">
            <label htmlFor="experiment-scenario" className="block text-sm text-slate-300">
              Research Test Scenario
            </label>
            <select
              id="experiment-scenario"
              value={scenarioId}
              onChange={(event) => {
                setScenarioId(event.target.value);
                setRepetitions('');
                setCopyStatus('idle');
              }}
              className={inputClass}
            >
              {scenarios.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1 rounded-lg border border-slate-800 p-3 text-sm">
            <p className="font-medium text-slate-200">
              {scenario.id === 'quota_enforcement' && mechanism !== 'all'
                ? {
                    centralized: 'M1 — Centralized',
                    exclusive_partition: 'M2 — Exclusive Partitioning',
                    voucher: 'M3 — Voucher',
                  }[mechanism]
                : scenario.coverage}
            </p>
            <p className="text-slate-400">{scenario.description}</p>
          </div>

          {scenario.id === 'quota_enforcement' && (
            <div className="max-w-xs space-y-2">
              <label
                htmlFor="experiment-mechanism"
                className="block text-sm text-slate-300"
              >
                Mechanism
              </label>
              <select
                id="experiment-mechanism"
                value={mechanism}
                onChange={(event) => {
                  setMechanism(event.target.value);
                  setCopyStatus('idle');
                }}
                className={inputClass}
              >
                <option value="all">All mechanisms</option>
                <option value="centralized">M1 — Centralized</option>
                <option value="exclusive_partition">M2 — Exclusive Partitioning</option>
                <option value="voucher">M3 — Voucher</option>
              </select>
            </div>
          )}

          {supportsRepetitions && (
            <div className="max-w-xs space-y-2">
              <label htmlFor="experiment-repetitions" className="block text-sm text-slate-300">
                Repetitions
              </label>
              <input
                id="experiment-repetitions"
                type="number"
                min={1}
                step={1}
                value={repetitions}
                placeholder={String(scenario.defaultRepetitions)}
                aria-invalid={!validRepetitions}
                onChange={(event) => {
                  setRepetitions(event.target.value);
                  setCopyStatus('idle');
                }}
                className={inputClass}
              />
              {validRepetitions ? (
                <p className="text-xs text-slate-400">
                  Default: {scenario.defaultRepetitions}
                </p>
              ) : (
                <p role="alert" className="text-xs text-amber-300">
                  Enter a positive whole number of repetitions.
                </p>
              )}
            </div>
          )}
        </section>

        <section className="glass-card min-w-0 space-y-3 rounded-xl border p-5 shadow-lg">
          <div className="flex items-center justify-between gap-3">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
              <Terminal className="h-4 w-4 text-brand-400" />
              Backend Runner Command
            </h3>
            <button
              type="button"
              disabled={!validRepetitions}
              onClick={() => void handleCopy()}
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 disabled:opacity-50"
            >
              {copyStatus === 'copied' ? (
                <Check className="h-3 w-3 text-emerald-400" />
              ) : (
                <Copy className="h-3 w-3" />
              )}
              {copyStatus === 'copied' ? 'Copied' : 'Copy'}
            </button>
          </div>

          {validRepetitions && (
            <pre className="select-all whitespace-pre-wrap break-all rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-brand-300">
              <code>{command}</code>
            </pre>
          )}

          <p className="text-xs text-slate-400">
            Run this command in PowerShell from the repository root.
          </p>

          {copyStatus === 'error' && (
            <p role="alert" className="text-xs text-amber-300">
              Clipboard access failed. Select and copy the command directly.
            </p>
          )}
        </section>
      </div>
    </div>
  );
};