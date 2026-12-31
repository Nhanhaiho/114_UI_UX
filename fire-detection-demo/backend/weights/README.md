# Thư mục chứa Checkpoint Mô hình (Weights)

Đã tích hợp checkpoint thật:
- **Tệp trọng số hiện tại**: `weights/src_ratio8.pt` (hoặc `best.pt`)
- **Kiến trúc mô hình**: YOLO26n-P2 kèm module Spatial-Relational Co-Attention (SRC) với sr_ratio=8.
- **Danh sách lớp (model.names)**:
  - `0`: `fire` (Lửa)
  - `1`: `smoke` (Khói)

## Cấu hình qua .env
```env
MODEL_PATH=weights/src_ratio8.pt
MODEL_CODE_DIR=model_code
DEVICE=  # để trống chọn GPU CUDA nếu có, hoặc điền 'cuda:0', 'cpu'
IMGSZ=640
CONF_THRESHOLD=0.25
```

## Mô hình của luận văn

- `weights/final/` (có sẵn trong repo): hệ thống cuối cùng LFG-v1, HTFG và baseline YOLO26n-P2-FT, seed 42 và 2026.
  Backend tự nạp LFG-v1 khi khởi động (`DEMO_MODEL_KEY=lfg_v1_s42`).
- `weights/designs/` (tùy chọn, khoảng 110 MB): 10 thiết kế dùng để so sánh. Chạy trong thư mục `backend`:

```powershell
python get_designs.py
```

Cổng nhấp nháy (flicker gate) của LFG-v1 và HTFG chỉ hoạt động với video tải lên, không hoạt động với webcam, camera IP hoặc ảnh.
