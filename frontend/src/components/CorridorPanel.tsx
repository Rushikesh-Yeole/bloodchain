import { consoleUrl } from '../api';
import type { Bank, ChaosType, Component, Route, State, Unit, UnitStatus } from '../types';

export interface CorridorPanelProps {
  state: State;
  unit: Unit | null;
  busy: boolean;
  onChaos: (type: ChaosType, value?: number) => void;
}

const BANDS: Record<Component, { min: number; max: number; label: string; spikeHint: string }> = {
  PRBC: { min: 2, max: 6, label: '2–6°C', spikeHint: '34°C cabin' },
  PLATELET: { min: 20, max: 24, label: '20–24°C', spikeHint: '−10°C cold' },
};

const ROLE_LABEL: Record<Bank['role'], string> = {
  SURPLUS_HUB: 'Surplus hub',
  DEMAND_HOSPITAL: 'Trauma hospital',
  THALASSEMIA_CLINIC: 'Thalassemia clinic',
  BACKUP_HUB: 'Salvage / backup',
};

// Presentation coordinates keep the six edges and four bank labels legible on a laptop.
const NODE_LAYOUT: Record<Bank['role'], { x: number; y: number; labelY: number }> = {
  SURPLUS_HUB: { x: 145, y: 226, labelY: 281 },
  DEMAND_HOSPITAL: { x: 805, y: 96, labelY: 31 },
  THALASSEMIA_CLINIC: { x: 805, y: 360, labelY: 411 },
  BACKUP_HUB: { x: 490, y: 226, labelY: 174 },
};

const EDGE_LABELS: Record<string, { x: number; y: number }> = {
  'BANK-A:BANK-B': { x: 426, y: 126 },
  'BANK-A:BANK-C': { x: 426, y: 326 },
  'BANK-A:BANK-D': { x: 302, y: 204 },
  'BANK-B:BANK-C': { x: 886, y: 229 },
  'BANK-B:BANK-D': { x: 667, y: 182 },
  'BANK-C:BANK-D': { x: 662, y: 277 },
};

const STATUS_TONE: Record<UnitStatus, string> = {
  AVAILABLE: 'neutral',
  AT_RISK: 'warn',
  LOCKED: 'active',
  IN_TRANSIT: 'active',
  DIVERTED: 'warn',
  DELIVERED: 'safe',
  DELIVERED_SALVAGE: 'safe',
  QUARANTINED: 'danger',
};

const ROUTE_COLORS: Record<string, string> = {
  active: '#087eaa',
  warn: '#b26b13',
  safe: '#18815f',
  danger: '#ba394c',
};

const SAFETY_BUFFER_MIN = 10;

function sameEdge(a: string, b: string, x: string, y: string) {
  return (a === x && b === y) || (a === y && b === x);
}

function edgeLabel(route: Route, a: Bank, b: Bank) {
  const key = [route.from, route.to].sort().join(':');
  return EDGE_LABELS[key] ?? { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - 15 };
}

function ThermalSparkline({ unit }: { unit: Unit }) {
  const band = BANDS[unit.component_type];
  const points = unit.temp_history;
  const width = 340;
  const height = 80;
  const left = 33;
  const right = 8;
  const top = 6;
  const bottom = 15;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const temperatures = points.map((point) => point.temp_c);
  const min = Math.min(band.min - 1.2, ...temperatures);
  const max = Math.max(band.max + 1.2, ...temperatures);
  const times = points.map((point) => point.t_min);
  const first = times.length ? Math.min(...times) : 0;
  const last = times.length ? Math.max(...times) : 0;
  const xOf = (time: number) => left + (last > first ? (time - first) / (last - first) : 0.5) * plotWidth;
  const yOf = (temp: number) => top + (max - temp) / (max - min) * plotHeight;
  const lineTone = unit.status === 'QUARANTINED' || unit.seal_status === 'BROKEN'
      || unit.box_temp_c < band.min || unit.box_temp_c > band.max ? 'danger'
    : unit.status === 'DIVERTED' || unit.holdover_remaining_min < unit.eta_remaining_min + SAFETY_BUFFER_MIN
      ? 'warn' : 'active';
  const color = ROUTE_COLORS[lineTone];

  return (
    <div className="thermal-trace">
      <div className="trace-heading"><span>Thermal trace</span><span className="muted">{points.length} samples</span></div>
      <svg viewBox={`0 0 ${width} ${height}`} role="img"
        aria-label={`Thermal history for ${unit.unit_id}, safe band ${band.label}`}>
        <rect x={left} y={yOf(band.max)} width={plotWidth} height={yOf(band.min) - yOf(band.max)}
          rx="3" fill="#e5f3ec" />
        {[band.min, band.max].map((temp) => (
          <g key={temp}>
            <line x1={left} x2={width - right} y1={yOf(temp)} y2={yOf(temp)}
              stroke="#8abda6" strokeDasharray="4 4" />
            <text x={left - 5} y={yOf(temp) + 3.5} textAnchor="end" className="trace-label">{temp}°C</text>
          </g>
        ))}
        {points.length === 0 ? (
          <text x={left + plotWidth / 2} y={top + plotHeight / 2 + 4}
            textAnchor="middle" className="trace-label">Awaiting first thermal tick</text>
        ) : (
          <>
            <polyline fill="none" stroke={color} strokeWidth="2.4" strokeLinejoin="round" strokeLinecap="round"
              points={points.map((point) => `${xOf(point.t_min)},${yOf(point.temp_c)}`).join(' ')} />
            {points.map((point, index) => (
              <circle key={`${point.t_min}-${index}`} cx={xOf(point.t_min)} cy={yOf(point.temp_c)}
                r={index === points.length - 1 ? 4 : 2.2} fill={color} />
            ))}
            <text x={left} y={height - 2} className="trace-label">t = {first}m</text>
            {last !== first && (
              <text x={width - right} y={height - 2} textAnchor="end" className="trace-label">t = {last}m</text>
            )}
          </>
        )}
      </svg>
    </div>
  );
}

function CorridorMap({ state, unit }: { state: State; unit: Unit | null }) {
  const banks = state.banks.map((bank) => ({ ...bank, ...NODE_LAYOUT[bank.role] }));
  const bankMap = new Map(banks.map((bank) => [bank.bank_id, bank]));
  const origin = unit?.origin_bank_id ? bankMap.get(unit.origin_bank_id) : undefined;
  const destination = unit?.destination_bank_id ? bankMap.get(unit.destination_bank_id) : undefined;
  const previousDestination = unit?.original_destination_bank_id
    ? bankMap.get(unit.original_destination_bank_id) : undefined;
  const plannedOrigin = unit?.bank_id ? bankMap.get(unit.bank_id) : undefined;
  const plannedDestination = unit?.locked_by_hospital_id ? bankMap.get(unit.locked_by_hospital_id) : undefined;
  const planned = !origin && unit?.status === 'LOCKED' && plannedOrigin && plannedDestination;
  const routeOrigin = origin ?? (planned ? plannedOrigin : undefined);
  const routeDestination = destination ?? (planned ? plannedDestination : undefined);
  const diverted = Boolean(previousDestination && destination && previousDestination.bank_id !== destination.bank_id);
  const routeTone = diverted ? 'warn' : unit?.status === 'QUARANTINED' ? 'danger'
    : unit?.status === 'DELIVERED' ? 'safe' : 'active';
  const routeColor = ROUTE_COLORS[routeTone];
  const progress = unit
    ? unit.status === 'DELIVERED' || unit.status === 'DELIVERED_SALVAGE' ? 1
      : unit.eta_total_min > 0 ? Math.min(1, Math.max(0, 1 - unit.eta_remaining_min / unit.eta_total_min)) : 0
    : 0;
  const markerColor = unit?.status === 'DELIVERED_SALVAGE' ? ROUTE_COLORS.safe : routeColor;

  return (
    <div className="corridor-map">
      <svg viewBox="0 0 1000 460" role="img" aria-label="Simulated city blood-bank corridor schematic">
        <defs>
          <pattern id="map-dots" width="28" height="28" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r="1.1" fill="#dce5e8" />
          </pattern>
          {Object.entries(ROUTE_COLORS).map(([tone, color]) => (
            <marker id={`corridor-arrow-${tone}`} key={tone} viewBox="0 0 10 10" refX="8" refY="5"
              markerWidth="4" markerHeight="4" orient="auto">
              <path d="M0 0L10 5L0 10Z" fill={color} />
            </marker>
          ))}
        </defs>
        <rect width="1000" height="460" rx="14" fill="url(#map-dots)" />

        {state.routes.map((route) => {
          const a = bankMap.get(route.from);
          const b = bankMap.get(route.to);
          if (!a || !b) return null;
          return <line key={`${route.from}-${route.to}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} className="map-base-edge" />;
        })}

        {diverted && origin && previousDestination && (
          <line x1={origin.x} y1={origin.y} x2={previousDestination.x} y2={previousDestination.y}
            stroke={ROUTE_COLORS.warn} strokeWidth="4" strokeDasharray="10 9" opacity="0.62" />
        )}
        {routeOrigin && routeDestination && routeOrigin.bank_id !== routeDestination.bank_id && (
          <line x1={routeOrigin.x} y1={routeOrigin.y}
            x2={routeDestination.x - (routeDestination.x - routeOrigin.x) * 29 / Math.hypot(routeDestination.x - routeOrigin.x, routeDestination.y - routeOrigin.y)}
            y2={routeDestination.y - (routeDestination.y - routeOrigin.y) * 29 / Math.hypot(routeDestination.x - routeOrigin.x, routeDestination.y - routeOrigin.y)}
            stroke={routeColor} strokeWidth={planned ? 4 : 6} strokeLinecap="round"
            strokeDasharray={planned ? '12 10' : undefined} markerEnd={`url(#corridor-arrow-${routeTone})`} />
        )}

        {state.routes.map((route) => {
          const a = bankMap.get(route.from);
          const b = bankMap.get(route.to);
          if (!a || !b) return null;
          const pos = edgeLabel(route, a, b);
          const active = routeOrigin && routeDestination
            && sameEdge(route.from, route.to, routeOrigin.bank_id, routeDestination.bank_id);
          return (
            <text key={`${route.from}-${route.to}-label`} x={pos.x} y={pos.y} textAnchor="middle"
              className="map-edge-label" style={active ? { fill: routeColor, fontWeight: 700 } : undefined}>
              {route.km} km · {route.eta_min}m
            </text>
          );
        })}

        {banks.map((bank) => {
          const endpoint = bank.bank_id === routeOrigin?.bank_id || bank.bank_id === routeDestination?.bank_id;
          const current = bank.bank_id === unit?.bank_id && !origin;
          const selected = endpoint || current;
          const color = endpoint ? routeColor : current ? ROUTE_COLORS.active : '#52636e';
          return (
            <g key={bank.bank_id}>
              <title>{bank.bank_id} · {bank.name} · {ROLE_LABEL[bank.role]}</title>
              {selected && <circle cx={bank.x} cy={bank.y} r="31" fill={color} opacity="0.11" />}
              <circle cx={bank.x} cy={bank.y} r="23" fill={selected ? color : '#fff'}
                stroke={color} strokeWidth={selected ? '2' : '2.5'} />
              <text x={bank.x} y={bank.y + 8} textAnchor="middle" fontSize="23" fontWeight="750"
                fill={selected ? '#fff' : color}>{bank.bank_id.replace('BANK-', '')}</text>
              <text x={bank.x} y={bank.labelY} textAnchor="middle" className="map-bank-name">{bank.short_name}</text>
              <text x={bank.x} y={bank.labelY + 24} textAnchor="middle" className="map-bank-role">{ROLE_LABEL[bank.role]}</text>
            </g>
          );
        })}

        {unit && origin && destination && (
          <g className="transit-marker" style={{
            transform: `translate(${origin.x + (destination.x - origin.x) * progress}px, ${origin.y + (destination.y - origin.y) * progress}px)`,
          }}>
            <circle r={progress === 0 || progress === 1 ? 29 : 20} fill="none" stroke={markerColor} strokeWidth="3" opacity="0.55" />
            {progress > 0 && progress < 1 && <circle r="10" fill={markerColor} stroke="#fff" strokeWidth="3" />}
          </g>
        )}
      </svg>
      <div className="map-footer">
        <span className="map-route-caption">
          {routeOrigin && routeDestination ? (
            <><span className={`route-line tone-${routeTone}${planned ? ' dashed' : ''}`} />
              <strong>{routeOrigin.bank_id} → {routeDestination.bank_id}</strong>
              <span className={`tone-${routeTone}`}>{diverted ? 'Salvage' : planned ? 'Planned' : unit?.status === 'QUARANTINED' ? 'Quarantine' : unit?.status === 'DELIVERED' ? 'Delivered' : 'Active route'}</span></>
          ) : <><span className="route-line tone-neutral" />{unit ? `${unit.bank_id} · Awaiting dispatch` : 'City corridor'}</>}
        </span>
        {diverted && <span className="map-prior"><span className="route-line dashed tone-warn" /> Prior route</span>}
        <span className="map-distance-note">Distance · base ETA</span>
      </div>
    </div>
  );
}

export function CorridorPanel({ state, unit, busy, onChaos }: CorridorPanelProps) {
  const band = unit ? BANDS[unit.component_type] : null;
  const hasRoute = Boolean(unit?.destination_bank_id || (unit?.status === 'LOCKED' && unit.locked_by_hospital_id));
  const plannedRoute = unit?.status === 'LOCKED' && !unit.origin_bank_id
    ? state.routes.find((route) => sameEdge(route.from, route.to, unit.bank_id, unit.locked_by_hospital_id ?? '')) : undefined;
  const eta = plannedRoute?.eta_min ?? unit?.eta_remaining_min ?? 0;
  const tempOutOfBand = Boolean(unit && band && (unit.box_temp_c < band.min || unit.box_temp_c > band.max));
  const critical = Boolean(unit && (unit.status === 'QUARANTINED' || unit.seal_status === 'BROKEN'
    || tempOutOfBand || (hasRoute && unit.holdover_remaining_min < eta)));
  const margin = unit ? unit.holdover_remaining_min - eta - SAFETY_BUFFER_MIN : 0;
  const atRisk = Boolean(unit && hasRoute && margin < 0 && !critical);
  const slaTone = critical ? 'danger' : atRisk ? 'warn' : hasRoute ? 'safe' : 'neutral';
  const chaosEnabled = unit?.status === 'IN_TRANSIT' && !busy;
  const sealTone = unit?.seal_status === 'BROKEN' ? 'danger' : unit?.seal_status === 'INTACT' ? 'safe' : 'neutral';

  return (
    <section className="corridor-panel" aria-label="Corridor map, thermal telemetry, and chaos controls">
      <div className="corridor-heading">
        <div>
          <h2>City corridor</h2>
          {unit ? (
            <p className="selected-unit"><strong>{unit.unit_id}</strong><span>{unit.blood_group} · {unit.component_type} · v{unit.version}</span></p>
          ) : <p className="muted">Select a unit from Network Inventory</p>}
        </div>
        {unit && (
          <span className={`status-pill tone-${STATUS_TONE[unit.status]}`}>
            <span className="status-dot" aria-hidden="true" />{unit.status.replace(/_/g, ' ')}
          </span>
        )}
      </div>

      <CorridorMap key={unit?.unit_id} state={state} unit={unit} />

      {unit && band && (
        <>
          <div className="sla-section" aria-label="Thermal SLA">
            <div className="sla-title">
              <h3>Thermal SLA</h3>
              <span className={`sla-state tone-${slaTone}`}>
                <span className="status-dot" aria-hidden="true" />
                {critical ? 'Breach' : atRisk ? 'Below buffer' : hasRoute ? 'Safe margin' : 'Awaiting route'}
                {hasRoute && !critical && ` · ${margin >= 0 ? '+' : ''}${margin.toFixed(1)}m`}
              </span>
            </div>
            <div className="sla-metrics">
              <div className={`sla-metric tone-${slaTone}`}>
                <span className="metric-label">Holdover Left</span>
                <strong className="metric-number">{unit.holdover_remaining_min.toFixed(1)}<small>m</small></strong>
                <span className="metric-note">Thermal window</span>
              </div>
              <div className="sla-metric">
                <span className="metric-label">{plannedRoute ? 'Planned ETA' : 'ETA Left'}</span>
                <strong className="metric-number">{hasRoute ? <>{eta.toFixed(1)}<small>m</small></> : '—'}</strong>
                <span className="metric-note">{hasRoute ? `${(eta + SAFETY_BUFFER_MIN).toFixed(1)}m incl. buffer` : 'No route assigned'}</span>
              </div>
              <div className={`sla-metric ${tempOutOfBand ? 'tone-danger' : ''}`}>
                <span className="metric-label">Box Temp</span>
                <strong className="metric-number">{unit.box_temp_c.toFixed(2)}<small>°C</small></strong>
                <span className="metric-note">Safe band {band.label}</span>
              </div>
            </div>
          </div>

          {(unit.breach_reason || unit.backup_unit_id || unit.chaos_flags.length > 0) && (
            <div className="incident-summary">
              {unit.breach_reason && <span className={unit.status === 'QUARANTINED' ? 'tone-danger' : 'tone-warn'}>{unit.breach_reason.replace(/_/g, ' ')}</span>}
              {unit.backup_unit_id && <strong className="tone-safe">Backup locked · {unit.backup_unit_id}</strong>}
              {unit.chaos_flags.length > 0 && <span className="muted">{unit.chaos_flags.map((flag) => flag.replace(/_/g, ' ')).join(' · ')}</span>}
            </div>
          )}

          <div className="telemetry-row">
            <ThermalSparkline unit={unit} />
            <div className="telemetry-details">
              <div><span className="muted">Ambient</span><strong>{unit.ambient_temp_c.toFixed(1)}°C <small>τ {unit.tau_min}m</small></strong></div>
              <div><span className="muted">Seal</span><strong className={`tone-${sealTone}`}>{unit.seal_status}{unit.seal_code && <small>{unit.seal_code}</small>}</strong></div>
            </div>
          </div>

          <div className="chaos-section">
            <div className="section-heading chaos-heading">
              <h3>Chaos Injection</h3>
              <span className="muted">{unit.status === 'IN_TRANSIT' ? 'Live Step Functions tick' : 'Enabled in transit'}</span>
            </div>
            <div className="chaos-actions">
              <button className="button chaos-button warning" type="button" disabled={!chaosEnabled}
                onClick={() => onChaos('FOG_DELAY', 75)}>+75m Fog Delay</button>
              <button className="button chaos-button warning" type="button" disabled={!chaosEnabled}
                title={`Inject ${band.spikeHint}`} onClick={() => onChaos('THERMAL_SPIKE')}>Thermal Spike</button>
              <button className="button chaos-button danger" type="button" disabled={!chaosEnabled}
                onClick={() => onChaos('BREAK_SEAL')}>Break Tamper Seal</button>
            </div>
          </div>
          <div className="execution-footer">
            <span className="execution-status"><span className={`status-dot tone-${STATUS_TONE[unit.status]}`} aria-hidden="true" />Custody: {unit.status.replace(/_/g, ' ')}</span>
            {unit.execution_arn ? (
              <a href={consoleUrl(unit.execution_arn, state.aws_region)} title={unit.execution_arn}
                target="_blank" rel="noopener noreferrer">Open AWS Step Functions Console ↗</a>
            ) : <span className="muted">No Step Functions execution yet</span>}
          </div>
        </>
      )}
    </section>
  );
}
