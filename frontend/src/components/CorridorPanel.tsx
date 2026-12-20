import { consoleUrl } from '../api';
import type { Bank, ChaosType, Component, State, Unit } from '../types';

export interface CorridorPanelProps {
  state: State;
  unit: Unit | null;
  busy: boolean;
  onChaos: (type: ChaosType, value?: number) => void;
}

const BANDS: Record<Component, { min: number; max: number; label: string; spikeHint: string }> = {
  PRBC: { min: 2, max: 6, label: '2–6°C', spikeHint: '34°C cabin' },
  PLATELET: { min: 20, max: 24, label: '20–24°C', spikeHint: '-10°C cold' },
};

const ROLE_SHORT: Record<Bank['role'], string> = {
  SURPLUS_HUB: 'SURPLUS HUB',
  DEMAND_HOSPITAL: 'TRAUMA HOSP.',
  THALASSEMIA_CLINIC: 'THAL. CLINIC',
  BACKUP_HUB: 'SALVAGE / BACKUP',
};

const SAFETY_BUFFER_MIN = 10;

function sameEdge(a: string, b: string, x: string, y: string): boolean {
  return (a === x && b === y) || (a === y && b === x);
}

function ThermalSparkline({ unit }: { unit: Unit }) {
  const band = BANDS[unit.component_type];
  const pts = unit.temp_history;
  const width = 420;
  const height = 112;
  const padL = 38;
  const padR = 14;
  const padT = 12;
  const padB = 22;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const tempValues = pts.map((p) => p.temp_c);
  const rawMin = Math.min(band.min - 1.5, ...tempValues);
  const rawMax = Math.max(band.max + 1.5, ...tempValues);
  const ySpan = Math.max(rawMax - rawMin, 1);
  const yOf = (t: number) => padT + ((rawMax - t) / ySpan) * plotH;

  const bandTop = yOf(band.max);
  const bandBottom = yOf(band.min);

  const times = pts.map((p) => p.t_min);
  const tMin = pts.length > 0 ? Math.min(...times) : 0;
  const tMax = pts.length > 0 ? Math.max(...times) : 0;
  const tSpan = tMax - tMin;
  const xOf = (t: number) => (tSpan <= 0 ? padL + plotW / 2 : padL + ((t - tMin) / tSpan) * plotW);

  const lineColor =
    unit.status === 'QUARANTINED' ||
    unit.seal_status === 'BROKEN' ||
    unit.box_temp_c < band.min ||
    unit.box_temp_c > band.max
      ? '#fb7185'
      : unit.status === 'DIVERTED' ||
          unit.holdover_remaining_min < unit.eta_remaining_min + SAFETY_BUFFER_MIN
        ? '#fbbf24'
        : '#22d3ee';

  const polyline = pts.map((p) => `${xOf(p.t_min).toFixed(1)},${yOf(p.temp_c).toFixed(1)}`).join(' ');

  return (
    <div className="rounded-md border border-slate-800 bg-slate-950/90 p-2">
      <div className="mb-1 flex items-center justify-between text-[10px]">
        <span className="font-medium text-slate-300">
          Box Thermal Trace <span className="text-slate-500">(safe {band.label})</span>
        </span>
        <span className="mono-num text-slate-500">
          {pts.length} {pts.length === 1 ? 'sample' : 'samples'}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-28 w-full"
        role="img"
        aria-label={`Thermal history for ${unit.unit_id} with safe band ${band.label}`}
      >
        <rect
          x={padL}
          y={bandTop}
          width={plotW}
          height={Math.max(1, bandBottom - bandTop)}
          fill="rgba(16, 185, 129, 0.14)"
        />
        <line
          x1={padL}
          y1={bandTop}
          x2={width - padR}
          y2={bandTop}
          stroke="#10b981"
          strokeOpacity="0.55"
          strokeDasharray="4 3"
          strokeWidth="1"
        />
        <line
          x1={padL}
          y1={bandBottom}
          x2={width - padR}
          y2={bandBottom}
          stroke="#10b981"
          strokeOpacity="0.55"
          strokeDasharray="4 3"
          strokeWidth="1"
        />
        <text x={padL - 5} y={bandTop + 3} textAnchor="end" fill="#6ee7b7" fontSize="9">
          {band.max}°C
        </text>
        <text x={padL - 5} y={bandBottom + 3} textAnchor="end" fill="#6ee7b7" fontSize="9">
          {band.min}°C
        </text>
        <line
          x1={padL}
          y1={height - padB}
          x2={width - padR}
          y2={height - padB}
          stroke="#1e293b"
          strokeWidth="1"
        />

        {pts.length === 0 ? (
          <text
            x={padL + plotW / 2}
            y={padT + plotH / 2 + 3}
            textAnchor="middle"
            fill="#64748b"
            fontSize="10"
          >
            No transit thermal points yet
          </text>
        ) : (
          <>
            {pts.length > 1 && (
              <polyline
                fill="none"
                stroke={lineColor}
                strokeWidth="2"
                strokeLinejoin="round"
                strokeLinecap="round"
                points={polyline}
              />
            )}
            {pts.map((p, idx) => (
              <circle
                key={`${p.t_min}-${idx}`}
                cx={xOf(p.t_min)}
                cy={yOf(p.temp_c)}
                r={idx === pts.length - 1 ? 3.5 : 2.2}
                fill={idx === pts.length - 1 ? lineColor : '#0f172a'}
                stroke={lineColor}
                strokeWidth="1.5"
              />
            ))}
            <text x={padL} y={height - 7} fill="#64748b" fontSize="9">
              t={tMin}m
            </text>
            <text x={width - padR} y={height - 7} textAnchor="end" fill="#64748b" fontSize="9">
              t={tMax}m
            </text>
          </>
        )}
      </svg>
    </div>
  );
}

export function CorridorPanel({ state, unit, busy, onChaos }: CorridorPanelProps) {
  const bankMap = new Map<string, Bank>(state.banks.map((b) => [b.bank_id, b]));
  const originBank = unit?.origin_bank_id ? bankMap.get(unit.origin_bank_id) : undefined;
  const destBank = unit?.destination_bank_id ? bankMap.get(unit.destination_bank_id) : undefined;
  const priorDestBank = unit?.original_destination_bank_id
    ? bankMap.get(unit.original_destination_bank_id)
    : undefined;
  const plannedOrigin = unit?.bank_id ? bankMap.get(unit.bank_id) : undefined;
  const plannedDest = unit?.locked_by_hospital_id ? bankMap.get(unit.locked_by_hospital_id) : undefined;

  const isDivertedLeg =
    Boolean(unit) &&
    (unit?.status === 'DIVERTED' || unit?.status === 'DELIVERED_SALVAGE') &&
    Boolean(priorDestBank && destBank && priorDestBank.bank_id !== destBank.bank_id);

  const showTransitDot =
    Boolean(unit && originBank && destBank) &&
    (unit?.status === 'IN_TRANSIT' ||
      unit?.status === 'DIVERTED' ||
      unit?.status === 'QUARANTINED' ||
      unit?.status === 'DELIVERED' ||
      unit?.status === 'DELIVERED_SALVAGE');

  const progress = unit
    ? unit.status === 'DELIVERED' || unit.status === 'DELIVERED_SALVAGE'
      ? 1
      : unit.eta_total_min > 0
        ? Math.min(1, Math.max(0, 1 - unit.eta_remaining_min / unit.eta_total_min))
        : unit.eta_remaining_min <= 0
          ? 1
          : 0
    : 0;

  const dotX = originBank && destBank ? originBank.x + (destBank.x - originBank.x) * progress : 0;
  const dotY = originBank && destBank ? originBank.y + (destBank.y - originBank.y) * progress : 0;
  const dotColor =
    unit?.status === 'QUARANTINED'
      ? '#fb7185'
      : unit?.status === 'DIVERTED'
        ? '#fbbf24'
        : unit?.status === 'DELIVERED' || unit?.status === 'DELIVERED_SALVAGE'
          ? '#34d399'
          : '#22d3ee';

  const band = unit ? BANDS[unit.component_type] : null;
  const tempOutOfBand = unit && band ? unit.box_temp_c < band.min || unit.box_temp_c > band.max : false;
  const holdoverCritical = unit
    ? unit.seal_status === 'BROKEN' || tempOutOfBand || unit.holdover_remaining_min < unit.eta_remaining_min
    : false;
  const holdoverRisk = unit
    ? !holdoverCritical && unit.holdover_remaining_min < unit.eta_remaining_min + SAFETY_BUFFER_MIN
    : false;
  const holdoverTone = holdoverCritical
    ? 'text-rose-300 border-rose-500/40 bg-rose-500/10'
    : holdoverRisk
      ? 'text-amber-300 border-amber-500/40 bg-amber-500/10'
      : 'text-emerald-300 border-emerald-500/30 bg-emerald-500/10';

  const chaosEnabled = unit !== null && unit.status === 'IN_TRANSIT' && !busy;

  return (
    <section
      aria-label="Corridor map, thermal telemetry, and chaos controls"
      className="flex min-h-0 flex-col rounded-lg border border-slate-800 bg-slate-900/60"
    >
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-2.5">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            Corridor &amp; Thermal SLA
          </h2>
          <p className="text-[11px] text-slate-400">
            {unit
              ? `${unit.unit_id} · ${unit.blood_group} ${unit.component_type} · v${unit.version}`
              : 'Select a unit from Network Inventory'}
          </p>
        </div>
        {unit && (
          <span
            className={`rounded border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
              unit.seal_status === 'BROKEN'
                ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
                : unit.seal_status === 'INTACT'
                  ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                  : 'border-slate-700 bg-slate-800 text-slate-400'
            }`}
          >
            Seal: {unit.seal_status}
            {unit.seal_code ? ` (${unit.seal_code})` : ''}
          </span>
        )}
      </div>

      <div className="panel-scroll min-h-0 flex-1 space-y-2.5 overflow-y-auto p-3">
        <div className="overflow-hidden rounded-md border border-slate-800 bg-slate-950">
          <svg
            viewBox="0 0 1000 460"
            className="block h-auto w-full"
            role="img"
            aria-label="Simulated city blood-bank corridor schematic"
          >
            <defs>
              <pattern id="corridor-grid" width="40" height="40" patternUnits="userSpaceOnUse">
                <path
                  d="M 40 0 L 0 0 0 40"
                  fill="none"
                  stroke="#0f172a"
                  strokeWidth="1"
                />
              </pattern>
              <marker
                id="active-arrow"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#22d3ee" />
              </marker>
              <marker
                id="salvage-arrow"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="7"
                markerHeight="7"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
              </marker>
              <marker
                id="delivered-arrow"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#34d399" />
              </marker>
              <marker
                id="quarantine-arrow"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#fb7185" />
              </marker>
            </defs>

            <rect width="1000" height="460" fill="url(#corridor-grid)" />

            {/* Base edges */}
            {state.routes.map((route) => {
              const a = bankMap.get(route.from);
              const b = bankMap.get(route.to);
              if (!a || !b) return null;
              const mx = (a.x + b.x) / 2;
              const my = (a.y + b.y) / 2;
              const isPrior =
                isDivertedLeg &&
                originBank &&
                priorDestBank &&
                sameEdge(route.from, route.to, originBank.bank_id, priorDestBank.bank_id);
              const isActive =
                originBank &&
                destBank &&
                sameEdge(route.from, route.to, originBank.bank_id, destBank.bank_id);

              if (isPrior || isActive) return null;

              return (
                <g key={`${route.from}-${route.to}`}>
                  <line
                    x1={a.x}
                    y1={a.y}
                    x2={b.x}
                    y2={b.y}
                    stroke="#334155"
                    strokeWidth="2"
                  />
                  <rect
                    x={mx - 34}
                    y={my - 10}
                    width="68"
                    height="20"
                    rx="4"
                    fill="#020617"
                    stroke="#1e293b"
                    strokeWidth="1"
                  />
                  <text
                    x={mx}
                    y={my + 3.5}
                    textAnchor="middle"
                    fill="#94a3b8"
                    fontSize="10"
                    fontFamily="ui-monospace, monospace"
                  >
                    {route.km}km·{route.eta_min}m
                  </text>
                </g>
              );
            })}

            {/* Planned preview when LOCKED */}
            {!originBank &&
              unit?.status === 'LOCKED' &&
              plannedOrigin &&
              plannedDest &&
              plannedOrigin.bank_id !== plannedDest.bank_id && (
                <line
                  x1={plannedOrigin.x}
                  y1={plannedOrigin.y}
                  x2={plannedDest.x}
                  y2={plannedDest.y}
                  stroke="#38bdf8"
                  strokeOpacity="0.6"
                  strokeWidth="2.5"
                  strokeDasharray="8 6"
                />
              )}

            {/* Dashed prior route when diverted */}
            {isDivertedLeg && originBank && priorDestBank && (
              <g>
                <line
                  x1={originBank.x}
                  y1={originBank.y}
                  x2={priorDestBank.x}
                  y2={priorDestBank.y}
                  stroke="#d97706"
                  strokeOpacity="0.55"
                  strokeWidth="2.5"
                  strokeDasharray="9 7"
                />
                <rect
                  x={(originBank.x + priorDestBank.x) / 2 - 42}
                  y={(originBank.y + priorDestBank.y) / 2 - 11}
                  width="84"
                  height="22"
                  rx="4"
                  fill="#020617"
                  stroke="#92400e"
                  strokeWidth="1"
                />
                <text
                  x={(originBank.x + priorDestBank.x) / 2}
                  y={(originBank.y + priorDestBank.y) / 2 + 3.5}
                  textAnchor="middle"
                  fill="#f59e0b"
                  fontSize="9.5"
                  fontWeight="700"
                >
                  PRIOR ROUTE
                </text>
              </g>
            )}

            {/* Active / salvage / terminal route */}
            {originBank && destBank && (
              <g>
                <line
                  x1={originBank.x}
                  y1={originBank.y}
                  x2={destBank.x}
                  y2={destBank.y}
                  stroke={
                    isDivertedLeg
                      ? '#fbbf24'
                      : unit?.status === 'QUARANTINED'
                        ? '#fb7185'
                        : unit?.status === 'DELIVERED'
                          ? '#34d399'
                          : '#22d3ee'
                  }
                  strokeWidth={isDivertedLeg ? '4' : '3.5'}
                  markerEnd={
                    isDivertedLeg
                      ? 'url(#salvage-arrow)'
                      : unit?.status === 'QUARANTINED'
                        ? 'url(#quarantine-arrow)'
                        : unit?.status === 'DELIVERED'
                          ? 'url(#delivered-arrow)'
                          : 'url(#active-arrow)'
                  }
                />
                <rect
                  x={(originBank.x + destBank.x) / 2 - 48}
                  y={(originBank.y + destBank.y) / 2 - 12}
                  width="96"
                  height="24"
                  rx="4"
                  fill="#020617"
                  stroke={isDivertedLeg ? '#f59e0b' : unit?.status === 'QUARANTINED' ? '#fb7185' : '#0891b2'}
                  strokeWidth="1.2"
                />
                <text
                  x={(originBank.x + destBank.x) / 2}
                  y={(originBank.y + destBank.y) / 2 + 3.5}
                  textAnchor="middle"
                  fill={isDivertedLeg ? '#fde68a' : unit?.status === 'QUARANTINED' ? '#fda4af' : '#67e8f9'}
                  fontSize="10"
                  fontWeight="700"
                  fontFamily="ui-monospace, monospace"
                >
                  {isDivertedLeg
                    ? `SALVAGE ${unit?.eta_remaining_min.toFixed(0)}m`
                    : `${unit?.status === 'DELIVERED' ? 'ARRIVED' : `ETA ${unit?.eta_remaining_min.toFixed(0)}m`}`}
                </text>
              </g>
            )}

            {/* Bank nodes */}
            {state.banks.map((bank) => {
              const isOrigin = unit?.origin_bank_id === bank.bank_id;
              const isDest = unit?.destination_bank_id === bank.bank_id;
              const isCurrent = !unit?.origin_bank_id && unit?.bank_id === bank.bank_id;
              const isBackup = bank.role === 'BACKUP_HUB';
              const stroke = isDest && isDivertedLeg
                ? '#fbbf24'
                : isDest || isOrigin
                  ? '#22d3ee'
                  : isCurrent
                    ? '#38bdf8'
                    : isBackup
                      ? '#475569'
                      : '#334155';

              return (
                <g key={bank.bank_id} transform={`translate(${bank.x}, ${bank.y})`}>
                  <rect
                    x="-76"
                    y="-32"
                    width="152"
                    height="64"
                    rx="10"
                    fill="#0f172a"
                    stroke={stroke}
                    strokeWidth={isDest || isOrigin || isCurrent ? '2.5' : '1.5'}
                  />
                  <text
                    x="0"
                    y="-10"
                    textAnchor="middle"
                    fill="#e2e8f0"
                    fontSize="13"
                    fontWeight="700"
                    fontFamily="ui-monospace, monospace"
                  >
                    {bank.bank_id}
                  </text>
                  <text
                    x="0"
                    y="8"
                    textAnchor="middle"
                    fill="#cbd5e1"
                    fontSize="12"
                    fontWeight="600"
                  >
                    {bank.short_name}
                  </text>
                  <text
                    x="0"
                    y="23"
                    textAnchor="middle"
                    fill={isBackup ? '#fbbf24' : '#64748b'}
                    fontSize="9.5"
                    fontWeight="600"
                  >
                    {ROLE_SHORT[bank.role]}
                  </text>
                </g>
              );
            })}

            {/* Moving unit marker */}
            {showTransitDot && unit && (
              <g transform={`translate(${dotX}, ${dotY})`}>
                <circle r="16" fill={dotColor} fillOpacity="0.18" />
                <circle r="8" fill={dotColor} stroke="#020617" strokeWidth="2.5" />
                <rect
                  x="-54"
                  y="-38"
                  width="108"
                  height="21"
                  rx="4"
                  fill="#020617"
                  stroke={dotColor}
                  strokeWidth="1.2"
                />
                <text
                  x="0"
                  y="-24"
                  textAnchor="middle"
                  fill="#f8fafc"
                  fontSize="10"
                  fontWeight="700"
                  fontFamily="ui-monospace, monospace"
                >
                  {unit.unit_id.replace('UNIT-', '')} · {unit.box_temp_c.toFixed(1)}°C
                </text>
              </g>
            )}
          </svg>
          <div className="flex flex-wrap items-center gap-3 border-t border-slate-800 px-3 py-1.5 text-[10px] text-slate-400">
            <span className="flex items-center gap-1.5">
              <span className="h-0.5 w-3.5 bg-cyan-400" /> Active route
            </span>
            <span className="flex items-center gap-1.5">
              <span className="h-0.5 w-3.5 bg-amber-400" /> Salvage divert
            </span>
            <span className="flex items-center gap-1.5">
              <span className="h-0.5 w-3.5 border-t border-dashed border-amber-500" /> Prior route
            </span>
            <span className="flex items-center gap-1.5">
              <span className="h-0.5 w-3.5 bg-rose-400" /> Quarantine
            </span>
          </div>
        </div>

        {unit && band && (
          <>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div
                className={`rounded-md border px-2.5 py-2 ${
                  tempOutOfBand
                    ? 'border-rose-500/50 bg-rose-500/15'
                    : 'border-slate-800 bg-slate-950/70'
                }`}
              >
                <div className="text-[10px] uppercase tracking-wider text-slate-400">Box Temp</div>
                <div
                  className={`mono-num mt-0.5 text-sm font-bold ${
                    tempOutOfBand ? 'text-rose-300' : 'text-slate-100'
                  }`}
                >
                  {unit.box_temp_c.toFixed(2)}°C
                </div>
                <div className="text-[10px] text-slate-500">Band {band.label}</div>
              </div>

              <div className="rounded-md border border-slate-800 bg-slate-950/70 px-2.5 py-2">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">Ambient</div>
                <div className="mono-num mt-0.5 text-sm font-bold text-slate-100">
                  {unit.ambient_temp_c.toFixed(1)}°C
                </div>
                <div className="mono-num text-[10px] text-slate-500">τ = {unit.tau_min}m</div>
              </div>

              <div className={`rounded-md border px-2.5 py-2 ${holdoverTone}`}>
                <div className="text-[10px] uppercase tracking-wider opacity-80">Holdover Left</div>
                <div className="mono-num mt-0.5 text-sm font-bold">
                  {unit.holdover_remaining_min.toFixed(1)}m
                </div>
                <div className="text-[10px] opacity-80">
                  {holdoverCritical ? 'BREACH' : holdoverRisk ? 'BELOW BUFFER' : 'SAFE MARGIN'}
                </div>
              </div>

              <div className="rounded-md border border-slate-800 bg-slate-950/70 px-2.5 py-2">
                <div className="text-[10px] uppercase tracking-wider text-slate-400">ETA Left</div>
                <div className="mono-num mt-0.5 text-sm font-bold text-slate-100">
                  {unit.eta_remaining_min.toFixed(1)}m
                </div>
                <div className="mono-num text-[10px] text-slate-500">
                  Needs {(unit.eta_remaining_min + SAFETY_BUFFER_MIN).toFixed(1)}m w/ buf
                </div>
              </div>
            </div>

            {(unit.breach_reason || unit.backup_unit_id || unit.chaos_flags.length > 0) && (
              <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[11px]">
                {unit.breach_reason && (
                  <span className="font-semibold text-rose-200">
                    Breach: <span className="mono-num">{unit.breach_reason}</span>
                  </span>
                )}
                {unit.backup_unit_id && (
                  <span className="font-semibold text-amber-200">
                    Backup locked: <span className="mono-num">{unit.backup_unit_id}</span>
                  </span>
                )}
                {unit.chaos_flags.map((flag) => (
                  <span
                    key={flag}
                    className="mono-num rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300"
                  >
                    {flag}
                  </span>
                ))}
              </div>
            )}

            <ThermalSparkline unit={unit} />

            <div className="rounded-md border border-slate-800 bg-slate-950/70 p-2.5">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-300">
                  Chaos Injection
                </span>
                <span className="text-[10px] text-slate-500">
                  {unit.status === 'IN_TRANSIT'
                    ? 'Active on live Step Functions tick'
                    : 'Available while unit is IN_TRANSIT'}
                </span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                <button
                  type="button"
                  disabled={!chaosEnabled}
                  onClick={() => onChaos('FOG_DELAY', 75)}
                  className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-2 text-xs font-semibold text-amber-200 transition hover:bg-amber-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  +75m Fog Delay
                </button>
                <button
                  type="button"
                  disabled={!chaosEnabled}
                  onClick={() => onChaos('THERMAL_SPIKE')}
                  title={`Inject ${band.spikeHint}`}
                  className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-2 text-xs font-semibold text-amber-200 transition hover:bg-amber-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Thermal Spike
                  <span className="block text-[9px] font-normal text-amber-300/80">
                    {band.spikeHint}
                  </span>
                </button>
                <button
                  type="button"
                  disabled={!chaosEnabled}
                  onClick={() => onChaos('BREAK_SEAL')}
                  className="rounded-md border border-rose-500/50 bg-rose-500/15 px-2.5 py-2 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Break Tamper Seal
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-950/90 px-3 py-2 text-[11px]">
              <div className="min-w-0">
                <span className="text-slate-400">Custody status: </span>
                <span className="mono-num font-semibold text-slate-100">{unit.status}</span>
                {unit.execution_arn && (
                  <span className="mono-num ml-2 hidden text-[10px] text-slate-500 sm:inline">
                    {unit.execution_arn.split(':').pop()}
                  </span>
                )}
              </div>
              {unit.execution_arn ? (
                <a
                  href={consoleUrl(unit.execution_arn, state.aws_region)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="shrink-0 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 transition hover:bg-cyan-500/25"
                >
                  Open AWS Step Functions Console ↗
                </a>
              ) : (
                <span className="text-[10px] text-slate-500">
                  No Step Functions execution started yet
                </span>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
