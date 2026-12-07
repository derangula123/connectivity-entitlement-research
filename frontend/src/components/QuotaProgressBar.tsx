import React from 'react';
import { formatBytes } from '../services/api';

interface QuotaProgressBarProps {
  allocatedBytes: number;
  consumedBytes: number;
  label?: string;
  showDetails?: boolean;
}

export const QuotaProgressBar: React.FC<QuotaProgressBarProps> = ({
  allocatedBytes,
  consumedBytes,
  label,
  showDetails = true,
}) => {
  const percent = allocatedBytes > 0 ? Math.min(100, Math.max(0, (consumedBytes / allocatedBytes) * 100)) : 0;
  const remainingBytes = Math.max(0, allocatedBytes - consumedBytes);

  let barColor = 'bg-brand-500';
  if (percent >= 100) {
    barColor = 'bg-rose-500';
  } else if (percent > 85) {
    barColor = 'bg-amber-500';
  }

  return (
    <div className="space-y-2">
      {label && (
        <div className="flex justify-between text-xs text-slate-300 font-medium">
          <span>{label}</span>
          <span className="font-mono text-slate-400">{percent.toFixed(1)}% consumed</span>
        </div>
      )}

      {/* Progress track */}
      <div className="h-2.5 w-full bg-slate-900 rounded-full overflow-hidden border border-slate-800 p-0.5">
        <div
          className={`h-full rounded-full transition-all duration-500 ${barColor}`}
          style={{ width: `${percent}%` }}
        />
      </div>

      {showDetails && (
        <div className="flex justify-between items-center text-[11px] font-mono text-slate-400">
          <span>
            Used: <strong className="text-slate-200">{formatBytes(consumedBytes)}</strong>
          </span>
          <span>
            Remaining: <strong className={percent >= 100 ? 'text-rose-400 font-bold' : 'text-emerald-400'}>{formatBytes(remainingBytes)}</strong>
          </span>
          <span>
            Total: <strong className="text-slate-200">{formatBytes(allocatedBytes)}</strong>
          </span>
        </div>
      )}
    </div>
  );
};
