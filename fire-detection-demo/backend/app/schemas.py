from typing import Any, List, Optional, Dict
from pydantic import BaseModel, Field

class DetectionItem(BaseModel):
    class_id: int = Field(..., description="ID của lớp (ví dụ: 0 là lửa)")
    class_name: str = Field(..., description="Tên lớp (ví dụ: fire)")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Điểm tin cậy [0, 1]")
    box: List[float] = Field(..., description="Bounding box chuẩn hóa [x1, y1, x2, y2] trong khoảng [0, 1]")

class InferenceResponse(BaseModel):
    session_id: Optional[str] = Field(None, description="Mã phiên làm việc")
    generation_id: Optional[int] = Field(None, description="Số thế hệ để hủy bỏ phản hồi cũ")
    frame_id: Optional[int] = Field(None, description="Thứ tự frame")
    timestamp_ms: Optional[float] = Field(None, description="Thời điểm của media tính bằng ms")
    image_width: int = Field(..., description="Chiều rộng ảnh gốc gửi lên")
    image_height: int = Field(..., description="Chiều cao ảnh gốc gửi lên")
    inference_ms: float = Field(..., description="Thời gian mô hình tính toán (ms)")
    mode: str = Field(..., description="Chế độ suy luận: 'real' hoặc 'mock'")
    detections: List[DetectionItem] = Field(default_factory=list, description="Danh sách box phát hiện")
    flicker_gate_applied: bool = Field(False, description="Frame was run through the flicker gate on a server-decoded frame")
    video_frame_index: Optional[int] = Field(None, description="Server-decoded frame index used (flicker gate only)")
    raw_detection_count: int = Field(0, description="Boxes the model returned at the inference floor (what rule R saw)")
    inference_floor: Optional[float] = Field(None, description="Confidence floor the model ran at")
    alarm: Optional[Dict[str, Any]] = Field(None, description="Rule R state for this session (video, webcam, network only)")
    policy: Optional[Dict[str, Any]] = Field(None, description="Alarm policy that applied to this frame")

class ModelStatusResponse(BaseModel):
    is_ready: bool = Field(..., description="Mô hình thật đã sẵn sàng suy luận chưa")
    model_name: Optional[str] = Field(None, description="Tên hoặc kiến trúc mô hình")
    model_path: str = Field(..., description="Đường dẫn file trọng số đã cấu hình")
    device: str = Field(..., description="Thiết bị tính toán thực tế (cpu, cuda:0,...)")
    imgsz: int = Field(..., description="Kích thước đầu vào chuẩn của mô hình")
    supported_classes: Dict[int, str] = Field(default_factory=dict, description="Danh sách lớp hỗ trợ từ checkpoint")
    error_message: Optional[str] = Field(None, description="Mô tả lỗi nếu chưa nạp được mô hình")
    notes: str = Field(..., description="Ghi chú trạng thái hoặc hướng dẫn tích hợp")
    flicker_gate: bool = Field(False, description="Flicker gate is on for video files found in FLICKER_VIDEO_DIR")
    flicker_video_dir: Optional[str] = Field(None, description="Folder the gate reads video files from")
    alarm_high: float = Field(0.30, description="Rule R start confidence (gate-on policy for gate models)")
    alarm_low: float = Field(0.20, description="Rule R keep confidence")
    alarm_confirm_ms: int = Field(500, description="Rule R confirm window (ms)")
    alarm_grace_s: float = Field(1.5, description="Rule R grace (s)")
    alarm_policy_documented: bool = Field(False, description="False: fallback 0.30 / 0.20 / 0.5 s, no thesis policy for this model")
    alarm_policy_source: Optional[str] = Field(None, description="Thesis file the policy was copied from")
    alarm_arm: Optional[str] = Field(None, description="Arm name in alarm_policies.json")
    alarm_policy_gate_off: Optional[Dict[str, Any]] = Field(None, description="Policy without the gate (webcam, network, images)")
    alarm_policy_gate_on: Optional[Dict[str, Any]] = Field(None, description="Policy with the gate (server-decoded video files)")
    gate_scope: Optional[str] = Field(None, description="Where the flicker gate runs")
    display_note: Optional[str] = Field(None, description="How on-screen boxes are made")

class HealthResponse(BaseModel):
    status: str = Field(..., description="Trạng thái dịch vụ")
    model_ready: bool = Field(..., description="Trạng thái sẵn sàng của mô hình")
    uptime_seconds: float = Field(..., description="Thời gian backend đã hoạt động (giây)")

class ErrorResponse(BaseModel):
    error: str = Field(..., description="Mã lỗi")
    message: str = Field(..., description="Thông báo lỗi chi tiết dễ hiểu")

class UserPreferencesResponse(BaseModel):
    user_id: str
    email: str
    email_alerts_enabled: bool
    updated_at: Optional[str] = None

class UpdatePreferencesRequest(BaseModel):
    email_alerts_enabled: bool

class TestEmailResponse(BaseModel):
    success: bool
    mode: str = Field("real", description="'real' hoặc 'mock'")
    status: str = Field("accepted", description="'accepted' (SMTP xác nhận) hoặc 'simulated' (SMTP Mock)")
    message: str
    recipient: str
    cooldown_seconds: int = 0

class ResetSessionRequest(BaseModel):
    session_id: str

class EmailDispatchItem(BaseModel):
    event_id: str
    session_id: str
    recipient_email: str
    status: str  # 'pending', 'sent', 'failed'
    mode: str = "real"  # 'real' | 'mock' | 'error'
    error_message: Optional[str] = None
    sent_at: Optional[str] = None
    created_at: str

class SessionDispatchesResponse(BaseModel):
    session_id: str
    dispatches: List[EmailDispatchItem] = Field(default_factory=list)
