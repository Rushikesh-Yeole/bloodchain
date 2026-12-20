import { consoleUrl } from '../api';
import type { CustodyEvent, State } from '../types';

export interface ProofFeedPanelProps {
  state: State;
}

const SEVERITY_TONE: Record<CustodyEvent['severity'], string> = {
  INFO: 'active',
  WARN: 'warn',
  CRITICAL: 'danger',
  SUCCESS: 'safe',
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
    <section aria-label="AWS custody proof feed" className="proof-panel">
      <div className="section-heading">
        <h2>AWS Proof Feed</h2>
        <span className="count-label">{state.events.length} events</span>
      </div>
      <p className="proof-subtitle">SHA-256 hash-chained custody log</p>
      <div className="proof-list panel-scroll">
        {state.events.length === 0 ? (
          <div className="proof-empty">
            <span className="empty-text">No custody events recorded yet.</span>
            <p>Run Reset Demo or Run Sweep Now to begin.</p>
          </div>
        ) : (
          state.events.map((event) => (
            <article key={`${event.unit_id}:${event.event_sk}`} className="proof-event">
              <span className={`event-dot tone-${SEVERITY_TONE[event.severity]}`} aria-hidden="true" />
              <div className="event-top">
                <strong className={`event-action tone-${SEVERITY_TONE[event.severity]}`} title={event.action}>
                  {event.action.replace(/_/g, ' ')}
                </strong>
                <time dateTime={event.created_at} title={event.created_at}>{formatTime(event.created_at)}</time>
              </div>
              <span className="primitive-tag">{event.aws_primitive}</span>
              <details className="event-details">
                <summary aria-label={`Details for ${event.action} on ${event.unit_id}`}>
                  <span className="event-message">{event.message}</span>
                  <span className="event-chevron" aria-hidden="true">›</span>
                </summary>
                <div className="event-expanded">
                  <span className="muted">{event.unit_id} · {event.actor}</span>
                  <span>Previous hash</span>
                  <code>{event.prev_hash}</code>
                  <span>SHA-256</span>
                  <code>{event.event_hash}</code>
                </div>
              </details>
              <div className="event-footer">
                <span className="event-hash" title={`Full SHA-256: ${event.event_hash}`}>
                  #{event.event_hash.slice(0, 16)}
                </span>
                {event.execution_arn && (
                  <a href={consoleUrl(event.execution_arn, state.aws_region)}
                    target="_blank" rel="noopener noreferrer" title={event.execution_arn}>SFN ↗</a>
                )}
              </div>
            </article>
          ))
        )}
      </div>
    </section>
  );
}
