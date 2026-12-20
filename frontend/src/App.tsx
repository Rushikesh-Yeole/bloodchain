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
    <div className="flex min-h-dvh flex-col bg-slate-950 text-slate-100 xl:h-dvh xl:overflow-hidden">
      <header className="shrink-0 border-b border-slate-800 bg-slate-950/95 px-3 py-2.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-2">
              <span
                className="flex h-7 w-7 items-center justify-center rounded-md border border-cyan-500/40 bg-cyan-500/15 text-xs font-black text-cyan-300"
                aria-hidden="true"
              >
                BC
              </span>
              <div>
                <h1 className="text-sm font-bold leading-tight tracking-tight text-slate-100">
                  BloodChain
                </h1>
                <p className="text-[11px] leading-tight text-slate-400">
                  Autonomous Blood Clearinghouse &amp; Cold-Chain SLA
                </p>
              </div>
            </div>

            {snapshot ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-0.5 text-[10px] font-medium text-emerald-200">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                Simulated Telemetry · Live AWS {snapshot.aws_region}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[10px] font-medium text-slate-400">
                <span className="h-1.5 w-1.5 rounded-full bg-slate-500" />
                {configError ? 'API Config Error' : 'Connecting to AWS API…'}
              </span>
            )}

            {snapshot && isStale && (
              <span className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-200">
                Stale Snapshot
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5">
              <div className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-[10px]">
                <span className="text-slate-400">At Risk </span>
                <span className="mono-num font-bold text-amber-300">
                  {summary ? summary.at_risk_count : '—'}
                </span>
              </div>
              <div className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-[10px]">
                <span className="text-slate-400">In Transit </span>
                <span className="mono-num font-bold text-cyan-300">
                  {summary ? summary.in_transit_count : '—'}
                </span>
              </div>
              <div className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-[10px]">
                <span className="text-slate-400">Units Salvaged </span>
                <span className="mono-num font-bold text-emerald-300">
                  {summary ? summary.salvaged_count : '—'}
                </span>
              </div>
              <div className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-[10px]">
                <span className="text-slate-400">Backups Locked </span>
                <span className="mono-num font-bold text-amber-200">
                  {summary ? summary.backup_locked_requests : '—'}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={handleSweep}
                disabled={busy || Boolean(configError)}
                className="rounded-md border border-cyan-400/50 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-45"
              >
                {busy ? 'Working…' : 'Run Sweep Now'}
              </button>
              <button
                type="button"
                onClick={handleReset}
                disabled={busy || Boolean(configError)}
                className="rounded-md border border-slate-700 bg-transparent px-3 py-1.5 text-xs font-medium text-slate-300 transition hover:border-slate-500 hover:bg-slate-900 disabled:cursor-not-allowed disabled:opacity-45"
              >
                Reset Demo
              </button>
            </div>
          </div>
        </div>
      </header>

      {configError && (
        <div
          role="alert"
          className="mx-3 mt-3 rounded-md border border-rose-500/50 bg-rose-950/60 px-3 py-2 text-xs text-rose-200"
        >
          <span className="font-semibold text-rose-100">Configuration error: </span>
          {configError}
        </div>
      )}

      {!configError && error && (
        <div
          role="alert"
          className="mx-3 mt-3 flex items-start justify-between gap-3 rounded-md border border-rose-500/50 bg-rose-950/60 px-3 py-2 text-xs text-rose-200"
        >
          <div>
            <span className="font-semibold text-rose-100">API error: </span>
            {error}
            {snapshot && isStale && (
              <span className="ml-2 text-amber-200">
                Showing last good snapshot (stale).
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={() => setError(null)}
            aria-label="Dismiss error alert"
            className="shrink-0 rounded border border-rose-500/40 px-1.5 py-0.5 text-[10px] font-semibold text-rose-100 hover:bg-rose-500/20"
          >
            Dismiss
          </button>
        </div>
      )}

      <main className="min-h-0 flex-1 p-3">
        {!snapshot ? (
          <div className="flex h-full min-h-[280px] items-center justify-center rounded-lg border border-dashed border-slate-800 bg-slate-900/40 p-6 text-center">
            {configError ? (
              <div className="max-w-md space-y-1.5">
                <p className="text-sm font-semibold text-rose-200">
                  Live API endpoint required
                </p>
                <p className="text-xs text-slate-400">
                  No mock fallback is enabled. Configure <code className="mono-num text-slate-200">VITE_API_URL</code> with your deployed HTTPS API Gateway URL and reload.
                </p>
              </div>
            ) : error ? (
              <div className="max-w-md space-y-2">
                <p className="text-sm font-semibold text-rose-200">
                  Unable to reach BloodChain API
                </p>
                <p className="text-xs text-slate-400">{error}</p>
                <button
                  type="button"
                  onClick={() => void fetchLatest(true, false)}
                  className="rounded-md border border-cyan-400/50 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30"
                >
                  Retry Connection
                </button>
              </div>
            ) : (
              <div className="space-y-1.5">
                <div className="mx-auto h-5 w-5 animate-spin rounded-full border-2 border-slate-700 border-t-cyan-400" />
                <p className="text-xs text-slate-400">Loading live AWS corridor state…</p>
              </div>
            )}
          </div>
        ) : (
          <div className="grid h-full min-h-0 grid-cols-1 gap-3 xl:grid-cols-12">
            <div className="flex min-h-0 flex-col xl:col-span-4">
              <NetworkPanel
                state={snapshot}
                race={race}
                busy={busy}
                selectedId={selectedUnit?.unit_id}
                onRace={handleRace}
                onSelect={setSelectedId}
                onStart={handleStart}
              />
            </div>
            <div className="flex min-h-0 flex-col xl:col-span-5">
              <CorridorPanel
                state={snapshot}
                unit={selectedUnit}
                busy={busy}
                onChaos={handleChaos}
              />
            </div>
            <div className="flex min-h-0 flex-col xl:col-span-3">
              <ProofFeedPanel state={snapshot} />
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
