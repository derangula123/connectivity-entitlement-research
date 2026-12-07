import React, { useState } from 'react';
import {
  Ticket,
  Shield,
  RefreshCw,
  Lock,
  Clock,
  ArrowRightLeft,
  AlertCircle,
  FileCheck,
  Ban,
  CheckCircle2,
} from 'lucide-react';
import { usePolling } from '../hooks/usePolling';
import {
  GatewayApiError,
  getGatewayAdminSession,
  getVouchers,
  getDelegations,
  issueM3Voucher,
  redeemM3Voucher,
  syncM3Vouchers,
  revokeM3Delegation,
  formatBytes,
  formatDate,
  getManagedGatewayStatus,
  startManagedGateway,
  stopManagedGateway,
} from '../services/api';
import { Link } from 'react-router-dom';
import { StatusBadge } from '../components/StatusBadge';
import { QuotaProgressBar } from '../components/QuotaProgressBar';
import { DataTable, Column } from '../components/DataTable';
import { Voucher } from '../types';

export const MechanismTokenPage: React.FC = () => {
  const { data: vouchers, loading, refetch } = usePolling(getVouchers, 3000);
    const { data: delegations, refetch: refetchDelegations } = usePolling(getDelegations, 5000);
  const [delegationRef, setDelegationRef] = useState('');
  const [enforcementPoint, setEnforcementPoint] = useState('');
  const [voucherMb, setVoucherMb] = useState('');
  const [issuing, setIssuing] = useState(false);
  const [issueResult, setIssueResult] = useState<{
    kind: 'success' | 'error' | 'login';
    text: string;
  } | null>(null);

  const activeDelegations = (delegations ?? []).filter(
    (delegation) =>
      delegation.status === 'active' &&
      Date.parse(delegation.expires_at) > Date.now(),
  );

  async function handleIssueVoucher(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (issuing) return;

    const point = enforcementPoint.trim();
    const valueBytes = Number(voucherMb) * 1_000_000;

    if (
      !activeDelegations.some((item) => item.delegation_ref === delegationRef) ||
      !point ||
      !Number.isSafeInteger(valueBytes) ||
      valueBytes <= 0
    ) {
      setIssueResult({
        kind: 'error',
        text: 'Select an active delegation and enter an enforcement point and a valid voucher value.',
      });
      return;
    }

    setIssuing(true);
    setIssueResult(null);
    let issueRequested = false;

    try {
      const session = await getGatewayAdminSession();
      issueRequested = true;
      const voucher = await issueM3Voucher(
        delegationRef,
        point,
        valueBytes,
        session.csrf_token,
      );
      const maskedRef =
        `${voucher.voucher_ref.slice(0, 8)}...${voucher.voucher_ref.slice(-4)}`;
      setIssueResult({
        kind: 'success',
        text: `Issued and provisioned ${formatBytes(voucher.value_bytes)} at ${point}. Voucher: ${maskedRef}.`,
      });
      setVoucherMb('');
      await refetch();
    } catch (error) {
      if (error instanceof GatewayApiError && error.status === 401) {
        setIssueResult({
          kind: 'login',
          text: 'Sign in as a gateway administrator on M2, then return to M3.',
        });
      } else {
        const message = error instanceof Error ? error.message : 'Request failed.';
        setIssueResult({
          kind: 'error',
          text: issueRequested
            ? `${message} Check the voucher register before retrying.`
            : message,
        });
        if (issueRequested) await refetch();
      }
    } finally {
      setIssuing(false);
    }
  }

    const [redeemRef, setRedeemRef] = useState('');
  const [redeemPoint, setRedeemPoint] = useState('B1');
  const [redeemMb, setRedeemMb] = useState('');
  const [redeeming, setRedeeming] = useState(false);
  const [redeemResult, setRedeemResult] = useState<{
    text: string;
    isError: boolean;
  } | null>(null);

  const redeemableVouchers = (vouchers ?? []).filter(
    (voucher) =>
      voucher.voucher_ref &&
      ['issued', 'partially_redeemed'].includes(voucher.status) &&
      Date.parse(voucher.expires_at) > Date.now(),
  );

  async function handleRedeemVoucher(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (redeeming) return;

    const point = redeemPoint.trim();
    const requestedBytes = Number(redeemMb) * 1_000_000;

    if (
      !redeemableVouchers.some((voucher) => voucher.voucher_ref === redeemRef) ||
      !point ||
      !Number.isSafeInteger(requestedBytes) ||
      requestedBytes <= 0
    ) {
      setRedeemResult({
        isError: true,
        text: 'Select a voucher and enter an enforcement point and a positive whole number of MB.',
      });
      return;
    }

    setRedeeming(true);
    setRedeemResult(null);

    try {
      const session = await getGatewayAdminSession();
      const result = await redeemM3Voucher(
        redeemRef,
        point,
        requestedBytes,
        session.csrf_token,
      );

      const decision = {
        approved: 'Approved',
        partially_approved: 'Partially approved',
        rejected: 'Rejected',
      }[result.outcome];

      setRedeemResult({
        isError: result.outcome === 'rejected',
        text: `${decision} at ${point}. Requested ${formatBytes(result.requested_bytes)}. Authorized ${formatBytes(result.authorized_bytes)}. Remaining locally ${formatBytes(result.voucher_remaining_bytes)}.`,
      });
      setRedeemMb('');
    } catch (error) {
      const needsLogin = error instanceof GatewayApiError && error.status === 401;
      setRedeemResult({
        isError: true,
        text: needsLogin
          ? 'Sign in as a gateway administrator on M2, then return to M3.'
          : error instanceof Error
            ? error.message
            : 'Voucher redemption failed.',
      });
    } finally {
      setRedeeming(false);
    }
  }

    const [syncDelegationRef, setSyncDelegationRef] = useState('');
  const [syncPoint, setSyncPoint] = useState('B1');
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<{
    text: string;
    isError: boolean;
  } | null>(null);

  const voucherDelegationIds = new Set(
    (vouchers ?? []).map((voucher) => voucher.delegation_id),
  );
  const syncDelegations = (delegations ?? []).filter(
    (delegation) => voucherDelegationIds.has(delegation.id),
  );


  const [revokeDelegationRef, setRevokeDelegationRef] = useState('');
  const [revoking, setRevoking] = useState(false);
  const [revokeResult, setRevokeResult] = useState<{
    text: string;
    isError: boolean;
  } | null>(null);

  const revocableDelegations = syncDelegations.filter((delegation) =>
    ['active', 'revocation_pending', 'revoked'].includes(delegation.status),
  );

  async function handleRevokeM3(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (revoking || !revokeDelegationRef) return;

    setRevoking(true);
    setRevokeResult(null);
    try {
      const session = await getGatewayAdminSession();
      const result = await revokeM3Delegation(revokeDelegationRef, session.csrf_token);
      setRevokeResult({
        isError: result.status !== 'revoked',
        text: result.status === 'revoked'
          ? 'Voucher revocation applied at every recorded enforcement point.'
          : `Revocation pending at ${result.pending_enforcement_points.join(', ')}. Submit again to retry.`,
      });
      await Promise.allSettled([refetch(), refetchDelegations()]);
    } catch (error) {
      setRevokeResult({
        isError: true,
        text: error instanceof GatewayApiError && error.status === 401
          ? 'Sign in as a gateway administrator on M2, then return to M3.'
          : error instanceof Error ? error.message : 'Voucher revocation failed.',
      });
    } finally {
      setRevoking(false);
    }
  }




  async function handleSyncVouchers(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (syncing) return;

    const point = syncPoint.trim();
    if (
      !point ||
      !syncDelegations.some((item) => item.delegation_ref === syncDelegationRef)
    ) {
      setSyncResult({
        isError: true,
        text: 'Select a delegation and enter an enforcement point.',
      });
      return;
    }

    setSyncing(true);
    setSyncResult(null);

    try {
      const session = await getGatewayAdminSession();
      const result = await syncM3Vouchers(
        syncDelegationRef,
        point,
        session.csrf_token,
      );
      setSyncResult({
        isError: false,
        text: `Sync complete at ${point}. Transactions synchronized: ${result.transactions_synchronized}. Central redeemed total for this delegation: ${formatBytes(result.central_consumed_quota_bytes)}.`,
      });
      await refetch();
    } catch (error) {
      setSyncResult({
        isError: true,
        text:
          error instanceof GatewayApiError && error.status === 401
            ? 'Sign in as a gateway administrator on M2, then return to M3.'
            : error instanceof Error
              ? error.message
              : 'Voucher synchronization failed.',
      });
    } finally {
      setSyncing(false);
    }
  }
    const [gatewayVoucherRef, setGatewayVoucherRef] = useState('');
  const [gatewayPoint, setGatewayPoint] = useState('B1');
  const [gatewayHost, setGatewayHost] = useState('');
  const [gatewayClientIp, setGatewayClientIp] = useState('');
  const [gatewayBusy, setGatewayBusy] = useState(false);
  const [gatewayMessage, setGatewayMessage] = useState<{
    text: string;
    error: boolean;
  } | null>(null);

  async function handleM3Gateway(action: 'start' | 'stop') {
    if (gatewayBusy) return;

    setGatewayBusy(true);
    setGatewayMessage(null);

    try {
      const session = await getGatewayAdminSession();

      if (action === 'stop') {
        const current = await getManagedGatewayStatus();
        if (current.configuration?.mechanism !== 'M3') {
          throw new Error('There is no managed M3 gateway to stop.');
        }

        const result = await stopManagedGateway(session.csrf_token);
        setGatewayMessage({ text: `Gateway status: ${result.state}.`, error: false });
        return;
      }

      const voucher = redeemableVouchers.find(
        (item) => item.voucher_ref === gatewayVoucherRef,
      );
      const ref =
        voucher?.delegation_ref ??
        delegations?.find((item) => item.id === voucher?.delegation_id)?.delegation_ref;
      const point = gatewayPoint.trim();
      const host = gatewayHost.trim();
      const clientIp = gatewayClientIp.trim();

      if (!voucher || !ref || !point || !host || !clientIp) {
        throw new Error('Select a voucher and enter the enforcement point and both IP addresses.');
      }

      const result = await startManagedGateway(session.csrf_token, {
        host,
        port: 8888,
        enforcement_point: point,
        client_ip: clientIp,
        delegation_ref: ref,
        mechanism: 'voucher',
        voucher_ref: voucher.voucher_ref,
      });

      setGatewayMessage({
        text: `${result.configuration?.mechanism ?? 'Gateway'} · ${result.state}.`,
        error: false,
      });
    } catch (error) {
      setGatewayMessage({
        error: true,
        text:
          error instanceof GatewayApiError && error.status === 401
            ? 'Sign in as a gateway administrator on M2, then return to M3.'
            : error instanceof Error
              ? error.message
              : 'Gateway request failed.',
      });
    } finally {
      setGatewayBusy(false);
    }
  }
  const totalVoucherValue = vouchers?.reduce((acc, v) => acc + Number(v.value_bytes), 0) || 0;
  const totalVoucherRedeemed = vouchers?.reduce((acc, v) => acc + Number(v.redeemed_bytes), 0) || 0;

  const voucherColumns: Column<Voucher>[] = [
    {
      key: 'voucher_ref',
      header: 'Voucher Ref (Masked Token)',
      render: (v) => (
        <div>
          <div className="font-mono text-xs font-semibold text-brand-300">
            {v.voucher_ref ? `${v.voucher_ref.slice(0, 8)}...${v.voucher_ref.slice(-4)}` : 'N/A'}
          </div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            Delegation ID: #{v.delegation_id}
          </div>
        </div>
      ),
    },
    {
      key: 'value_bytes',
      header: 'Entitlement Value',
      render: (v) => (
        <div className="w-40">
          <QuotaProgressBar
            allocatedBytes={v.value_bytes}
            consumedBytes={v.redeemed_bytes}
            showDetails={false}
          />
          <div className="flex justify-between text-[10px] font-mono text-slate-400 mt-1">
            <span>Redeemed: {formatBytes(v.redeemed_bytes)}</span>
            <span>Total: {formatBytes(v.value_bytes)}</span>
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (v) => <StatusBadge status={v.status} />,
      sortable: true,
    },
    {
      key: 'issued_at',
      header: 'Issued At',
      render: (v) => <span className="font-mono text-[11px] text-slate-400">{formatDate(v.issued_at)}</span>,
    },
    {
      key: 'expires_at',
      header: 'Expires At',
      render: (v) => <span className="font-mono text-[11px] text-slate-400">{formatDate(v.expires_at)}</span>,
    },
  ];

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-purple-950 border border-purple-800 text-purple-300">
              Backend Service Prototype
            </span>
            <span className="text-xs text-slate-400 font-mono">Mechanism 3: Cryptographic / Voucher Delegation</span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight text-white mt-1">
            Mechanism 3 — Token-Based Delegation (Vouchers)
          </h2>
          <p className="text-xs text-slate-400 mt-0.5">
            Decentralized entitlement delegation via bearer vouchers redeemable at disconnected edge points with periodic reconciliation.
          </p>
        </div>

        <button
          onClick={() => refetch()}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-800 hover:bg-slate-800 text-slate-300 transition-colors"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh Vouchers
        </button>
      </div>

      {/* Mechanism Architecture & Security Note */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-3">
        <div className="flex items-center gap-2 text-brand-300 font-semibold text-sm">
          <Shield className="w-4 h-4" />
          Voucher Delegation Semantics & Safety
        </div>
        <p className="text-xs text-slate-300 leading-relaxed">
          In Mechanism 3, a delegator issues a token (<code className="text-slate-300 font-mono">voucher_ref</code>) representing a bounded quantity of connectivity. The token can be presented to edge gateways without contacting the central database. <strong>Security invariant:</strong> Secret credentials and raw signing material are never stored in plain text or rendered in this UI.
        </p>
        <div className="p-3 bg-slate-900/60 rounded-lg border border-slate-800 text-xs text-slate-400 space-y-1">
          <div className="font-semibold text-slate-300 flex items-center gap-1.5">
            <Lock className="w-3.5 h-3.5 text-purple-400" />
            Double-Spending & Reconciliation Trade-off
          </div>
          <p>
            Vouchers allow offline edge operation, but risk <em>overshoot / double-spending</em> if the same voucher is concurrently redeemed at two partitioned enforcement points. The background reconciliation runner (<code className="text-slate-300 font-mono">experiments/run_reconciliation_experiments.py</code>) audits duplicate redemptions post-facto.
          </p>
        </div>
      </div>

      {/* Aggregate Metrics */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Total Vouchers Issued</div>
          <div className="text-2xl font-bold font-mono text-white">{vouchers?.length || 0}</div>
          <div className="text-xs text-slate-400">Total face value: {formatBytes(totalVoucherValue)}</div>
        </div>
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Redeemed Value</div>
          <div className="text-2xl font-bold font-mono text-amber-400">{formatBytes(totalVoucherRedeemed)}</div>
          <div className="text-xs text-slate-400">
            {totalVoucherValue > 0 ? ((totalVoucherRedeemed / totalVoucherValue) * 100).toFixed(1) : 0}% total redemption rate
          </div>
        </div>
        <div className="glass-card rounded-xl p-4 border shadow space-y-1">
          <div className="text-[11px] font-mono uppercase text-slate-400">Unredeemed Float</div>
          <div className="text-2xl font-bold font-mono text-emerald-400">
            {formatBytes(Math.max(0, totalVoucherValue - totalVoucherRedeemed))}
          </div>
          <div className="text-xs text-slate-400">Potential edge liability</div>
        </div>
      </div>
            <form
        onSubmit={handleIssueVoucher}
        className="glass-card rounded-xl p-5 border shadow-lg space-y-4"
      >
        <h3 className="text-sm font-semibold text-white">Issue Voucher</h3>

        <fieldset disabled={issuing} className="grid gap-3 md:grid-cols-3">
          <label className="space-y-1 text-xs text-slate-300">
            <span>Active delegation</span>
            <select
              required
              value={delegationRef}
              onChange={(event) => setDelegationRef(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            >
              <option value="">Select a delegation</option>
              {activeDelegations.map((delegation) => (
                <option key={delegation.id} value={delegation.delegation_ref}>
                  #{delegation.id} · {delegation.delegator_id} → {delegation.delegatee_id}
                </option>
              ))}
            </select>
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Enforcement point</span>
            <input
              required
              value={enforcementPoint}
              onChange={(event) => setEnforcementPoint(event.target.value)}
              placeholder="B1"
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Voucher value (MB)</span>
            <input
              required
              type="number"
              min="0.000001"
              step="0.000001"
              value={voucherMb}
              onChange={(event) => setVoucherMb(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>
        </fieldset>

        {delegations && activeDelegations.length === 0 && (
          <p className="text-xs text-slate-400">
            No active, unexpired delegations are available.
          </p>
        )}

        <button
          type="submit"
          disabled={issuing || activeDelegations.length === 0}
          className="rounded-lg border border-brand-500/40 bg-brand-600/15 px-3 py-2 text-xs font-medium text-brand-200 disabled:opacity-50"
        >
          {issuing ? 'Issuing voucher…' : 'Issue Voucher'}
        </button>

        {issueResult && (
          <p
            role={issueResult.kind === 'success' ? 'status' : 'alert'}
            className={`text-xs ${
              issueResult.kind === 'success' ? 'text-emerald-400' : 'text-amber-300'
            }`}
          >
            {issueResult.text}{' '}
            {issueResult.kind === 'login' && (
              <Link to="/mechanism-2" className="underline">
                Open M2
              </Link>
            )}
          </p>
        )}
      </form>
      
            <form
        onSubmit={handleRedeemVoucher}
        className="glass-card rounded-xl p-5 border shadow-lg space-y-4"
      >
        <h3 className="text-sm font-semibold text-white">Redeem Voucher</h3>

        <fieldset disabled={redeeming} className="grid gap-3 md:grid-cols-3">
          <label className="space-y-1 text-xs text-slate-300">
            <span>Voucher</span>
            <select
              required
              value={redeemRef}
              onChange={(event) => setRedeemRef(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            >
              <option value="">Select a voucher</option>
              {redeemableVouchers.map((voucher) => (
                <option key={voucher.id} value={voucher.voucher_ref}>
                  {voucher.voucher_ref.slice(0, 8)}...{voucher.voucher_ref.slice(-4)}
                  {' · '}Delegation #{voucher.delegation_id}
                </option>
              ))}
            </select>
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Enforcement point</span>
            <input
              required
              value={redeemPoint}
              onChange={(event) => setRedeemPoint(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Request (MB)</span>
            <input
              required
              type="number"
              min="1"
              step="1"
              value={redeemMb}
              onChange={(event) => setRedeemMb(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>
        </fieldset>

        <button
          type="submit"
          disabled={redeeming || redeemableVouchers.length === 0}
          className="rounded-lg border border-brand-500/40 bg-brand-600/15 px-3 py-2 text-xs font-medium text-brand-200 disabled:opacity-50"
        >
          {redeeming ? 'Redeeming…' : 'Redeem Voucher'}
        </button>

        {redeemResult && (
          <p
            role={redeemResult.isError ? 'alert' : 'status'}
            className={`text-xs ${redeemResult.isError ? 'text-amber-300' : 'text-emerald-400'}`}
          >
            {redeemResult.text}
          </p>
        )}
      </form>

            <form
        onSubmit={handleSyncVouchers}
        className="glass-card rounded-xl p-5 border shadow-lg space-y-4"
      >
        <h3 className="text-sm font-semibold text-white">Sync Voucher Usage</h3>

        <fieldset disabled={syncing} className="grid gap-3 md:grid-cols-2">
          <label className="space-y-1 text-xs text-slate-300">
            <span>Delegation</span>
            <select
              required
              value={syncDelegationRef}
              onChange={(event) => setSyncDelegationRef(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            >
              <option value="">Select a delegation</option>
              {syncDelegations.map((delegation) => (
                <option key={delegation.id} value={delegation.delegation_ref}>
                  #{delegation.id} · {delegation.delegator_id} → {delegation.delegatee_id}
                </option>
              ))}
            </select>
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Enforcement point</span>
            <input
              required
              value={syncPoint}
              onChange={(event) => setSyncPoint(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>
        </fieldset>

        <button
          type="submit"
          disabled={syncing || syncDelegations.length === 0}
          className="rounded-lg border border-brand-500/40 bg-brand-600/15 px-3 py-2 text-xs font-medium text-brand-200 disabled:opacity-50"
        >
          {syncing ? 'Synchronizing…' : 'Sync Voucher Usage'}
        </button>

        {syncResult && (
          <p
            role={syncResult.isError ? 'alert' : 'status'}
            className={`text-xs ${syncResult.isError ? 'text-amber-300' : 'text-emerald-400'}`}
          >
            {syncResult.text}
          </p>
        )}
      </form>



      <form onSubmit={handleRevokeM3} className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <h3 className="text-sm font-semibold text-white">Revoke Voucher Delegation</h3>

        <label className="block space-y-1 text-xs text-slate-300">
          <span>Delegation</span>
          <select
            required
            disabled={revoking}
            value={revokeDelegationRef}
            onChange={(event) => {
              setRevokeDelegationRef(event.target.value);
              setRevokeResult(null);
            }}
            className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
          >
            <option value="">Select a delegation</option>
            {revocableDelegations.map((delegation) => (
              <option key={delegation.id} value={delegation.delegation_ref}>
                #{delegation.id} · {delegation.delegator_id} → {delegation.delegatee_id}
              </option>
            ))}
          </select>
        </label>

        <button
          type="submit"
          disabled={revoking || !revokeDelegationRef}
          className="rounded-lg border border-rose-500/40 bg-rose-600/15 px-3 py-2 text-xs font-medium text-rose-200 disabled:opacity-50"
        >
          {revoking ? 'Applying revocation…' : 'Revoke Voucher Delegation'}
        </button>

        {revokeResult && (
          <p role={revokeResult.isError ? 'alert' : 'status'} className="text-xs text-slate-200">
            {revokeResult.text}
          </p>
        )}
      </form>


  

      
            <form
        onSubmit={(event) => {
          event.preventDefault();
          void handleM3Gateway('start');
        }}
        className="glass-card rounded-xl p-5 border shadow-lg space-y-4"
      >
        <h3 className="text-sm font-semibold text-white">M3 Live Gateway</h3>

        <fieldset disabled={gatewayBusy} className="grid gap-3 md:grid-cols-2">
          <label className="space-y-1 text-xs text-slate-300">
            <span>Voucher</span>
            <select
              required
              value={gatewayVoucherRef}
              onChange={(event) => setGatewayVoucherRef(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            >
              <option value="">Select a voucher</option>
              {redeemableVouchers.map((voucher) => (
                <option key={voucher.id} value={voucher.voucher_ref}>
                  {`${voucher.voucher_ref.slice(0, 8)}...${voucher.voucher_ref.slice(-4)} · Delegation #${voucher.delegation_id}`}
                </option>
              ))}
            </select>
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Enforcement point</span>
            <input
              required
              value={gatewayPoint}
              onChange={(event) => setGatewayPoint(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Windows hotspot IP</span>
            <input
              required
              value={gatewayHost}
              onChange={(event) => setGatewayHost(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>

          <label className="space-y-1 text-xs text-slate-300">
            <span>Android phone IP</span>
            <input
              required
              value={gatewayClientIp}
              onChange={(event) => setGatewayClientIp(event.target.value)}
              className="block w-full rounded-lg border border-slate-700 bg-slate-900 p-2"
            />
          </label>
        </fieldset>

        <div className="flex flex-wrap gap-2">
          <button
            type="submit"
            disabled={gatewayBusy}
            className="rounded-lg border border-brand-500/40 bg-brand-600/15 px-3 py-2 text-xs font-medium text-brand-200 disabled:opacity-50"
          >
            Start M3 Gateway
          </button>
          <button
            type="button"
            disabled={gatewayBusy}
            onClick={() => void handleM3Gateway('stop')}
            className="rounded-lg border border-slate-700 px-3 py-2 text-xs font-medium text-slate-300 disabled:opacity-50"
          >
            Stop M3 Gateway
          </button>
        </div>

        {gatewayMessage && (
          <p
            role={gatewayMessage.error ? 'alert' : 'status'}
            className={`text-xs ${gatewayMessage.error ? 'text-amber-300' : 'text-emerald-400'}`}
          >
            {gatewayMessage.text}
          </p>
        )}
      </form>

      {/* Vouchers Data Table */}
      <div className="glass-card rounded-xl p-5 border shadow-lg space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-white">Issued Entitlement Vouchers</h3>
            <p className="text-xs text-slate-400">Records from PostgreSQL <code className="text-slate-300 font-mono">vouchers</code></p>
          </div>
          <span className="text-xs font-mono text-slate-400 bg-slate-900 px-2 py-0.5 rounded border border-slate-800">
            {vouchers?.length || 0} vouchers
          </span>
        </div>

        <DataTable
          data={vouchers || []}
          columns={voucherColumns}
          keyExtractor={(v) => v.id}
          emptyMessage="No vouchers currently stored in database table vouchers"
          searchFilter={(v, q) => v.voucher_ref.toLowerCase().includes(q)}
          maxRows={50}
          paginate
        />
      </div>

      {/* REST API Status Notice */}
      <div className="p-4 bg-slate-900/60 rounded-xl border border-slate-800 text-xs text-slate-300 space-y-2">
        <div className="flex items-center gap-2 font-semibold text-purple-400">
          <AlertCircle className="w-4 h-4" />
          API Integration Status for Mechanism 3
        </div>
        <p className="text-slate-400 leading-relaxed">
          The underlying logic for issuing, redeeming, and synchronizing vouchers is implemented in <code className="text-slate-300 font-mono">backend/voucher_service.py</code> and tested via <code className="text-slate-300 font-mono">test_vouchers.py</code>. Direct REST creation and redemption endpoints have not yet been exposed in FastAPI <code className="text-slate-300 font-mono">main.py</code>. In accordance with platform research rules, issuance controls are marked <em>Unavailable in REST</em> rather than simulated.
        </p>
      </div>
    </div>
  );
};
