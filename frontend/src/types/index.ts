// Core data types for Connectivity Entitlement Research Platform

export type MechanismType = 'centralized' | 'exclusive_partition' | 'voucher';

export type DelegationStatus = 'active' | 'revocation_pending' | 'revoked' | 'expired';

export type TransactionOutcome = 'approved' | 'partially_approved' | 'rejected' | 'failed';

export interface BackendHealth {
  backend: 'online' | 'offline' | 'checking';
  database: 'connected' | 'disconnected' | 'unknown';
  gateway:
    | 'running'
    | 'starting'
    | 'stopping'
    | 'stopped'
    | 'unresponsive'
    | 'unauthorized'
    | 'status unavailable'
    | 'unreachable';
  timestamp?: string;
  version?: string;
}

export interface QuotaAccount {
  owner_id: string;
  total_quota_bytes: number;
  available_quota_bytes: number;
  expires_at?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface Delegation {
  id: number;
  delegation_ref: string;
  delegator_id: string;
  delegatee_id: string;
  allocated_quota_bytes: number;
  consumed_quota_bytes: number;
  remaining_bytes: number;
  status: DelegationStatus;
  created_at: string;
  expires_at: string;
  revoked_at?: string | null;
}

export interface ConsumptionTransaction {
  id: number;
  transaction_ref: string;
  experiment_id?: number | null;
  delegation_id?: number;
  delegation_ref?: string;
  enforcement_point: string;
  requested_bytes: number;
  authorized_bytes: number;
  measured_bytes?: number | null;
  outcome: TransactionOutcome;
  latency_ms: number;
  created_at: string;
}

export interface AuthorizationHistoryPage {
  items: ConsumptionTransaction[];
  page: number;
  page_size: 25 | 50 | 100;
  total: number;
  snapshot_id: number;
}

export interface QuotaPartition {
  id: number;
  delegation_id: number;
  delegation_ref?: string;
  enforcement_point: string;
  allocated_quota_bytes: number;
  consumed_quota_bytes: number;
  remaining_bytes: number;
  status: 'pending' | 'active' | 'failed' | 'revoked';
  created_at: string;
  updated_at: string;
}

export interface Voucher {
  id: number;
  voucher_ref: string;
  delegation_id: number;
  delegation_ref?: string;
  enforcement_point?: string;
  value_bytes: number;
  redeemed_bytes: number;
  remaining_bytes: number;
  status: 'issued' | 'partially_redeemed' | 'redeemed' | 'expired' | 'revoked';
  issued_at: string;
  expires_at: string;
}

export interface GatewaySessionEvent {
  session_id?: string;
  client_ip: string;
  client_port?: number;
  requested_host?: string;
  destination_host?: string;
  method?: string;
  protocol?: string;
  connected_at?: string;
  started_at?: string;
  closed_at?: string;
  duration_seconds: number;
  bytes_uploaded?: number;
  bytes_downloaded?: number;
  bytes_total?: number;
  upload_forwarded_bytes?: number;
  download_forwarded_bytes?: number;
  total_forwarded_bytes?: number;
  authorization_calls: number;
  authorized_bytes_total?: number;
  upload_authorized_bytes?: number;
  download_authorized_bytes?: number;
  authorization_latency_mean_ms?: number;
  termination_reason: string;
  delegation_ref: string;
  enforcement_point: string;
}

export interface GatewayNetworkInterface {
  name: string;
  ip_address: string;
}

export interface GatewayConfiguration {
  host: string;
  port: number;
  delegation_ref: string;
  enforcement_point: string;
  client_ip: string;
  mechanism: 'M1' | 'M2' | 'M3';
}

export interface GatewayLiveSession {
  session_id: string;
  client_ip: string;
  destination_host: string;
  started_at: string;
  upload_forwarded_bytes: number;
  download_forwarded_bytes: number;
  upload_authorized_bytes: number;
  download_authorized_bytes: number;
  authorization_calls: number;
  termination_reason: string;
}

export interface GatewayTrafficCounters {
  uploaded_bytes: number;
  downloaded_bytes: number;
  forwarded_bytes: number;
  authorized_bytes: number;
}

export interface GatewayAdminSession {
  authenticated: true;
  csrf_token: string;
  expires_in: number;
}

export interface ManagedGatewayStatus {
  running: boolean;
  state: 'starting' | 'running' | 'stopping' | 'stopped' | 'unresponsive';
  process_id?: number | null;
  configuration?: GatewayConfiguration;
  run_id?: string;
  started_at?: string;
  active_sessions?: GatewayLiveSession[];
  active_traffic?: GatewayTrafficCounters;
  completed_traffic?: GatewayTrafficCounters & { completed_session_count: number };
  cumulative_traffic?: GatewayTrafficCounters;
  completed_session_count?: number;
  recent_sessions?: GatewaySessionEvent[];
  recent_logs?: string[];
  last_activity?: string | null;
}

export interface SystemOverview {
  backend_status: string;
  database_status: string;
  gateway_status: string;
  gateway_port: number;
  gateway_enforcement_point: string;
  gateway_active_delegation_ref: string | null;
  active_delegations_count: number;
  total_allocated_bytes: number;
  total_consumed_bytes: number;
  total_remaining_bytes: number;
  accounts_count: number;
  recent_transactions: ConsumptionTransaction[];
  recent_gateway_sessions: GatewaySessionEvent[];
}

export interface ExperimentScenarioConfig {
  mechanism: MechanismType;
  scenario:
    | 'quota_enforcement'
    | 'quota_exhaustion'
    | 'delegation_revocation'
    | 'expiration'
    | 'concurrent_consumption'
    | 'cross_domain_coordination';
  quota_limit_gb: number;
  client_domain: string;
  duration_seconds: number;
  repetitions: number;
}

export interface MechanismComparisonMetric {
  mechanism: string;
  name: string;
  implementation_status: 'Fully Implemented' | 'Partial (Backend Service)' | 'Prototype Specification';
  quota_accuracy_pct: number | null;
  revocation_delay_ms: number | null;
  coordination_overhead_bytes: number | null;
  enforcement_failures_pct: number | null;
  throughput_req_sec: number | null;
  average_latency_ms: number | null;
  is_measured: boolean;
  notes: string;
}
