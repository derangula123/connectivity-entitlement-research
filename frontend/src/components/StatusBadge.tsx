import React from 'react';

interface StatusBadgeProps {
  status: string;
  variant?: 'delegation' | 'outcome' | 'system' | 'mechanism';
}

export const StatusBadge: React.FC<StatusBadgeProps> = ({ status, variant = 'delegation' }) => {
  const s = (status || '').toLowerCase();

  let colorClasses = 'bg-slate-800 text-slate-300 border-slate-700';
  let label = status;

  if (s === 'active' || s === 'approved' || s === 'connected' || s === 'online' || s === 'running') {
    colorClasses = 'bg-emerald-950/70 text-emerald-300 border-emerald-700/50';
    if (s === 'active') label = 'Active';
    if (s === 'approved') label = 'Approved';
  } else if (s === 'partially_approved' || s === 'partially_redeemed' || s === 'revocation_pending' || s === 'pending') {
    colorClasses = 'bg-amber-950/70 text-amber-300 border-amber-700/50';
    if (s === 'partially_approved') label = 'Partial';
    if (s === 'revocation_pending') label = 'Revoking';
  } else if (s === 'revoked' || s === 'rejected' || s === 'failed' || s === 'disconnected' || s === 'offline') {
    colorClasses = 'bg-rose-950/70 text-rose-300 border-rose-700/50';
    if (s === 'revoked') label = 'Revoked';
    if (s === 'rejected') label = 'Rejected';
  } else if (s === 'expired') {
    colorClasses = 'bg-slate-800 text-slate-400 border-slate-700';
    label = 'Expired';
  } else if (s === 'not measured' || s === 'not implemented') {
    colorClasses = 'bg-slate-900 text-slate-400 border-slate-800 border-dashed';
  }

  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium border ${colorClasses}`}
    >
      <span className="w-1.5 h-1.5 rounded-full mr-1.5 bg-current opacity-80" />
      {label}
    </span>
  );
};
