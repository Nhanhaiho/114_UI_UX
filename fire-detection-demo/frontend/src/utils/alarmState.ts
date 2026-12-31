import type { AlarmState, FireAlertEvent } from '../types';
import { formatAlertTime } from './fireAlertTracker';

/**
 * The alarm is decided on the backend (thesis rule R, backend/app/alarm_rule.py). This only turns the backend's
 * episode list for the session into the alert cards, keeping cards from before a seek or reset and their
 * e-mail status. The newest card comes first.
 */
export function mergeAlarmEpisodes(
  prev: FireAlertEvent[],
  alarm: AlarmState,
  meta: { isVideo: boolean; isMock: boolean; markEmailPending: boolean }
): FireAlertEvent[] {
  const byId = new Map(prev.map((a) => [a.id, a]));
  const added: FireAlertEvent[] = [];
  for (const ep of alarm.episodes) {
    const old = byId.get(ep.episode_id);
    const box = [ep.box[0], ep.box[1], ep.box[2], ep.box[3]] as [number, number, number, number];
    const isActive = ep.end_ms === null;
    if (old) {
      byId.set(ep.episode_id, {
        ...old,
        box,
        maxConfidence: ep.max_confidence,
        isActive,
        endedAtMs: ep.end_ms ?? undefined,
      });
    } else {
      added.push({
        id: ep.episode_id,
        firstSeenMs: ep.start_ms,
        confirmedTimeMs: ep.start_ms,
        formattedTime: formatAlertTime(ep.start_ms, meta.isVideo),
        box,
        maxConfidence: ep.max_confidence,
        isMock: meta.isMock,
        isActive,
        endedAtMs: ep.end_ms ?? undefined,
        emailDispatchStatus: meta.markEmailPending ? 'pending' : undefined,
      });
    }
  }
  const kept = prev.map((a) => byId.get(a.id) as FireAlertEvent);
  return [...added.reverse(), ...kept];
}

/** Mark every card as ended (session reset: seek, source change, model switch). */
export function endAllAlerts(prev: FireAlertEvent[]): FireAlertEvent[] {
  return prev.some((a) => a.isActive) ? prev.map((a) => (a.isActive ? { ...a, isActive: false } : a)) : prev;
}
