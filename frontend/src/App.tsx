import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiRequestError,
  chaos,
  getApiConfigError,
  getState,
  raceDemo,
  reset,
  start,
  sweep,
} from './api';
import { CorridorPanel } from './components/CorridorPanel';
import { NetworkPanel } from './components/NetworkPanel';
import { ProofFeedPanel } from './components/ProofFeedPanel';
import type { ChaosType, RaceResult, State } from './types';

const DEFAULT_HERO_UNIT = 'UNIT-PRBC-101';
const ACTIVE_POLL_MS = 2500;
const IDLE_POLL_MS = 5000;

function formatError(err: unknown): string {
  if (err instanceof ApiRequestError) {
    return err.conflict_reason
      ? `${err.message} (${err.code}: ${err.conflict_reason})`
      : `${err.message} (${err.code})`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return 'Unexpected API error.';
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

export function App(): React.JSX.Element {
  const configError = getApiConfigError();
  const [snapshot, setSnapshot] = useState<State | null>(null);
  const [selectedId, setSelectedId] = useState<string>(DEFAULT_HERO_UNIT);
  const [busy, setBusy] = useState(false);
  const [race, setRace] = useState<RaceResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isStale, setIsStale] = useState(false);

  const pollTimerRef = useRef<number | null>(null);
  const fetchAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const reqSeqRef = useRef(0);
  const busyRef = useRef(false);

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const abortInFlightRead = useCallback(() => {
    if (fetchAbortRef.current) {
      fetchAbortRef.current.abort();
      fetchAbortRef.current = null;
    }
  }, []);

  const fetchLatest = useCallback(
    async (scheduleNext: boolean, isPoll = false): Promise<State | null> => {
      if (configError || !mountedRef.current) return null;
      abortInFlightRead();
      const controller = new AbortController();
      fetchAbortRef.current = controller;
      const seq = ++reqSeqRef.current;

      let nextState: State | null = null;
      try {
        const data = await getState(controller.signal);
        if (!mountedRef.current || seq !== reqSeqRef.current) return null;
        nextState = data;
        setSnapshot(data);
        setIsStale(false);
        if (isPoll) {
          setError((prev) => (prev && prev.startsWith('Sync failed:') ? null : prev));
        }
      } catch (err) {
        if (isAbortError(err) || !mountedRef.current || seq !== reqSeqRef.current) {
          return null;
        }
        setIsStale(true);
        setError(`Sync failed: ${formatError(err)}`);
      } finally {
        if (fetchAbortRef.current === controller) {
          fetchAbortRef.current = null;
        }
        if (scheduleNext && mountedRef.current && !busyRef.current) {
          clearPollTimer();
          const hasInTransit =
            nextState?.units.some((u) => u.status === 'IN_TRANSIT') ?? false;
          const delay = hasInTransit ? ACTIVE_POLL_MS : IDLE_POLL_MS;
          pollTimerRef.current = window.setTimeout(() => {
            void fetchLatest(true, true);
          }, delay);
        }
      }
      return nextState;
    },
    [abortInFlightRead, clearPollTimer, configError]
  );

  useEffect(() => {
    mountedRef.current = true;
    if (!configError) {
      void fetchLatest(true, true);
    }
    return () => {
      mountedRef.current = false;
      clearPollTimer();
      abortInFlightRead();
    };
  }, [abortInFlightRead, clearPollTimer, configError, fetchLatest]);

  const runMutation = useCallback(
    async (fn: () => Promise<void>) => {
      if (configError || busyRef.current) return;
      busyRef.current = true;
      setBusy(true);
      setError(null);
      clearPollTimer();
      abortInFlightRead();
      try {
        await fn();
      } catch (err) {
        if (mountedRef.current) {
          setError(formatError(err));
        }
      } finally {
        busyRef.current = false;
        if (mountedRef.current) {
          setBusy(false);
          await fetchLatest(true, false);
        }
      }
    },
    [abortInFlightRead, clearPollTimer, configError, fetchLatest]
  );

  const handleSweep = useCallback(() => {
    void runMutation(async () => {
      await sweep();
    });
  }, [runMutation]);

  const handleReset = useCallback(() => {
    void runMutation(async () => {
      await reset();
      if (mountedRef.current) {
        setRace(null);
        setSelectedId(DEFAULT_HERO_UNIT);
      }
    });
  }, [runMutation]);

  const handleRace = useCallback(() => {
    void runMutation(async () => {
      const result = await raceDemo('UNIT-PRBC-102');
      if (mountedRef.current) {
        setRace(result);
      }
    });
  }, [runMutation]);

  const handleStart = useCallback(
    (unitId: string) => {
      void runMutation(async () => {
        await start(unitId);
        if (mountedRef.current) {
          setSelectedId(unitId);
        }
      });
    },
    [runMutation]
  );

  const selectedUnit = snapshot
    ? snapshot.units.find((u) => u.unit_id === selectedId) ?? snapshot.units[0] ?? null
    : null;

  const handleChaos = useCallback(
    (type: ChaosType, value?: number) => {
      const targetId = selectedUnit?.unit_id;
      if (!targetId) return;
      void runMutation(async () => {
        await chaos(targetId, type, value);
      });
    },
    [runMutation, selectedUnit?.unit_id]
  );

  const summary = snapshot?.summary;

  return (
    <div className="app-shell">
      <header className="masthead">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 32 32" fill="none">
              <path d="M16 5C13 10 7 15 7 21a9 9 0 0 0 18 0c0-6-6-11-9-16Z" fill="currentColor" />
              <path d="M16 15v10m-5-5h10" stroke="white" strokeWidth="2.2" strokeLinecap="round" />
            </svg>
          </span>
          <div>
            <h1>BloodChain</h1>
            <p>Autonomous blood clearinghouse &amp; cold-chain SLA</p>
          </div>
        </div>

        <div className="connection-status">
          <span className={snapshot ? 'connection connected' : 'connection'}>
            <span className="status-dot" aria-hidden="true" />
            {snapshot
              ? `Simulated Telemetry · Live AWS ${snapshot.aws_region}`
              : configError ? 'API Config Error' : 'Connecting to AWS API…'}
          </span>
          {snapshot && isStale && <span className="status-pill tone-warn">Stale Snapshot</span>}
        </div>

        <div className="header-actions">
          <button className="button button-secondary" type="button" onClick={handleReset}
            disabled={busy || Boolean(configError)}>
            Reset Demo
          </button>
          <button className="button button-primary" type="button" onClick={handleSweep}
            disabled={busy || Boolean(configError)}>
            {busy ? 'Working…' : 'Run Sweep Now'}
          </button>
        </div>
      </header>

      <div className="overview" aria-label="Network summary">
        <div className="overview-label">
          <span className="overview-title">Network overview</span>
          <span className="muted">{snapshot ? `${snapshot.banks.length} banks · ${snapshot.units.length} units` : 'Awaiting live state'}</span>
        </div>
        {([
          ['At Risk', summary?.at_risk_count, 'warn'],
          ['In Transit', summary?.in_transit_count, 'active'],
          ['Units Salvaged', summary?.salvaged_count, 'safe'],
          ['Backups Locked', summary?.backup_locked_requests, 'safe'],
        ] as const).map(([label, count, tone]) => (
          <div className="overview-metric" key={label}>
            <span className={`overview-value ${count ? `tone-${tone}` : ''}`}>{count ?? '—'}</span>
            <span className="overview-metric-label">{label}</span>
          </div>
        ))}
      </div>

      {configError && (
        <div role="alert" className="alert-banner">
          <div><strong>Configuration error:</strong> {configError}</div>
        </div>
      )}

      {!configError && error && (
        <div role="alert" className="alert-banner">
          <div>
            <strong>API error:</strong> {error}
            {snapshot && isStale && (
              <span className="tone-warn"> Showing last good snapshot (stale).</span>
            )}
          </div>
          <button type="button" onClick={() => setError(null)}
            aria-label="Dismiss error alert" className="button button-small button-secondary">
            Dismiss
          </button>
        </div>
      )}

      <main className="workspace">
        {!snapshot ? (
          <div className="connection-empty">
            {configError ? (
              <>
                <h2>Live API endpoint required</h2>
                <p>No mock fallback is enabled. Configure <code className="mono-num">VITE_API_URL</code> with your deployed HTTPS API Gateway URL and reload.</p>
              </>
            ) : error ? (
              <>
                <h2>Unable to reach BloodChain API</h2>
                <p>{error}</p>
                <button type="button" onClick={() => void fetchLatest(true, false)}
                  className="button button-primary">Retry Connection</button>
              </>
            ) : (
              <>
                <div className="loading-spinner" />
                <p>Loading live AWS corridor state…</p>
              </>
            )}
          </div>
        ) : (
          <div className="workspace-grid">
            <NetworkPanel
              state={snapshot}
              race={race}
              busy={busy}
              selectedId={selectedUnit?.unit_id}
              onRace={handleRace}
              onSelect={setSelectedId}
              onStart={handleStart}
            />
            <CorridorPanel
              state={snapshot}
              unit={selectedUnit}
              busy={busy}
              onChaos={handleChaos}
            />
            <ProofFeedPanel state={snapshot} />
          </div>
        )}
      </main>
    </div>
  );
}
