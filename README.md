# Bot tin bất động sản

Quét RSS của CafeF, VnExpress, Vietstock 15 phút một lần (6h–23h giờ Việt Nam) và gửi tiêu đề kèm link về Telegram. Chạy bằng GitHub Actions.

- Đổi nguồn, từ khóa, nơi nhận: sửa `cau_hinh.ini`. Đổi giờ thì sửa thêm lịch trong `.github/workflows/tin.yml`.
- Token và chat ID nằm trong **Settings > Secrets and variables > Actions**, tên `TELEGRAM_TOKEN` và `CHAT_ID`. Không ghi vào code.
- `tin_da_gui.json` là danh sách tin đã gửi, bot tự cập nhật.
