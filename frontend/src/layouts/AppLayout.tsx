import React, { useState } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router-dom';
import {
  LayoutDashboard,
  Server,
  Layers,
  Ticket,
  PlayCircle,
  BarChart3,
  ScrollText,
  Activity,
  Database,
  Radio,
  RefreshCw,
  ExternalLink,
  ShieldCheck,
  Sun,
  Moon,
} from 'lucide-react';
import { usePolling } from '../hooks/usePolling';
import { checkBackendHealth } from '../services/api';

export const AppLayout: React.FC = () => {
  const location = useLocation();
  const [theme, setTheme] = useState<'light' | 'dark'>(
    () => document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light',
  );
  const { data: health, loading, refetch, lastUpdated } = usePolling(checkBackendHealth, 4000);

  const toggleTheme = () => {
    const nextTheme = theme === 'light' ? 'dark' : 'light';
    setTheme(nextTheme);
    document.documentElement.dataset.theme = nextTheme;
    try {
      localStorage.setItem('connectivity-platform-theme', nextTheme);
    } catch {
      // Theme still changes for this page view if storage is unavailable.
    }
  };

  const navItems = [
    {
      to: '/',
      label: 'Overview Dashboard',
      subtitle: 'System Telemetry & Quota Summary',
      icon: LayoutDashboard,
    },
    {
      to: '/mechanism-1',
      label: '1. Centralized Quota',
      subtitle: 'Synchronous Central ACID Enforcement',
      icon: Server,
    },
    {
      to: '/mechanism-2',
      label: '2. Exclusive Partitioning',
      subtitle: 'Bounded Local Allocation & Batch Sync',
      icon: Layers,
    },
    {
      to: '/mechanism-3',
      label: '3. Token Delegation',
      subtitle: 'Voucher Redemptions & Reconciliation',
      icon: Ticket,
    },
    {
      to: '/experiments',
      label: 'Experiment Runner',
      subtitle: 'Parameterized Benchmark Workloads',
      icon: PlayCircle,
    },
    {
      to: '/results',
      label: 'Results & Comparison',
      subtitle: 'Comparative Evaluation Across Mechanisms',
      icon: BarChart3,
    },
    {
      to: '/events',
      label: 'Event & Gateway Logs',
      subtitle: 'Real Traffic & Access Decisions',
      icon: ScrollText,
    },
  ];

  return (
    <div className="flex h-screen bg-slate-950 text-slate-100 overflow-hidden font-sans">
      {/* Sidebar */}
      <aside className="w-72 bg-slate-900/90 border-r border-slate-800/80 flex flex-col shrink-0 z-20">
        {/* Academic Header */}
        <div className="p-5 border-b border-slate-800/80 bg-slate-950/40">
          <div className="flex items-center gap-2 mb-1.5">
            <span className="w-2 h-2 rounded-full bg-brand-400" />
            <span className="text-[10px] font-mono tracking-wider uppercase text-brand-400 font-semibold">
              HAW Kiel Research Platform
            </span>
          </div>
          <h1 className="text-base font-bold tracking-tight text-white flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-brand-400" />
            Connectivity Entitlement
          </h1>
          <p className="text-[11px] text-slate-400 mt-1 leading-snug">
            Bounded, revocable, accountable delegation across multi-domain networks.
          </p>
        </div>

        {/* Navigation Links */}
        <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-1.5">
          <div className="text-[10px] font-mono uppercase tracking-wider text-slate-400 px-3 pb-1">
            Research Evaluation
          </div>
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = location.pathname === item.to;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                className={`flex items-start gap-3 px-3.5 py-2.5 rounded-xl transition-all group ${
                  isActive
                    ? 'bg-brand-600/15 border border-brand-500/40 text-brand-200 shadow-sm'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/50 border border-transparent'
                }`}
              >
                <Icon
                  className={`w-4 h-4 mt-0.5 shrink-0 ${
                    isActive ? 'text-brand-400' : 'text-slate-500 group-hover:text-slate-300'
                  }`}
                />
                <div className="min-w-0">
                  <div className="text-xs font-semibold tracking-tight truncate leading-tight">
                    {item.label}
                  </div>
                  <div className="text-[10px] text-slate-400 truncate mt-0.5 font-normal">
                    {item.subtitle}
                  </div>
                </div>
              </NavLink>
            );
          })}
        </nav>

        {/* System Node Telemetry */}
        <div className="p-4 border-t border-slate-800/80 bg-slate-950/60 text-xs space-y-2">
          <div className="flex items-center justify-between text-[11px] text-slate-400 font-mono">
            <span>RESEARCH NODE</span>
            <span className="text-brand-400">HAW-B1</span>
          </div>
          <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
            <div className="p-2 rounded-lg bg-slate-900 border border-slate-800">
              <span className="text-slate-400 block text-[9px]">ENFORCEMENT</span>
              <span className="text-slate-200 font-semibold">Point B1</span>
            </div>
            <div className="p-2 rounded-lg bg-slate-900 border border-slate-800">
              <span className="text-slate-400 block text-[9px]">GATEWAY PORT</span>
              <span className="text-slate-200 font-semibold">:8888</span>
            </div>
          </div>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        {/* Top Status Bar */}
        <header className="h-14 bg-slate-900/60 border-b border-slate-800/80 px-6 flex items-center justify-between shrink-0 backdrop-blur z-10">
          {/* Left: System Status Pills */}
          <div className="flex items-center gap-4 text-xs font-mono">
            {/* Backend status */}
            <div className="flex items-center gap-2 px-2.5 py-1 rounded-md bg-slate-950/70 border border-slate-800">
              <Activity className="w-3.5 h-3.5 text-slate-400" />
              <span className="text-slate-400">FastAPI:</span>
              <span
                className={`font-semibold flex items-center gap-1.5 ${
                  health?.backend === 'online' ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    health?.backend === 'online' ? 'bg-emerald-400 animate-pulse' : 'bg-rose-400'
                  }`}
                />
                {health?.backend || 'checking'}
              </span>
            </div>

            {/* DB Status */}
            <div className="flex items-center gap-2 px-2.5 py-1 rounded-md bg-slate-950/70 border border-slate-800">
              <Database className="w-3.5 h-3.5 text-slate-400" />
              <span className="text-slate-400">PostgreSQL:</span>
              <span
                className={`font-semibold flex items-center gap-1.5 ${
                  health?.database === 'connected' ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    health?.database === 'connected' ? 'bg-emerald-400' : 'bg-rose-400'
                  }`}
                />
                {health?.database || 'unknown'}
              </span>
            </div>

            {/* Gateway Status */}
            <div className="flex items-center gap-2 px-2.5 py-1 rounded-md bg-slate-950/70 border border-slate-800">
              <Radio className="w-3.5 h-3.5 text-slate-400" />
              <span className="text-slate-400">Wi-Fi Gateway:</span>
              <span
                className={`font-semibold flex items-center gap-1.5 ${
                  health?.gateway === 'running' ? 'text-emerald-400' : 'text-amber-400'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    health?.gateway === 'running' ? 'bg-emerald-400' : 'bg-amber-400'
                  }`}
                />
                {health?.gateway || 'offline'}
              </span>
            </div>
          </div>

          {/* Right: Refresh & Timestamps */}
          <div className="flex items-center gap-3">
            <span className="text-[11px] font-mono text-slate-400 hidden md:inline">
              Refreshed: {lastUpdated ? lastUpdated.toLocaleTimeString() : '...'}
            </span>
            <button
              type="button"
              onClick={toggleTheme}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1.5 text-xs text-slate-300 transition-colors hover:bg-slate-700 hover:text-white"
              aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} mode`}
              title={`Switch to ${theme === 'light' ? 'dark' : 'light'} mode`}
            >
              {theme === 'light'
                ? <Moon className="h-3.5 w-3.5" />
                : <Sun className="h-3.5 w-3.5" />}
              <span>{theme === 'light' ? 'Dark' : 'Light'}</span>
            </button>
            <button
              onClick={() => refetch()}
              disabled={loading}
              className="p-1.5 rounded-lg bg-slate-800/80 hover:bg-slate-700 text-slate-300 hover:text-white transition-colors border border-slate-700"
              title="Refresh telemetry"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-brand-400' : ''}`} />
            </button>
          </div>
        </header>

        {/* Page Container */}
        <main className="flex-1 overflow-y-auto p-6 md:p-8 bg-slate-950">
          <Outlet />
        </main>
      </div>
    </div>
  );
};
