# 11. OTA daemon nền và WebUI

Luồng vận hành chuẩn:

```text
Web browser → b300-webui.service → /run/b300/otad.sock → otad.service
                                                        → tty-ota → gatewayd → STM32
```

- `gatewayd.service` luôn sở hữu UART vật lý và tạo PTY.
- `otad.service` là process duy nhất sở hữu `tty-ota` khi chạy nền.
- `otad.service` có `BindsTo=` và `PartOf=` với `gatewayd.service`; sau một lần
  gateway restart, systemd khởi động lại otad sau khi PTY và `otad.sock` mới đã
  sẵn sàng.
- WebUI chỉ đọc trạng thái, gửi `info` hoặc yêu cầu `request-update` cho otad qua
  control socket. WebUI không mở UART/PTY và không truyền frame OTA.

Khởi động nền:

```bash
sudo systemctl enable --now gatewayd otad b300-webui
systemctl is-active gatewayd otad b300-webui
```

Mở WebUI theo [14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md). Nút **Read STM32
INFO** bị otad từ chối trong lúc upload; nút **Yêu cầu STM32 kiểm tra & OTA**
gửi `#.UPDCHECK.@` đến Application. Application đặt cờ update-check, giữ STOP
200 ms rồi reset vào Bootloader. Chỉ sau `OTACHECK`, otad mới chọn firmware đúng
board/protocol/app-base, sau đó chọn file firmware lưu mới nhất cho board để bắt
đầu truyền OTA. Version không được dùng để lọc package.

OTA tự động vẫn chỉ bắt đầu khi STM32 gửi `OTACHECK`. WebUI không thể ép gửi
frame OTA trực tiếp và không bypass kiểm tra board/protocol/app-base/manifest của
otad. Version không phải điều kiện chọn firmware.

Tab **Quản lý OTA** có thể nhận `.hex`, `.ihx` hoặc `.bin` qua trình duyệt vào
`B300_OTA_HOME/uploads/`. WebUI giới hạn request 2 MiB, ghi file tạm, kiểm tra
manifest/Application base/kích thước rồi mới công bố file. Nút chuyển package
chỉ hoạt động khi `otad=IDLE`; firmware chờ trước đó được chuyển vào `backup/`
trước khi package upload vào `firmware/`. WebUI giữ khóa liên tiến trình
`B300_OTA_HOME/.firmware-library.lock`, rồi lấy lease điều phối từ `otad` qua
control socket trước khi đổi file. Trong giao dịch này `otad` không đọc
`OTACHECK`, không chọn firmware và không quét lại thư mục; status dùng snapshot
gần nhất. Khóa do kernel giữ vẫn chặn một tiến trình `otad` vừa restart. Upload và chuyển file không gửi frame
OTA; người vận hành vẫn phải bấm **Yêu cầu STM32 kiểm tra & OTA** riêng.

Recovery kỹ thuật không có WebUI: dừng `otad` rồi dùng `tools/uart.py` qua
`/run/b300/tty-ota`; không dùng UART vật lý trực tiếp khi gatewayd đang active.

## Chế độ tự động và nhật ký

`otad` lưu lựa chọn OTA tự động trong `B300_OTA_HOME/.auto-ota.json`. Khi lựa
chọn này tắt, daemon bỏ qua `OTACHECK` tự động. Yêu cầu thủ công
`request-update` vẫn được phép khi STM32 ở Application và không có upload
đang chạy; chỉ sau `UPDCHECK.OK` và `OTACHECK` của yêu cầu đó mới bắt đầu OTA.
Khi nạp/debug bằng ST-Link, tắt tự động và không gửi yêu cầu OTA thủ công.

Kết nối tới Bootloader hoặc gặp lỗi upload đưa daemon vào `WAIT_OTACHECK`;
daemon không tự gửi lại phiên thất bại. `last_result` giữ lỗi và nguồn yêu cầu,
`last_otacheck_at` giữ thời điểm OTACHECK gần nhất trong phiên daemon. Timeout
chờ Bootloader trở về `IDLE` nhưng vẫn giữ kết quả thất bại. Các sự kiện lỗi
được lưu bền trong nhật ký; các trường trạng thái này không được khôi phục
sau khi daemon restart.

Mọi sự kiện OTA có nguồn `AUTO`, `MANUAL` hoặc `SYSTEM` được daemon ghi bền vào
`B300_OTA_HOME/notifications/`. WebUI đọc lịch sử qua `otad.sock`; WebUI không
ghi trực tiếp vào file lịch sử hay UART. Hệ thống xóa các segment lịch sử cũ
nhất để giữ tổng dung lượng không quá 512 MiB.
