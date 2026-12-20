export type Component = 'PRBC' | 'PLATELET';

export type BloodGroup = 'O-' | 'O+' | 'A-' | 'A+' | 'B-' | 'B+' | 'AB-' | 'AB+';

export type UnitStatus =
  | 'AVAILABLE'
  | 'AT_RISK'
  | 'LOCKED'
  | 'IN_TRANSIT'
  | 'DIVERTED'
  | 'DELIVERED'
  | 'DELIVERED_SALVAGE'
  | 'QUARANTINED';

export type RequestStatus =
  | 'OPEN'
  | 'MATCHED'
  | 'IN_TRANSIT'
  | 'BACKUP_LOCKED'
  | 'FULFILLED'
  | 'ESCALATED_NO_BACKUP'
  | 'REASSIGNED';

export type EventAction =
  | 'SYSTEM_SEEDED'
  | 'UNIT_FLAGGED_AT_RISK'
  | 'SWEEP_COMPLETED'
  | 'UNIT_LOCKED'
  | 'LOCK_CONFLICT'
  | 'LOCK_CONFLICT_REASSIGNED'
  | 'LOCK_EXPIRED_RELEASED'
  | 'PICKUP_SEALED'
  | 'THERMAL_TICK'
  | 'CHAOS_INJECTED'
  | 'SALVAGE_DIVERTED'
  | 'BACKUP_LOCKED'
  | 'NO_BACKUP_AVAILABLE'
  | 'UNIT_QUARANTINED'
  | 'CUSTODY_DELIVERED'
  | 'CUSTODY_DELIVERED_SALVAGE';

export type ChaosType =
  | 'FOG_DELAY'
  | 'THERMAL_SPIKE'
  | 'TEMP_SPIKE'
  | 'COLD_SNAP'
  | 'BREAK_SEAL';

export type Bank = {
  bank_id: string;
  name: string;
  short_name: string;
  role: 'SURPLUS_HUB' | 'DEMAND_HOSPITAL' | 'THALASSEMIA_CLINIC' | 'BACKUP_HUB';
  x: number;
  y: number;
};

export type Route = {
  from: string;
  to: string;
  km: number;
  eta_min: number;
};

export type Point = {
  t_min: number;
  temp_c: number;
  ambient_c: number;
  holdover_min: number;
};

export type Unit = {
  unit_id: string;
  bank_id: string;
  last_event_hash: string;
  updated_at: string;
  component_type: Component;
  blood_group: BloodGroup;
  volume_ml: number;
  expires_at_epoch: number;
  expires_in_hours: number;
  version: number;
  box_temp_c: number;
  ambient_temp_c: number;
  tau_min: number;
  holdover_remaining_min: number;
  eta_total_min: number;
  eta_remaining_min: number;
  elapsed_min: number;
  tick_count: number;
  status: UnitStatus;
  lock_expires_at_epoch: number | null;
  locked_by_request_id: string | null;
  locked_by_hospital_id: string | null;
  origin_bank_id: string | null;
  destination_bank_id: string | null;
  original_destination_bank_id: string | null;
  seal_code: string | null;
  execution_arn: string | null;
  breach_reason: string | null;
  backup_unit_id: string | null;
  seal_status: 'NONE' | 'INTACT' | 'BROKEN';
  temp_history: Point[];
  chaos_flags: string[];
  is_demo_hero: boolean;
};

export type RequestRow = {
  request_id: string;
  hospital_id: string;
  patient_label: string;
  created_at: string;
  updated_at: string;
  component_type: Component;
  blood_group: BloodGroup;
  priority: 'URGENT' | 'HIGH' | 'NORMAL';
  status: RequestStatus;
  assigned_unit_id: string | null;
  previous_unit_id: string | null;
  attempt_count: number;
};

export type CustodyEvent = {
  unit_id: string;
  event_sk: string;
  event_id: string;
  aws_primitive: string;
  actor: string;
  message: string;
  prev_hash: string;
  event_hash: string;
  created_at: string;
  feed_pk: 'GLOBAL';
  action: EventAction;
  severity: 'INFO' | 'WARN' | 'CRITICAL' | 'SUCCESS';
  execution_arn: string | null;
  details: Record<string, unknown>;
};

export type Summary = {
  total_units: number;
  at_risk_count: number;
  locked_count: number;
  in_transit_count: number;
  salvaged_count: number;
  quarantined_count: number;
  delivered_count: number;
  units_saved_total: number;
  open_requests: number;
  backup_locked_requests: number;
};

export type State = {
  server_time: string;
  aws_region: string;
  state_machine_arn: string;
  banks: Bank[];
  routes: Route[];
  units: Unit[];
  requests: RequestRow[];
  events: CustodyEvent[];
  summary: Summary;
};

export type SweepAutoLocked = {
  request_id: string;
  unit_id: string;
  blood_group: BloodGroup;
  component_type: Component;
};

export type SweepResult = {
  triggered_by: 'api' | 'eventbridge';
  expired_locks_released: number;
  flagged_at_risk: number;
  auto_locked: SweepAutoLocked[];
  skipped_requests: string[];
};

export type RaceAttemptLocked = {
  request_id: string;
  hospital_id: string;
  outcome: 'LOCKED';
  http_status: 200;
  latency_ms: number;
  assigned_unit_id: string;
};

export type RaceAttemptConflict = {
  request_id: string;
  hospital_id: string;
  outcome: 'CONFLICT_409';
  http_status: 409;
  latency_ms: number;
  conflict_reason: string;
  fallback_unit_id: string;
};

export type RaceAttempt = RaceAttemptLocked | RaceAttemptConflict;

export type RaceResult = {
  target_unit_id: string;
  target_version_before: number;
  attempts: RaceAttempt[];
  winner_hospital: string;
  loser_hospital: string;
  fallback_unit_id: string;
};

export type LockResult = {
  unit_id: string;
  request_id: string;
  status: 'LOCKED';
};

export type StartResult = {
  unit_id: string;
  execution_arn: string;
  execution_console_url: string;
  status: 'IN_TRANSIT';
};

export type ChaosResult = {
  unit_id: string;
  type: ChaosType;
  status: 'IN_TRANSIT';
};

export type ResetResult = {
  status: 'RESET_COMPLETE';
  units_seeded: number;
  requests_seeded: number;
};

export type ApiError = {
  error: string;
  code: string;
  conflict_reason?: string;
};
