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

const UNIT_BADGE: Record<UnitStatus, string> = {
  AVAILABLE: 'border-slate-700 bg-slate-800/80 text-slate-300',
  AT_RISK: 'border-amber-500/40 bg-amber-500/15 text-amber-300',
  LOCKED: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300',
  IN_TRANSIT: 'border-cyan-400/50 bg-cyan-500/20 text-cyan-200',
  DIVERTED: 'border-amber-400/60 bg-amber-500/20 text-amber-200',
  DELIVERED: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
  DELIVERED_SALVAGE: 'border-emerald-400/50 bg-emerald-500/20 text-emerald-200',
  QUARANTINED: 'border-rose-500/50 bg-rose-500/20 text-rose-300',
};

const REQ_ORDER: Record<RequestRow['priority'], number> = {
  URGENT: 0,
  HIGH: 1,
  NORMAL: 2,
};

function requestBadge(status: RequestRow['status']): { label: string; cls: string } {
  switch (status) {
    case 'BACKUP_LOCKED':
      return { label: 'BACKUP LOCKED', cls: 'border-amber-400/50 bg-amber-500/20 text-amber-200' };
    case 'ESCALATED_NO_BACKUP':
      return { label: 'ESCALATED', cls: 'border-rose-500/50 bg-rose-500/20 text-rose-200' };
    case 'REASSIGNED':
      return { label: 'REASSIGNED', cls: 'border-cyan-400/40 bg-cyan-500/15 text-cyan-200' };
    case 'FULFILLED':
      return { label: 'FULFILLED', cls: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' };
    case 'IN_TRANSIT':
      return { label: 'IN TRANSIT', cls: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300' };
    case 'MATCHED':
      return { label: 'MATCHED', cls: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300' };
    default:
      return { label: 'OPEN', cls: 'border-slate-700 bg-slate-800/80 text-slate-300' };
  }
}

function formatExpiry(hours: number): string {
  if (hours <= 0) return 'EXPIRED';
  if (hours < 48) return `${hours.toFixed(1)}h`;
  return `${(hours / 24).toFixed(1)}d`;
}

function unitSort(a: Unit, b: Unit): number {
  const rankDiff = STATUS_ORDER[a.status] - STATUS_ORDER[b.status];
  return rankDiff !== 0 ? rankDiff : a.unit_id.localeCompare(b.unit_id);
}

function reqSort(a: RequestRow, b: RequestRow): number {
  const pDiff = REQ_ORDER[a.priority] - REQ_ORDER[b.priority];
  return pDiff !== 0 ? pDiff : a.request_id.localeCompare(b.request_id);
}

export function NetworkPanel({
  state,
  race,
  busy,
  selectedId,
  onRace,
  onSelect,
  onStart,
}: NetworkPanelProps) {
  const sortedUnits = [...state.units].sort(unitSort);
  const sortedRequests = [...state.requests].sort(reqSort);
  const raceTarget = state.units.find((u) => u.unit_id === 'UNIT-PRBC-102');
  const raceReady = raceTarget?.status === 'AVAILABLE';

  return (
    <section
      aria-label="Blood network inventory and requests"
      className="flex min-h-0 flex-col rounded-lg border border-slate-800 bg-slate-900/60"
    >
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-2.5">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            Network Inventory
          </h2>
          <p className="text-[11px] text-slate-400">
            {state.banks.length} banks · {state.units.length} units · Click unit to inspect
          </p>
        </div>
        <button
          type="button"
          onClick={onRace}
          disabled={busy || !raceReady}
          title={
            raceReady
              ? 'Fire two concurrent TransactWriteItems locks at UNIT-PRBC-102 (O-)'
              : 'Reset Demo to release UNIT-PRBC-102 before re-running the race'
          }
          className="shrink-0 rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1.5 text-[11px] font-semibold text-rose-200 transition hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-45"
        >
          Simulate Hospital Race (O-)
        </button>
      </div>

      <div className="panel-scroll min-h-0 flex-1 space-y-2.5 overflow-y-auto p-3">
        {race && (
          <div className="rounded-md border border-slate-700 bg-slate-950/90 p-2.5">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold text-slate-200">
                Race Result · <span className="mono-num text-cyan-300">{race.target_unit_id}</span>{' '}
                <span className="mono-num text-slate-500">v{race.target_version_before}</span>
              </span>
              <span className="mono-num text-[10px] text-slate-400">
                Winner: {race.winner_hospital}
              </span>
            </div>
            <div className="space-y-1.5">
              {race.attempts.map((attempt) =>
                attempt.outcome === 'LOCKED' ? (
                  <div
                    key={attempt.request_id}
                    className="flex items-center justify-between gap-2 rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-1.5 text-[11px]"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="font-semibold text-emerald-300">200 LOCKED</span>
                        <span className="mono-num text-slate-200">{attempt.hospital_id}</span>
                        <span className="mono-num text-slate-500">({attempt.request_id})</span>
                      </div>
                      <div className="mono-num text-[10px] text-emerald-200/80">
                        Claimed {attempt.assigned_unit_id}
                      </div>
                    </div>
                    <span className="mono-num shrink-0 text-[10px] text-emerald-300">
                      {attempt.latency_ms} ms
                    </span>
                  </div>
                ) : (
                  <div
                    key={attempt.request_id}
                    className="flex items-center justify-between gap-2 rounded border border-rose-500/35 bg-rose-500/10 px-2 py-1.5 text-[11px]"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="font-semibold text-rose-300">409 Conflict</span>
                        <span className="mono-num text-slate-200">{attempt.hospital_id}</span>
                        <span className="mono-num text-slate-500">({attempt.request_id})</span>
                      </div>
                      <div className="mono-num text-[10px] text-amber-300">
                        {attempt.conflict_reason} → fallback {attempt.fallback_unit_id}
                      </div>
                    </div>
                    <span className="mono-num shrink-0 text-[10px] text-rose-300">
                      {attempt.latency_ms} ms
                    </span>
                  </div>
                )
              )}
            </div>
          </div>
        )}

        <div className="space-y-1.5">
          {sortedUnits.map((u) => {
            const isSelected = selectedId === u.unit_id;
            const maxHours = u.component_type === 'PRBC' ? 840 : 120;
            const riskHours = u.component_type === 'PRBC' ? 36 : 12;
            const pct = Math.max(0, Math.min(100, (u.expires_in_hours / maxHours) * 100));
            const barColor =
              u.expires_in_hours <= 0 || u.status === 'QUARANTINED'
                ? 'bg-rose-500'
                : u.expires_in_hours <= riskHours
                  ? 'bg-amber-400'
                  : 'bg-emerald-400';
            const bandLabel = u.component_type === 'PRBC' ? 'PRBC 2–6°C' : 'PLT 20–24°C';
            const targetBank =
              u.destination_bank_id && u.destination_bank_id !== u.bank_id
                ? u.destination_bank_id
                : u.locked_by_hospital_id && u.locked_by_hospital_id !== u.bank_id
                  ? u.locked_by_hospital_id
                  : null;

            return (
              <div
                key={u.unit_id}
                className={`rounded-md border transition ${
                  isSelected
                    ? 'border-cyan-400/70 bg-cyan-950/25'
                    : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
                }`}
              >
                <div className="flex items-start gap-2 p-2">
                  <button
                    type="button"
                    onClick={() => onSelect(u.unit_id)}
                    aria-pressed={isSelected}
                    className="min-w-0 flex-1 text-left"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      {u.is_demo_hero && (
                        <span
                          className="h-1.5 w-1.5 rounded-full bg-cyan-400"
                          title="Hero demo unit"
                        />
                      )}
                      <span className="mono-num text-xs font-semibold text-slate-100">
                        {u.unit_id}
                      </span>
                      <span className="rounded border border-slate-700 bg-slate-800 px-1 py-0 text-[10px] font-bold text-slate-100">
                        {u.blood_group}
                      </span>
                      <span className="text-[10px] text-slate-400">{bandLabel}</span>
                    </div>

                    <div className="mt-1 flex items-center justify-between gap-2 text-[10px]">
                      <span className="mono-num text-slate-400">
                        {u.bank_id}
                        {targetBank ? ` → ${targetBank}` : ''}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide ${UNIT_BADGE[u.status]}`}
                      >
                        {u.status.replace(/_/g, ' ')}
                      </span>
                    </div>

                    <div className="mt-1.5 flex items-center gap-2">
                      <div className="h-1 flex-1 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full rounded-full ${barColor}`}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                      <span
                        className={`mono-num w-12 text-right text-[10px] ${
                          u.expires_in_hours <= riskHours ? 'text-amber-300' : 'text-slate-400'
                        }`}
                      >
                        {formatExpiry(u.expires_in_hours)}
                      </span>
                    </div>
                  </button>

                  {u.status === 'LOCKED' && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        onSelect(u.unit_id);
                        onStart(u.unit_id);
                      }}
                      className="mt-0.5 shrink-0 rounded-md border border-cyan-400/50 bg-cyan-500/20 px-2 py-1.5 text-[10px] font-semibold text-cyan-200 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      Seal &amp; Dispatch
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        <div className="border-t border-slate-800 pt-2.5">
          <div className="mb-1.5 flex items-center justify-between">
            <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-300">
              Active Requests ({sortedRequests.length})
            </h3>
            <span className="text-[10px] text-slate-500">FEFO + Backup SLA</span>
          </div>
          <div className="space-y-1.5">
            {sortedRequests.map((req) => {
              const badge = requestBadge(req.status);
              return (
                <div
                  key={req.request_id}
                  className="rounded-md border border-slate-800 bg-slate-950/60 px-2.5 py-2 text-[11px]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span className="mono-num font-semibold text-slate-200">
                        {req.request_id}
                      </span>
                      <span className="rounded border border-slate-700 bg-slate-800 px-1 text-[9px] font-bold text-slate-200">
                        {req.blood_group}
                      </span>
                      <span className="text-[10px] text-slate-400">
                        {req.component_type === 'PRBC' ? 'PRBC' : 'PLT'}
                      </span>
                    </div>
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 text-[9px] font-semibold ${badge.cls}`}
                    >
                      {badge.label}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center justify-between gap-2 text-[10px]">
                    <span className="truncate text-slate-400" title={req.patient_label}>
                      {req.hospital_id} · {req.patient_label}
                    </span>
                    <span className="mono-num shrink-0 text-slate-300">
                      {req.assigned_unit_id ? `→ ${req.assigned_unit_id}` : 'unassigned'}
                    </span>
                  </div>
                  {req.previous_unit_id && (
                    <div className="mono-num mt-0.5 text-[10px] text-amber-300/90">
                      Replaced {req.previous_unit_id}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
