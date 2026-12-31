import type { AlarmPolicyInfo, ModelStatus, SourceType } from '../types';

interface Props {
  modelStatus: ModelStatus | null;
  sourceType: SourceType;
  framePolicy: AlarmPolicyInfo | null;
  isMockMode: boolean;
}

const fmt = (p: AlarmPolicyInfo) =>
  `start ≥ ${p.high.toFixed(2)} · keep ≥ ${p.low.toFixed(2)} · confirm ${p.confirm_s.toFixed(1)} s · grace ${p.grace_s.toFixed(1)} s`;

/** Shows the alarm rule (thesis rule R, decided on the backend), its policy and whether the flicker gate is applied. */
export function AlarmPolicyBar({ modelStatus, sourceType, framePolicy, isMockMode }: Props) {
  if (!modelStatus) return null;
  const off = modelStatus.alarm_policy_gate_off ?? null;
  const on = modelStatus.alarm_policy_gate_on ?? null;
  const hasGate = !!modelStatus.flicker_gate && !!on;
  const live = sourceType === 'video' || sourceType === 'camera' || sourceType === 'network';
  const policy = framePolicy ?? (sourceType === 'video' && hasGate ? on : off);

  let gate: string;
  if (!hasGate) gate = 'Flicker gate: off (this model has no gate)';
  else if (sourceType !== 'video')
    gate = 'Flicker gate: not applied on this source (it needs every frame at the native rate; this source sends about 4 FPS)';
  else if (framePolicy) gate = framePolicy.gate_applied
    ? 'Flicker gate: on (video decoded on the server at its native frame rate)'
    : 'Flicker gate: not applied (the video is not on the server; choose the file again)';
  else gate = 'Flicker gate: on for video files, decoded on the server';

  return (
    <div
      className="alarm-policy-bar"
      style={{ fontSize: '0.78rem', lineHeight: 1.5, opacity: 0.85, marginTop: '0.5rem' }}
      aria-label="Alarm policy"
    >
      {live && policy ? (
        <div>
          {policy.two_tier ? (
            <>
              <strong>Alarm: two-tier</strong> · red {fmt(policy)} · same place within{' '}
              {Math.round(policy.two_tier.location_ratio * 100)}% (SC-35) · screen filter on · amber start ≥{' '}
              {policy.two_tier.suspect.high.toFixed(2)} for {policy.two_tier.suspect.confirm.toFixed(1)} s
            </>
          ) : (
            <>
              <strong>Alarm: thesis rule R</strong> · {fmt(policy)}
            </>
          )}
          {!policy.documented && (
            <span
              style={{ marginLeft: '0.5rem', padding: '0 0.4rem', border: '1px solid currentColor', borderRadius: 4 }}
              title={policy.source}
            >
              undocumented policy
            </span>
          )}
          {isMockMode && <span style={{ marginLeft: '0.5rem' }}>(mock mode: no e-mail)</span>}
        </div>
      ) : (
        <div>Alarm: only for video, webcam and network camera (rule R on the backend)</div>
      )}
      <div>{gate}</div>
      <div>Boxes on screen: GraceTracker at the slider value; the slider does not change the alarm.</div>
    </div>
  );
}
