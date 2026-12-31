import io
import time
import asyncio
import logging
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Optional
from pydantic import BaseModel

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, status, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError

from app.config import settings, ENV_FILE_PATH
from app.schemas import (
    HealthResponse,
    ModelStatusResponse,
    InferenceResponse,
    ErrorResponse,
    UserPreferencesResponse,
    UpdatePreferencesRequest,
    TestEmailResponse,
    ResetSessionRequest,
    SessionDispatchesResponse,
    EmailDispatchItem,
)
from app.detector import YoloSRCDetector, MockDetector, update_env_model_path
from app.schemas import DetectionItem
from app.auth import get_current_user, get_optional_user, AuthenticatedUser
from app.database import (
    get_user_preferences,
    set_user_preferences,
    can_send_test_email,
    record_test_email_sent,
    get_user_session_dispatches,
)
from app.smtp_service import send_test_email
from app.fire_tracker import backend_fire_tracker, format_time_str
from app.alarm_rule import AlarmManager, Policy, resolve_policy, arm_for_catalog_key, arm_for_checkpoint_sha
from app.display_tracker import DisplayManager
from app.live_pipeline import LivePipeline, inference_floor
from app.camera import router as camera_router, shutdown as shutdown_camera
from app.two_tier import TwoTierManager, danger_policy
from app.video_upload import router as video_router, clear as clear_uploads

# Cấu hình logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("fire_studio_api")

# Biến toàn cục detector và thời gian khởi động
start_time = time.time()
real_detector: Optional[YoloSRCDetector] = None
mock_detector: Optional[MockDetector] = None
active_cat = None  # app.flicker_gate.CatalogDetector for the selected catalog model; None = legacy weights/ model
cat_epoch = 0
cat_sha: Optional[str] = None  # SHA-256 of the selected catalog checkpoint
_legacy_sha: dict = {}  # (path, mtime, size) -> SHA-256 of the legacy weights/ checkpoint

GATE_SCOPE = ("Flicker gates run only on video files decoded on the server at their native frame rate (uploaded by the "
              "browser, or in FLICKER_VIDEO_DIR). Webcam, network camera, images and other videos run without the gate.")
DISPLAY_NOTE = ("Boxes on screen: GraceTracker (start = slider, keep = slider x 0.53, hold 1.5 s). "
                "The slider changes only what is drawn; the alarm is rule R on the raw detections.")


def _sha256(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _active_arm():
    """(arm name in alarm_policies.json or None, checkpoint SHA-256 or None, model can run the gate)."""
    if active_cat is not None:
        return arm_for_catalog_key(active_cat.entry["key"]), cat_sha, bool(active_cat.gate)
    p = real_detector._model_path if real_detector else None
    if p is None or not Path(p).is_file():
        return None, None, False
    st = Path(p).stat()
    k = (str(p), st.st_mtime, st.st_size)
    if k not in _legacy_sha:
        _legacy_sha.clear()
        _legacy_sha[k] = _sha256(p)
    return arm_for_checkpoint_sha(_legacy_sha[k]), _legacy_sha[k], False


def _policies():
    """(gate-off policy, gate-on policy or None) of the active model."""
    arm, sha, gate = _active_arm()
    if active_cat is not None and active_cat.screens is not None:  # LFG-v1; without the gate it is the baseline
        key = active_cat.entry["key"]
        return resolve_policy(arm_for_catalog_key(f"plain_s{active_cat.entry['seed']}"), False, sha), danger_policy(key)
    return resolve_policy(arm, False, sha), (resolve_policy(arm, True, sha) if gate else None)


def _on_episode_start(session_id: str, ep, info: dict) -> None:
    """R episode start: e-mail through the friend's dispatch (preferences, Supabase idempotency, SMTP)."""
    if info.get("is_mock") or not (info.get("user_id") and info.get("user_email")):
        return
    is_video = info.get("source_type") == "video"
    t_ms = ep.start_s * 1000.0
    event_info = {
        "event_id": ep.event_id,
        "session_id": session_id,
        "cand_id": ep.episode_id,
        "source_type": info.get("source_type"),
        "model_name": info.get("model_name"),
        "confirmed_time_ms": t_ms,
        "confirmed_time_str": format_time_str(t_ms, is_video=is_video),
        "playback_time_str": format_time_str(t_ms, is_video=True) if is_video else None,
        "max_confidence": ep.max_confidence,
        "box": ep.box,
    }
    asyncio.create_task(backend_fire_tracker._handle_email_dispatch(
        user_id=info["user_id"], user_email=info["user_email"], event_info=event_info,
        user_email_confirmed=info.get("user_email_confirmed", False), user_is_mock=info.get("user_is_mock", False),
    ))


pipeline = LivePipeline(AlarmManager(on_start=_on_episode_start), DisplayManager(), TwoTierManager(on_start=_on_episode_start))


def _alarm_fields(st: ModelStatusResponse) -> ModelStatusResponse:
    off, on = _policies()
    main = on or off
    st.alarm_high, st.alarm_low, st.alarm_confirm_ms = main.high, main.low, int(round(main.confirm * 1000))
    st.alarm_grace_s = main.grace
    st.alarm_policy_documented = main.documented
    st.alarm_policy_source = main.source
    st.alarm_arm = main.arm
    st.alarm_policy_gate_off = off.as_dict()
    st.alarm_policy_gate_on = on.as_dict() if on else None
    st.gate_scope = GATE_SCOPE
    st.display_note = DISPLAY_NOTE
    return st


def _status() -> ModelStatusResponse:
    if active_cat is not None:
        e = active_cat.entry
        st = ModelStatusResponse(
            is_ready=True, model_name=e["label"], model_path=e["key"], device=str(active_cat.device), imgsz=640,
            supported_classes=active_cat.names, error_message=None,
            notes=(f"{e['label']} ({e['path']}). "
                   + ("Learned flicker gate, two-tier alarm, screen filter and SC-35 on video files; other inputs run the "
                      "baseline detector and its alarm." if e["lfg"] else
                      f"Flicker gate (a=1, T={settings.FLICKER_T:.2f}) on video files; other inputs run without the gate."
                      if e["gate"] else "No flicker gate.")),
            flicker_gate=bool(e["gate"]), flicker_video_dir=settings.FLICKER_VIDEO_DIR or None,
        )
        return _alarm_fields(st)
    return _alarm_fields(real_detector.get_status())


def _model_epoch() -> int:
    return cat_epoch + (real_detector.model_epoch if real_detector else 0)


async def _select_catalog(key: str):
    global active_cat, cat_epoch, cat_sha
    from app.flicker_gate import CatalogDetector
    from app.model_catalog import BY_KEY

    def build():
        with real_detector._lock:  # no weights/ model inference while a CUDA graph may be captured
            return CatalogDetector(BY_KEY[key], settings.FLICKER_VIDEO_DIR, real_detector._device, settings.FLICKER_T)

    det = await asyncio.to_thread(build)
    sha = await asyncio.to_thread(_sha256, BY_KEY[key]["path"])
    old, active_cat, cat_sha = active_cat, det, sha
    if old is not None:
        await asyncio.to_thread(old.close_streams)
    cat_epoch += 1
    pipeline.reset_all()
    logger.info("Catalog model selected: %s (gate=%s)", key, det.gate)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global real_detector, mock_detector
    logger.info(
        "Cấu hình khởi động: env_file=%s (tồn tại=%s) | SMTP_MOCK=%s | SMTP_ENABLED=%s | SupabaseAuth=%s | SupabaseDB=%s",
        ENV_FILE_PATH,
        ENV_FILE_PATH.exists(),
        settings.SMTP_MOCK,
        settings.SMTP_ENABLED,
        settings.is_supabase_auth_configured,
        settings.is_supabase_db_configured,
    )
    logger.info("Khởi động FastAPI server, đang chuẩn bị detector...")
    # Nạp YoloSRCDetector một lần duy nhất khi khởi động
    real_detector = YoloSRCDetector()
    if real_detector.is_ready():
        # Keep one-time GPU setup out of the first live frame.
        real_detector.infer(Image.new("RGB", (640, 640)), settings.DEFAULT_CONF_THRESHOLD)
    mock_detector = MockDetector()
    clear_uploads()  # left over if the last run was killed
    if settings.DEMO_MODEL_KEY:
        await _select_catalog(settings.DEMO_MODEL_KEY)
    logger.info(f"Detector khởi tạo xong. Trạng thái mô hình thật: {'SẴN SÀNG' if real_detector.is_ready() else 'CHƯA NẠP'}")

    # Background task tự động theo dõi file .env mỗi 1.5 giây
    stop_event = asyncio.Event()

    async def env_watcher():
        while not stop_event.is_set():
            try:
                if real_detector and real_detector.check_env_update():
                    backend_fire_tracker.reset_all_sessions()
                    pipeline.reset_all()
            except Exception as e:
                logger.debug(f"Lỗi env_watcher: {e}")
            await asyncio.sleep(1.5)

    watcher_task = asyncio.create_task(env_watcher())
    yield
    stop_event.set()
    watcher_task.cancel()
    shutdown_camera()
    if active_cat is not None:
        active_cat.close_streams()
    clear_uploads()
    logger.info("Đang tắt FastAPI server...")


app = FastAPI(
    title="Fire Detection Studio Backend",
    description="API phát hiện lửa sử dụng YOLO26n-P2 và Spatial Relations Co-Attention (SRC)",
    version="1.0.0",
    lifespan=lifespan,
)
app.include_router(camera_router)
app.include_router(video_router)

# Cấu hình CORS cho phép frontend truy cập
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Frame-Id"],
)


@app.get("/api/health", response_model=HealthResponse)
async def health_check():
    """Kiểm tra sức khỏe dịch vụ và trạng thái nạp mô hình"""
    uptime = time.time() - start_time
    is_ready = active_cat is not None or (real_detector.is_ready() if real_detector else False)
    return HealthResponse(
        status="ok",
        model_ready=is_ready,
        uptime_seconds=round(uptime, 2),
    )


@app.get("/api/model/status", response_model=ModelStatusResponse)
async def get_model_status():
    """Lấy chi tiết trạng thái mô hình thật, thiết bị, kích thước ảnh và các lớp hỗ trợ"""
    if not real_detector:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Detector chưa được khởi tạo.",
        )
    return _status()


class SwitchModelRequest(BaseModel):
    model_path: str


@app.get("/api/model/list")
async def list_available_models():
    """Liệt kê danh sách các file checkpoint .pt có sẵn trong thư mục weights/"""
    weights_dir = Path("weights")
    models = []
    if weights_dir.exists():
        for p in sorted(weights_dir.glob("*.pt")):
            models.append({
                "filename": p.name,
                "path": f"weights/{p.name}",
                "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
            })
    from app.model_catalog import available
    cat = [{"filename": e["label"], "path": e["key"], "size_mb": round(Path(e["path"]).stat().st_size / (1024 * 1024), 2),
            "group": e["group"], "gate": e["gate"], "design": e["design"], "seed": e["seed"], "note": e["note"]} for e in available()]
    models = cat + models
    if active_cat is not None:
        current_name = active_cat.entry["label"]
    else:
        current_name = real_detector._model_path.name if (real_detector and real_detector._model_path) else ""
    return {
        "current_model": current_name,
        "models": models,
    }


@app.post("/api/model/switch", response_model=ModelStatusResponse)
async def switch_model_endpoint(req: SwitchModelRequest):
    """Đổi model đang chạy ngay lập tức và đồng bộ vào file .env"""
    if not real_detector:
        raise HTTPException(status_code=503, detail="Detector chưa khởi tạo")
    from app.model_catalog import BY_KEY
    if req.model_path in BY_KEY:
        try:
            await _select_catalog(req.model_path)
            backend_fire_tracker.reset_all_sessions()
            pipeline.reset_all()
            return _status()
        except Exception as e:
            logger.error(f"Catalog model load failed: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"Could not load {req.model_path}: {e}")

    target_path = Path(req.model_path)
    if not target_path.exists():
        target_path = Path("weights") / req.model_path
        if not target_path.exists():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy file checkpoint: {req.model_path}")

    try:
        normalized_path = str(target_path).replace("\\", "/")
        await asyncio.to_thread(real_detector.switch_model, normalized_path)
        global active_cat
        active_cat = None
        update_env_model_path(normalized_path)
        backend_fire_tracker.reset_all_sessions()
        pipeline.reset_all()
        return _status()
    except Exception as e:
        logger.error(f"Lỗi khi chuyển đổi model: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Lỗi khi chuyển đổi model: {str(e)}")


# =============================================================================
# ENDPOINTS QUẢN LÝ TÙY CHỌN EMAIL & XÁC NHẬN CẢNH BÁO
# =============================================================================

@app.get("/api/user/preferences", response_model=UserPreferencesResponse)
async def get_preferences_endpoint(user: AuthenticatedUser = Depends(get_current_user)):
    """Lấy tùy chọn nhận cảnh báo qua email của người dùng đã xác thực"""
    prefs = await get_user_preferences(user.id)
    return UserPreferencesResponse(
        user_id=user.id,
        email=user.email,
        email_alerts_enabled=bool(prefs.get("email_alerts_enabled", False)),
        updated_at=prefs.get("updated_at"),
    )


@app.post("/api/user/preferences", response_model=UserPreferencesResponse)
async def update_preferences_endpoint(
    req: UpdatePreferencesRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Bật/tắt tùy chọn nhận cảnh báo lửa qua email"""
    updated = await set_user_preferences(user.id, user.email, req.email_alerts_enabled)
    return UserPreferencesResponse(
        user_id=user.id,
        email=user.email,
        email_alerts_enabled=bool(updated.get("email_alerts_enabled", False)),
        updated_at=updated.get("updated_at"),
    )


@app.post("/api/alerts/test-email", response_model=TestEmailResponse)
async def test_email_endpoint(user: AuthenticatedUser = Depends(get_current_user)):
    """
    Gửi email thử nghiệm độc lập với model, có giới hạn tần suất (cooldown).
    - Khi SMTP_MOCK=false: bắt buộc tài khoản Supabase đã xác minh email (không dùng mock auth @example.com)
      và chỉ trả thành công sau khi máy chủ SMTP chấp nhận thư.
    - Khi SMTP_MOCK=true: trả về trạng thái 'simulated' để UI hiển thị rõ đã mô phỏng.
    """
    if not settings.SMTP_MOCK:
        if user.is_mock:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Phiên đăng nhập hiện tại đang là Mock Auth (@example.com giả lập), không thể gửi email thật. "
                    "Hãy cấu hình Supabase Auth trong frontend/.env và backend/.env, sau đó đăng nhập lại bằng email thật."
                ),
            )
        if not user.email_confirmed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Địa chỉ email trên tài khoản Supabase chưa được xác minh. Vui lòng xác thực OTP trước.",
            )

    can_send, remaining = await can_send_test_email(user.id)
    if not can_send:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Vui lòng đợi {remaining} giây trước khi gửi lại email thử.",
        )

    result = await send_test_email(user.email)
    if not result.success:
        is_config_err = (result.error or "").startswith("ConfigError")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST if is_config_err else status.HTTP_502_BAD_GATEWAY,
            detail=result.message,
        )

    record_test_email_sent(user.id)
    return TestEmailResponse(
        success=True,
        mode=result.mode,
        status=result.status,
        message=result.message,
        recipient=user.email,
        cooldown_seconds=settings.TEST_EMAIL_COOLDOWN_SECONDS,
    )


@app.post("/api/alerts/reset-session")
async def reset_session_endpoint(req: ResetSessionRequest):
    """Xóa các ứng viên đang theo dõi dở dang khi tua video, đổi nguồn hoặc dừng AI"""
    backend_fire_tracker.reset_session(req.session_id)
    pipeline.reset_session(req.session_id)
    return {"status": "ok", "message": f"Đã reset phiên theo dõi {req.session_id}"}


@app.get("/api/alerts/session-dispatches", response_model=SessionDispatchesResponse)
async def get_session_dispatches_endpoint(
    session_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Lấy danh sách trạng thái gửi email thuộc phiên của người dùng (bảo đảm phân quyền)"""
    dispatches = await get_user_session_dispatches(user.id, session_id)
    items = [
        EmailDispatchItem(
            event_id=d["event_id"],
            session_id=d["session_id"],
            recipient_email=d["recipient_email"],
            status=d["status"],
            mode=d.get("mode", "real"),
            error_message=d.get("error_message"),
            sent_at=d.get("sent_at"),
            created_at=d["created_at"],
        )
        for d in dispatches
    ]
    return SessionDispatchesResponse(session_id=session_id, dispatches=items)


@app.post(
    "/api/infer/image",
    response_model=InferenceResponse,
    responses={
        400: {"model": ErrorResponse, "description": "Tệp ảnh không hợp lệ"},
        413: {"model": ErrorResponse, "description": "Kích thước tệp quá lớn"},
        503: {"model": ErrorResponse, "description": "Mô hình chưa sẵn sàng"},
    },
)
async def infer_image(
    file: UploadFile = File(..., description="Tệp ảnh dạng binary (JPEG, PNG, WebP)"),
    session_id: Optional[str] = Form(None),
    generation_id: Optional[int] = Form(None),
    frame_id: Optional[int] = Form(None),
    timestamp_ms: Optional[float] = Form(None),
    confidence_threshold: Optional[float] = Form(None),
    source_type: Optional[str] = Form("image", description="Nguồn: 'image', 'video' hoặc 'camera'"),
    use_mock: bool = Form(False, description="Chủ động bật chế độ xem thử mẫu khi chưa có checkpoint thật"),
    video_name: Optional[str] = Form(None, description="Video file name, used by the flicker gate"),
    user: Optional[AuthenticatedUser] = Depends(get_optional_user),
):
    """
    Điểm cuối suy luận dùng chung cho ảnh tĩnh và từng frame video/webcam.
    Nhận dữ liệu nhị phân qua multipart/form-data.
    """
    # 1. Kiểm tra kích thước tệp
    max_bytes = settings.MAX_IMAGE_SIZE_MB * 1024 * 1024
    content = await file.read()
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Kích thước tệp ({len(content) // 1024} KB) vượt quá giới hạn cho phép ({settings.MAX_IMAGE_SIZE_MB} MB).",
        )

    # 2. Giải mã hình ảnh bằng PIL
    try:
        image = Image.open(io.BytesIO(content))
        image.load()
    except (UnidentifiedImageError, Exception):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp tải lên không phải là ảnh hợp lệ hoặc dữ liệu bị hỏng.",
        )

    orig_w, orig_h = image.size
    # The slider value only filters what is drawn (display tracker); the model runs at the inference floor so that
    # rule R sees every box down to its policy's low level.
    slider = (
        confidence_threshold
        if confidence_threshold is not None
        else settings.DEFAULT_CONF_THRESHOLD
    )

    gate_applied, frame_index, steps = False, None, None

    # 3. Chọn bộ nhận diện (Thật hoặc Mô phỏng khi được yêu cầu rõ ràng)
    epoch_before = _model_epoch()
    model_short_name = active_cat.entry["key"] if active_cat is not None else (real_detector.model_filename if real_detector else "YOLO26n")
    pol_off, pol_on = (resolve_policy(None, False), None) if use_mock else _policies()
    floor = inference_floor(slider, [p for p in (pol_off, pol_on) if p is not None])

    if use_mock:
        if not mock_detector:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Mock detector chưa khởi tạo.",
            )
        items, inference_ms, mode = mock_detector.infer(image, floor)
        raw = [d.model_dump() for d in items]
    else:
        if active_cat is None and (not real_detector or not real_detector.is_ready()):
            error_msg = (
                real_detector.get_status().error_message
                if real_detector
                else "Mô hình AI chưa được nạp."
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "error": "model_not_ready",
                    "message": error_msg or "Mô hình chưa sẵn sàng. Vui lòng đặt checkpoint vào weights/ hoặc sử dụng chế độ 'Xem thử giao diện'.",
                },
            )

        try:
            cat = active_cat
            on_server = cat is not None and source_type == "video" and timestamp_ms is not None and cat.has_video(video_name)
            if on_server and cat.screens is not None:
                rows, inference_ms, orig_w, orig_h, frame_index, steps = await asyncio.to_thread(
                    cat.infer_video_steps, video_name, timestamp_ms, floor
                )
                gate_applied = True
            elif on_server:
                rows, inference_ms, orig_w, orig_h, frame_index = await asyncio.to_thread(
                    cat.infer_video, video_name, timestamp_ms, floor
                )
                gate_applied = cat.gate
            elif cat is not None:
                if cat.gate and source_type == "video":
                    logger.warning("Flicker gate: video '%s' is not on the server, running without the gate", video_name)
                rows, inference_ms = await asyncio.to_thread(cat.infer_image, image, floor)
            if cat is not None:
                raw = [dict(class_id=k, class_name=cat.names.get(k, f"class_{k}"), confidence=c, box=b) for k, c, b in rows]
                inference_ms, mode = round(inference_ms, 2), "real"
            else:
                items, inference_ms, mode = await asyncio.to_thread(
                    real_detector.infer, image, floor
                )
                raw = [d.model_dump() for d in items]
        except Exception as e:
            logger.error(f"Lỗi trong quá trình suy luận: {e}", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Lỗi suy luận mô hình: {str(e)}",
            )

    # 4. Alarm (rule R on the raw detections) and on-screen boxes (GraceTracker), one place for video, webcam and
    # network camera. An R episode start triggers the e-mail dispatch (not in mock mode, not for images).
    policy = pol_on if (gate_applied and pol_on is not None) else pol_off
    t_s = timestamp_ms / 1000.0 if timestamp_ms is not None else None
    if _model_epoch() != epoch_before:  # model switched during inference: drop this frame
        shown, alarm = [], None
    else:
        shown, alarm = pipeline.frame(
            session_id, source_type or "image", t_s, raw, slider, policy, gen_id=generation_id,
            frame_info=dict(source_type=source_type, model_name=model_short_name, is_mock=use_mock or mode != "real",
                            user_id=user.id if user else None, user_email=user.email if user else None,
                            user_email_confirmed=user.email_confirmed if user else False,
                            user_is_mock=user.is_mock if user else False),
            steps=steps,
        )

    return InferenceResponse(
        session_id=session_id,
        generation_id=generation_id,
        frame_id=frame_id,
        timestamp_ms=timestamp_ms,
        image_width=orig_w,
        image_height=orig_h,
        inference_ms=inference_ms,
        mode=mode,
        detections=[DetectionItem(**d) for d in shown],
        flicker_gate_applied=gate_applied,
        video_frame_index=frame_index,
        raw_detection_count=len(raw),
        inference_floor=round(floor, 4),
        alarm=alarm,
        policy=policy.as_dict(),
    )
