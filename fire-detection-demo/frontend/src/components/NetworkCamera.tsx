import { useEffect, useRef, useState } from 'react';
import { API_BASE_URL, inferImage } from '../services/api';
import type { DetectionItem, InferenceResponse } from '../types';
import './NetworkCamera.css';

type CameraState = 'connecting' | 'live' | 'stalled' | 'reconnecting' | 'disconnected';
const labels: Record<CameraState, string> = {
  connecting: 'Đang kết nối', live: 'TRỰC TIẾP', stalled: 'Luồng video bị gián đoạn',
  reconnecting: 'Đang kết nối lại', disconnected: 'Đã ngắt kết nối',
};

interface Props {
  modelReady: boolean;
  confidence: number; // display threshold (UI slider); the backend draws boxes with it and decides the alarm itself
  sessionId?: string;
  token?: string | null;
  onResult: (result: InferenceResponse, fps: number) => void;
  onReset: () => void;
  onError: (message: string) => void;
}

export function NetworkCamera({ modelReady, confidence, sessionId, token: authToken, onResult, onReset, onError }: Props) {
  const [host, setHost] = useState('192.168.1.10');
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [channel, setChannel] = useState(2);
  const [token, setToken] = useState<string | null>(null);
  const [state, setState] = useState<CameraState>('disconnected');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [picture, setPicture] = useState<string | null>(null);
  const [size, setSize] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [boxes, setBoxes] = useState<DetectionItem[]>([]);
  const [detectorError, setDetectorError] = useState('');
  const [timing, setTiming] = useState<number | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const disconnect = async () => {
    setToken(null);
    setState('disconnected');
    setError('');
    setBoxes([]);
    onReset();
    // The effect cleanup closes the corresponding backend session.
  };

  const connect = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    setBoxes([]);
    onReset();
    setToken(null);
    setState('connecting');
    const enteredPassword = password;
    setPassword('');
    try {
      const response = await fetch(`${API_BASE_URL}/api/camera/connect`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ host, port: 554, username, password: enteredPassword, channel, stream: 0 }),
      });
      if (!response.ok) throw new Error('Không thể tạo kết nối. Kiểm tra backend và địa chỉ đầu ghi.');
      const result = await response.json();
      if (!alive.current) {
        void fetch(`${API_BASE_URL}/api/camera/disconnect`, {
          method: 'POST', headers: { 'X-Camera-Session': result.session }, keepalive: true,
        });
        return;
      }
      setToken(result.session);
    } catch (cause) {
      if (alive.current) {
        setState('disconnected');
        setError(cause instanceof Error ? cause.message : 'Không thể kết nối.');
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  };

  useEffect(() => {
    if (!token) return;
    return () => {
      void fetch(`${API_BASE_URL}/api/camera/disconnect`, {
        method: 'POST', headers: { 'X-Camera-Session': token }, keepalive: true,
      }).catch(() => {});
    };
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    let timeout: ReturnType<typeof setTimeout>;
    const image = { url: null as string | null };
    const controller = new AbortController();
    const headers = { 'X-Camera-Session': token };
    const clearPicture = () => {
      setPicture(null);
      setBoxes([]);
      setTiming(null);
      onReset();
      if (image.url) URL.revokeObjectURL(image.url);
      image.url = null;
    };
    const poll = async () => {
      const started = performance.now();
      try {
        const response = await fetch(`${API_BASE_URL}/api/camera/status`, {
          headers, signal: controller.signal, cache: 'no-store',
        });
        if (!response.ok) throw new Error('Phiên camera đã kết thúc. Hãy kết nối lại.');
        const status = await response.json();
        if (cancelled) return;
        setState(status.state);
        if (status.state === 'live') {
          const frame = await fetch(`${API_BASE_URL}/api/camera/frame`, {
            headers, signal: controller.signal, cache: 'no-store',
          });
          if (!frame.ok) throw new Error('Chưa nhận được khung hình mới.');
          const blob = await frame.blob();
          if (cancelled) return;
          let result: InferenceResponse | null = null;
          if (enabled && modelReady) {
            try {
              result = await inferImage({ file: blob, confidenceThreshold: confidence,
                frameId: Number(frame.headers.get('X-Frame-Id') ?? status.frame_id),
                // Sent as 'camera' so the backend alert tracker treats it like the webcam source.
                sessionId, sourceType: 'camera', timestampMs: performance.now(), token: authToken,
                useMock: false, signal: controller.signal });
              if (cancelled) return;
              if (result.mode !== 'real') throw new Error('Camera yêu cầu kết quả từ mô hình thật.');
              setDetectorError('');
            } catch (cause) {
              if (cancelled) return;
              result = null;
              const message = cause instanceof Error ? cause.message : 'Lỗi nhận diện';
              setDetectorError(message);
              onError(message);
            }
          }
          if (cancelled) return;
          // Do not label a very late inference result as a current live frame.
          if (performance.now() - started + (status.frame_age_seconds ?? 0) * 1000 > 3000) {
            clearPicture();
            setState('stalled');
          } else {
          const next = URL.createObjectURL(blob);
          const previous = image.url;
          image.url = next;
          setPicture(next);
          setBoxes(result?.detections ?? []);  // already the backend display tracker's output
          setTiming(result?.inference_ms ?? null);
          if (result) onResult(result, 1000 / Math.max(250, performance.now() - started));
          if (previous) URL.revokeObjectURL(previous);
          setError('');
          }
        } else {
          clearPicture();
          if (status.state === 'disconnected') {
            setError('Không nhận được video. Kiểm tra mật khẩu và kết nối; ứng dụng không tự thử lại lần đăng nhập đầu tiên.');
          }
        }
      } catch (cause) {
        if (cancelled) return;
        clearPicture();
        setState('disconnected');
        setError(cause instanceof Error ? cause.message : 'Mất kết nối backend.');
      }
      if (!cancelled) timeout = setTimeout(poll, Math.max(0, 250 - (performance.now() - started)));
    };
    void poll();
    return () => {
      cancelled = true;
      controller.abort();
      clearTimeout(timeout);
      if (image.url) URL.revokeObjectURL(image.url);
      setPicture(null);
      setBoxes([]);
      setTiming(null);
      setDetectorError('');
      onReset();
    };
  }, [token, enabled, modelReady, confidence, sessionId, authToken, onResult, onReset, onError]);

  return <section className="network-camera">
    <form className="network-camera-form" onSubmit={connect}>
      <label>IP đầu ghi<input value={host} onChange={e => setHost(e.target.value)} required disabled={busy || !!token} /></label>
      <label>Tài khoản<input value={username} onChange={e => setUsername(e.target.value)} required autoComplete="off" disabled={busy || !!token} /></label>
      <label>Mật khẩu<input type="password" value={password} onChange={e => setPassword(e.target.value)} autoComplete="off" disabled={busy || !!token} /></label>
      <label>Kênh<input type="number" min="1" max="64" value={channel} onChange={e => setChannel(Number(e.target.value))} disabled={busy || !!token} /></label>
      {!token ? <button type="submit" disabled={busy}>{busy ? 'Đang mở…' : 'Kết nối'}</button>
        : <button type="button" onClick={() => void disconnect()}>Ngắt kết nối</button>}
    </form>
    <div className={`network-camera-status ${state === 'live' ? 'is-live' : ''}`} role="status">
      {labels[state]} {state === 'live' && size ? ` · Kênh ${channel} · ${size}` : ''}
    </div>
    {error && <p className="network-camera-error" role="alert">{error}</p>}
    <label className="network-camera-detection"><input type="checkbox" checked={enabled}
      disabled={!modelReady} onChange={e => setEnabled(e.target.checked)} />
      Nhận diện lửa {modelReady ? `(ngưỡng ${confidence.toFixed(2)})` : '— đang chờ mô hình'}
      {timing !== null ? ` · Suy luận ${timing.toFixed(0)} ms` : ''}
    </label>
    {detectorError && <p className="network-camera-error" role="alert">{detectorError}</p>}
    <div className="network-camera-preview">
      {picture && state === 'live' ? <div className="network-camera-frame">
        <img src={picture} alt={`Camera trực tiếp kênh ${channel}`}
          onLoad={e => setSize(`${e.currentTarget.naturalWidth} × ${e.currentTarget.naturalHeight}`)} />
        {boxes.map((box, i) => <div key={i} className={`network-camera-box ${box.class_id === 0 ? 'is-fire' : 'is-smoke'}`}
          style={{ left: `${box.box[0] * 100}%`, top: `${box.box[1] * 100}%`,
            width: `${(box.box[2] - box.box[0]) * 100}%`, height: `${(box.box[3] - box.box[1]) * 100}%` }}>
          <span>{box.class_name} {(box.confidence * 100).toFixed(0)}%</span>
        </div>)}
      </div>
        : <p>Hình trực tiếp sẽ hiển thị khi kết nối thành công.</p>}
    </div>
    <p className="network-camera-note">{enabled && modelReady
      ? 'Nhận diện từng khung hình; cảnh báo được xác nhận theo chính sách cảnh báo của mô hình.'
      : 'Chỉ xem trực tiếp — chưa chạy nhận diện.'} Mật khẩu không được lưu; video không được ghi lại.</p>
  </section>;
}
