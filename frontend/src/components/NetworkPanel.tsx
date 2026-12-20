import type { RaceResult, RequestRow, State, Unit, UnitStatus } from '../types';

export interface NetworkPanelProps {
  state: State;
  race: RaceResult | null;
  busy: boolean;
  selectedId?: string;
  onRace: () => void;
  onSelect: (id: string) => void;
  onStart: (id: string) => void;
}

const STATUS_ORDER: Record<UnitStatus, number> = {
  IN_TRANSIT: 0,
  DIVERTED: 1,
  LOCKED: 2,
  AT_RISK: 3,
  AVAILABLE: 4,
  DELIVERED: 5,
  DELIVERED_SALVAGE: 6,
  QUARANTINED: 7,
};

const UNIT_TONE: Record<UnitStatus, string> = {
  AVAILABLE: 'neutral',
  AT_RISK: 'warn',
  LOCKED: 'active',
  IN_TRANSIT: 'active',
  DIVERTED: 'warn',
  DELIVERED: 'safe',
  DELIVERED_SALVAGE: 'safe',
  QUARANTINED: 'danger',
};

const REQUEST_LABEL: Record<RequestRow['status'], { label: string; tone: string }> = {
  OPEN: { label: 'Open', tone: 'neutral' },
  MATCHED: { label: 'Matched', tone: 'safe' },
  IN_TRANSIT: { label: 'In transit', tone: 'active' },
  BACKUP_LOCKED: { label: 'Backup locked', tone: 'safe' },
  FULFILLED: { label: 'Fulfilled', tone: 'safe' },
  ESCALATED_NO_BACKUP: { label: 'Escalated', tone: 'danger' },
  REASSIGNED: { label: 'Reassigned', tone: 'active' },
};

const REQ_ORDER: Record<RequestRow['priority'], number> = {
  URGENT: 0,
  HIGH: 1,
  NORMAL: 2,
};

function formatExpiry(hours: number): string {
  if (hours <= 0) return 'Expired';
  if (hours < 48) return `${hours.toFixed(1)}h`;
  return `${(hours / 24).toFixed(1)}d`;
}

function unitSort(a: Unit, b: Unit): number {
  const rankDiff = STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
  return rankDiff || a.unit_id.localeCompare(b.unit_id);
}

function reqSort(a: RequestRow, b: RequestRow): number {
  return REQ_ORDER[a.priority] - REQ_ORDER[b.priority] || a.request_id.localeCompare(b.request_id);
}

function RequestLine({ request }: { request: RequestRow }) {
  const status = REQUEST_LABEL[request.status];
  return (
    <div className="request-row" title={`${request.patient_label} · ${request.priority} · ${request.hospital_id}`}>
      <div className="request-top">
        <span className="request-id">{request.request_id}</span>
        <span className={`request-status tone-${status.tone}`}>
          <span className="status-dot" aria-hidden="true" />{status.label}
        </span>
      </div>
      <div className="request-bottom">
        <span className="muted">{request.blood_group} · {request.component_type === 'PRBC' ? 'PRBC' : 'PLT'}</span>
        <span className={request.assigned_unit_id ? 'request-assignment' : 'muted'}
          title={request.previous_unit_id ? `Replaced ${request.previous_unit_id}` : undefined}>
          {request.assigned_unit_id ? `→ ${request.assigned_unit_id}` : 'Unassigned'}
        </span>
      </div>
    </div>
  );
}

function RaceSummary({ race }: { race: RaceResult }) {
  return (
    <div className="race-result" aria-label="Hospital race result">
      <div className="race-result-heading">
        <strong>Race result</strong>
        <span className="muted">{race.target_unit_id} · v{race.target_version_before}</span>
      </div>
      {race.attempts.map((attempt) => (
        <div className="race-attempt" key={attempt.request_id}>
          <div className="race-attempt-top">
            <span className={attempt.outcome === 'LOCKED' ? 'tone-safe' : 'tone-danger'}>
              {attempt.outcome === 'LOCKED' ? '200 LOCKED' : '409 Conflict'}
            </span>
            <span>{attempt.hospital_id}</span>
            <span className="muted race-latency">{attempt.latency_ms} ms</span>
          </div>
          {attempt.outcome === 'LOCKED' ? (
            <span className="race-target muted">Claimed {attempt.assigned_unit_id}</span>
          ) : (
            <span className="race-target tone-warn">
              {attempt.conflict_reason} → Fallback {attempt.fallback_unit_id}
            </span>
          )}
        </div>
      ))}
    </div>
  );
}

function UnitRow({ unit, selected, busy, onSelect, onStart }: {
  unit: Unit;
  selected: boolean;
  busy: boolean;
  onSelect: (id: string) => void;
  onStart: (id: string) => void;
}) {
  const riskHours = unit.component_type === 'PRBC' ? 36 : 12;
  const expiryTone = unit.expires_in_hours <= 0 ? 'danger' : unit.expires_in_hours <= riskHours ? 'warn' : 'neutral';
  const destination = unit.destination_bank_id || unit.locked_by_hospital_id;
  const route = destination && destination !== unit.bank_id
    ? `${unit.bank_id} → ${destination}`
    : unit.bank_id;

  return (
    <div className={`unit-row${selected ? ' is-selected' : ''}`}>
      <button type="button" className="unit-select" aria-pressed={selected}
        onClick={() => onSelect(unit.unit_id)}
        title={`${unit.unit_id} · ${unit.blood_group} · ${unit.component_type} · ${route} · ${unit.status.replace(/_/g, ' ')}`}>
        <span className="unit-name">
          <span className="unit-id">{unit.unit_id}</span>
          <span className="blood-group">{unit.blood_group}</span>
          {unit.status !== 'LOCKED' && <span className={`unit-expiry tone-${expiryTone}`}>{formatExpiry(unit.expires_in_hours)}</span>}
        </span>
        <span className="unit-meta">
          <span className={`unit-status tone-${UNIT_TONE[unit.status]}`}>{unit.status.replace(/_/g, ' ')}</span>
          <span className="unit-bank" title={route}>{unit.bank_id}{destination && destination !== unit.bank_id ? `→${destination.replace('BANK-', '')}` : ''}</span>
          {unit.status === 'LOCKED' && <span className={`tone-${expiryTone}`}>{formatExpiry(unit.expires_in_hours)}</span>}
        </span>
      </button>
      {unit.status === 'LOCKED' && (
        <button type="button" disabled={busy} className="button dispatch-button"
          onClick={() => { onSelect(unit.unit_id); onStart(unit.unit_id); }}>
          Seal &amp; Dispatch
        </button>
      )}
    </div>
  );
}

export function NetworkPanel({ state, race, busy, selectedId, onRace, onSelect, onStart }: NetworkPanelProps) {
  const units = [...state.units].sort(unitSort);
  const requests = [...state.requests].sort(reqSort);
  const patientRequests = requests.filter((request) => !request.request_id.startsWith('REQ-RACE-'));
  const raceRequests = requests.filter((request) => request.request_id.startsWith('REQ-RACE-'));
  const heroUnits = units.filter((unit) => unit.is_demo_hero);
  const reserveUnits = units.filter((unit) => !unit.is_demo_hero);
  const raceReady = state.units.find((unit) => unit.unit_id === 'UNIT-PRBC-102')?.status === 'AVAILABLE';

  const renderUnit = (unit: Unit) => (
    <UnitRow key={unit.unit_id} unit={unit} selected={selectedId === unit.unit_id}
      busy={busy} onSelect={onSelect} onStart={onStart} />
  );

  return (
    <section aria-label="Blood network inventory and requests" className="network-panel">
      <div className="requests-section">
        <div className="section-heading">
          <h2>Active Requests</h2>
          <span className="count-label">{requests.length}</span>
        </div>
        <div className="request-list">
          {patientRequests.length ? patientRequests.map((request) => (
            <RequestLine key={request.request_id} request={request} />
          )) : <p className="empty-text">No patient requests yet.</p>}
        </div>
        {raceRequests.length > 0 && (
          <details className="race-requests">
            <summary>{raceRequests.length} hospital race requests</summary>
            {raceRequests.map((request) => <RequestLine key={request.request_id} request={request} />)}
          </details>
        )}
      </div>

      <div className="inventory-section">
        <div className="section-heading">
          <h2>Network inventory</h2>
          <span className="count-label">{units.length} units</span>
        </div>
        <button type="button" onClick={onRace} disabled={busy || !raceReady}
          title={raceReady
            ? 'Fire two concurrent TransactWriteItems locks at UNIT-PRBC-102 (O-)'
            : 'Reset Demo to release UNIT-PRBC-102 before re-running the race'}
          className="button race-button">
          Simulate Hospital Race (O-) <span aria-hidden="true">↗</span>
        </button>
        {race && <RaceSummary race={race} />}
        <div className="inventory-list panel-scroll" aria-label="Select a blood unit">
          {heroUnits.map(renderUnit)}
          {reserveUnits.length > 0 && heroUnits.length > 0 && <div className="reserve-label">Other inventory</div>}
          {reserveUnits.map(renderUnit)}
          {units.length === 0 && <p className="empty-text">No units yet. Run Reset Demo.</p>}
        </div>
      </div>
    </section>
  );
}
