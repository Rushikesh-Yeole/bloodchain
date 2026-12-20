import { consoleUrl } from '../api';
import type { CustodyEvent, State } from '../types';

export interface ProofFeedPanelProps {
  state: State;
}

const SEVERITY_STYLES: Record<CustodyEvent['severity'], string> = {
  INFO: 'border-slate-700 bg-slate-800/80 text-slate-300',
  WARN: 'border-amber-500/40 bg-amber-500/15 text-amber-200',
  CRITICAL: 'border-rose-500/50 bg-rose-500/20 text-rose-200',
  SUCCESS: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200',
};

const BORDER_ACCENT: Record<CustodyEvent['severity'], string> = {
  INFO: 'border-l-slate-600',
  WARN: 'border-l-amber-400',
  CRITICAL: 'border-l-rose-500',
  SUCCESS: 'border-l-emerald-400',
};

function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso.slice(11, 19) || iso;
  return date.toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

export function ProofFeedPanel({ state }: ProofFeedPanelProps) {
  return (
    <section
      aria-label="AWS custody proof feed"
      className="flex min-h-0 flex-col rounded-lg border border-slate-800 bg-slate-900/60"
    >
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-2.5">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            AWS Proof Feed
          </h2>
          <p className="text-[11px] text-slate-400">SHA-256 hash-chained custody log</p>
        </div>
        <span className="mono-num rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-slate-300">
          {state.events.length} events
        </span>
      </div>

      <div className="panel-scroll min-h-0 flex-1 space-y-2 overflow-y-auto p-3">
        {state.events.length === 0 ? (
          <div className="rounded-md border border-dashed border-slate-800 bg-slate-950/50 p-4 text-center text-xs text-slate-500">
            No custody events recorded yet. Run <span className="text-slate-300">Reset Demo</span> or{' '}
            <span className="text-slate-300">Run Sweep Now</span>.
          </div>
        ) : (
          state.events.map((ev) => (
            <article
              key={`${ev.unit_id}:${ev.event_sk}`}
              className={`rounded-md border border-slate-800 border-l-2 bg-slate-950/75 p-2.5 text-[11px] ${BORDER_ACCENT[ev.severity]}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span
                  className={`rounded border px-1.5 py-0.5 text-[9px] font-semibold tracking-wide ${SEVERITY_STYLES[ev.severity]}`}
                >
                  {ev.action}
                </span>
                <time
                  dateTime={ev.created_at}
                  title={ev.created_at}
                  className="mono-num shrink-0 text-[10px] text-slate-500"
                >
                  {formatTime(ev.created_at)}
                </time>
              </div>

              <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-[9px] font-medium text-cyan-200">
                  {ev.aws_primitive}
                </span>
                <span className="mono-num text-[10px] text-slate-400">{ev.unit_id}</span>
              </div>

              <p className="mt-1.5 leading-snug text-slate-200">{ev.message}</p>

              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-1.5 text-[10px]">
                <span className="mono-num text-slate-500" title={`Full SHA-256: ${ev.event_hash}`}>
                  #{ev.event_hash.slice(0, 16)}
                </span>
                {ev.execution_arn && (
                  <a
                    href={consoleUrl(ev.execution_arn, state.aws_region)}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={ev.execution_arn}
                    className="mono-num text-cyan-300 underline decoration-cyan-500/40 underline-offset-2 transition hover:text-cyan-200"
                  >
                    SFN ↗
                  </a>
                )}
              </div>
            </article>
          ))
        )}
      </div>
    </section>
  );
}
