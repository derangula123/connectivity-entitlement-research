import React from 'react';
import { LucideIcon } from 'lucide-react';

interface MetricCardProps {
  title: string;
  value: string | number;
  subtitle?: string;
  icon?: LucideIcon;
  dataSource: 'live' | 'historical' | 'unavailable' | 'derived';
  trend?: string;
  trendPositive?: boolean;
  unit?: string;
  className?: string;
}

export const MetricCard: React.FC<MetricCardProps> = ({
  title,
  value,
  subtitle,
  icon: Icon,
  dataSource,
  trend,
  trendPositive,
  unit,
  className = '',
}) => {
  const badgeConfig = {
    live: {
      text: 'Live DB',
      classes: 'bg-emerald-950/80 text-emerald-400 border-emerald-800/40',
      dot: 'bg-emerald-500 animate-pulse',
    },
    historical: {
      text: 'Historical Run',
      classes: 'bg-blue-950/80 text-blue-400 border-blue-800/40',
      dot: 'bg-blue-500',
    },
    derived: {
      text: 'Calculated',
      classes: 'bg-purple-950/80 text-purple-400 border-purple-800/40',
      dot: 'bg-purple-500',
    },
    unavailable: {
      text: 'Not Available',
      classes: 'bg-slate-900 text-slate-400 border-slate-800 border-dashed',
      dot: 'bg-slate-500',
    },
  }[dataSource];

  return (
    <div className={`glass-card rounded-xl p-5 border shadow-lg relative overflow-hidden ${className}`}>
      {/* Top row: Title and Data Source Badge */}
      <div className="flex items-center justify-between mb-3">
        <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
          {title}
        </span>
        <span
          className={`inline-flex items-center px-2 py-0.5 rounded text-[10px] font-mono border ${badgeConfig.classes}`}
          title={`Data source: ${dataSource}`}
        >
          <span className={`w-1.5 h-1.5 rounded-full mr-1.5 ${badgeConfig.dot}`} />
          {badgeConfig.text}
        </span>
      </div>

      {/* Main value and icon */}
      <div className="flex items-baseline justify-between">
        <div className="flex items-baseline gap-1.5">
          <span className="text-2xl lg:text-3xl font-bold tracking-tight text-white font-mono">
            {value}
          </span>
          {unit && <span className="text-sm font-medium text-slate-400">{unit}</span>}
        </div>
        {Icon && (
          <div className="p-2.5 rounded-lg bg-slate-900/80 border border-slate-800 text-slate-400">
            <Icon className="w-5 h-5 text-brand-400" />
          </div>
        )}
      </div>

      {/* Bottom subtitle / trend */}
      {(subtitle || trend) && (
        <div className="mt-3 pt-3 border-t border-slate-800/80 flex items-center justify-between text-xs text-slate-400">
          {subtitle && <span>{subtitle}</span>}
          {trend && (
            <span
              className={`font-mono text-xs ${
                trendPositive ? 'text-emerald-400' : 'text-rose-400'
              }`}
            >
              {trend}
            </span>
          )}
        </div>
      )}
    </div>
  );
};
