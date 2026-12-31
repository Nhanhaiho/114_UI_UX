export type SourceType = 'image' | 'video' | 'camera' | 'network';

export interface DetectionItem {
  class_id: number;
  class_name: string;
  confidence: number;
  box: [number, number, number, number]; // [x1, y1, x2, y2] trong [0, 1]
  isConfirmedFire?: boolean;
}

export interface InferenceResponse {
  session_id?: string;
  generation_id?: number;
  frame_id?: number;
  timestamp_ms?: number;
  image_width: number;
  image_height: number;
  inference_ms: number;
  mode: 'real' | 'mock';
  detections: DetectionItem[];
  flicker_gate_applied?: boolean;
  video_frame_index?: number | null;
  raw_detection_count?: number;
  inference_floor?: number | null;
  alarm?: AlarmState | null;
  policy?: AlarmPolicyInfo | null;
}

/** Rule R policy (thesis replay.py episodes) that the backend applied. */
export interface AlarmPolicyInfo {
  high: number;
  low: number;
  confirm_s: number;
  grace_s: number;
  documented: boolean;
  source: string;
  arm?: string | null;
  gate_applied: boolean;
  /** LFG-v1 on video files: the final system's two-tier alarm. */
  two_tier?: {
    suspect: { high: number; low: number; confirm: number; grace: number };
    location_ratio: number;
    screen_filter: boolean;
  };
}

export interface AlarmEpisode {
  episode_id: string;
  event_id: string;
  start_ms: number;
  end_ms: number | null;
  max_confidence: number;
  box: number[];
}

/** Backend alarm state for one session (video, webcam, network camera). */
export interface AlarmState {
  active: boolean;
  started: boolean;
  skipped_frame: boolean;
  episode_id: string | null;
  policy: AlarmPolicyInfo;
  episodes: AlarmEpisode[];
  /** Two-tier alarm only: amber tier, shown but not an alarm. */
  suspect?: { active: boolean; start_ms: number | null };
}

export interface ModelStatus {
  is_ready: boolean;
  model_name?: string | null;
  model_path: string;
  device: string;
  imgsz: number;
  supported_classes: Record<number, string>;
  error_message?: string | null;
  notes: string;
  flicker_gate?: boolean;
  flicker_video_dir?: string | null;
  alarm_high?: number;
  alarm_low?: number;
  alarm_confirm_ms?: number;
  alarm_grace_s?: number;
  alarm_policy_documented?: boolean;
  alarm_policy_source?: string | null;
  alarm_arm?: string | null;
  alarm_policy_gate_off?: AlarmPolicyInfo | null;
  alarm_policy_gate_on?: AlarmPolicyInfo | null;
  gate_scope?: string | null;
  display_note?: string | null;
}

export interface BackendHealth {
  status: string;
  model_ready: boolean;
  uptime_seconds: number;
}

export type AnalysisState = 'idle' | 'analyzing' | 'success' | 'empty' | 'error';

export interface FireEventRecord {
  id: string;
  timestamp_ms: number;
  formattedTime: string;
  count: number;
  max_confidence: number;
}

export interface FireAlertEvent {
  id: string;
  firstSeenMs: number;
  confirmedTimeMs: number;
  formattedTime: string;
  box: [number, number, number, number];
  maxConfidence: number;
  isMock: boolean;
  isActive: boolean;
  endedAtMs?: number;
  emailDispatchStatus?: 'pending' | 'sent' | 'failed';
  emailDispatchMode?: 'real' | 'mock' | 'error';
  emailDispatchError?: string | null;
}

export interface TestEmailFeedback {
  type: 'pending' | 'accepted' | 'simulated' | 'error';
  message: string;
}

export interface UserProfile {
  id: string;
  email: string;
}

export interface UserEmailPreferences {
  user_id: string;
  email: string;
  email_alerts_enabled: boolean;
  updated_at?: string;
}

export interface EmailDispatchItem {
  event_id: string;
  session_id: string;
  recipient_email: string;
  status: 'pending' | 'sent' | 'failed';
  mode?: 'real' | 'mock' | 'error';
  error_message?: string | null;
  sent_at?: string | null;
  created_at: string;
}

export interface RenderViewportRect {
  renderW: number;
  renderH: number;
  offsetX: number;
  offsetY: number;
}

