# Cài lại Pi B300-O-1 và kiểm chứng OTA ngày 09/10/2026

## Kết quả hiện tại

**Đã giao tiếp INFO và hoàn tất một phiên OTA thật** trên Pi `192.168.1.127`
với F4. Kết quả này thay thế trạng thái đã rollback/chưa giao tiếp của báo cáo 17.
Chưa kết luận nguyên nhân cụ thể khiến đường UART lỗi ở lần thử trước.

## Phạm vi và cấu hình

- Cài lại gateway/otad/WebUI từ gói gateway đã kiểm thử, tại `/opt/b300-gateway`.
- UART `/dev/serial0` → `/dev/ttyAMA0`, 230400 8N1. Bỏ console/kgdb UART,
  reboot và xác minh `/proc/cmdline`.
- Giữ cấu hình do người dùng đặt trong `/etc/aubot/main-uart.conf`:
  `port=/run/b300/tty-vda`, `baud=230400`.
- Drop-in `Agv_Controller.service.d/30-b300-gateway.conf` chỉ thêm quan hệ
  với gateway và chờ PTY, không ghi đè port bằng Environment.
- `gatewayd`, `otad`, `b300-webui`, `Agv_Controller`: enabled/active.
- fuser xác minh gateway mở UART vật lý, AGV_Controller mở `/dev/pts/1`
  qua `/run/b300/tty-vda`; journal controller xác nhận mở PTY thành công.
- WebUI `http://192.168.1.127:8080/`: HTTP 200. Giữ token lần cài trước.
- Auto-OTA **tắt**; manual OTA hoạt động khi auto tắt.
- Backup cấu hình trước lần cài lại: `/home/admin/b300-setup-backup-reinstall-20261009`.
- Không đổi wire format, scheduler, pinout hoặc source controller trong lần cài lại.

## Nạp ST-Link và OTA

Trước khi nạp, flash F4 khác lần trước: không có vector application OTA hợp lệ,
metadata corrupt, sector 0–2 chưa bảo vệ. Đã backup 512 KiB trước thao tác.
SHA256 backup `70049AADFA9C3E6CA704FCA90C8FDB2682178186741A15D22614A045BB41D3B7`.

- B300 ST-Link CLI 0.24.2, trusted bootloader `00060500`, factory provision
  thành công; bảo vệ lại S0–S2. Không mass erase hoặc đổi RDP.
- Application từ clone `B300-Main-gateway-ota-20261009/Objects/Main_B300.hex`:
  version `00010003`, protocol `00030000`, base `0x08010000`, size 136424,
  CRC32 `5C781471`, SHA256
  `BD0D723DC3EEA445F01FD85D7D2522BA089E612644AA539C085E53FDD78B1A41`.
- ST-Link verify/reset thành công: readback STLM 44 byte, VERIFIED sequence 1
  → CONFIRMED sequence 2, PC `0x0802613A`, BKP1R=0.
- Pi trả `INFO.OK.APP.B300_F407ZE.00010003.00030000.08010000.0000003F`.
- Chạy manual `request-update`: APP → BOOT `00060500` → truyền 285/285 chunk,
  136424 byte → APP, daemon báo `COMPLETE`, progress 100%.
- Đọc độc lập sau OTA bằng B300 ST-Link: metadata **OTAM CONFIRMED**,
  sequence 4, size 136424, CRC32 `5C781471`, metadata CRC hợp lệ.
- Gateway nhả OTA mode sau khi application trở lại; INFO vẫn thành công khi
  controller đã mở PTY VDA.
- Cảnh báo sequence gap xuất hiện tại chuyển APP/BOOT, nơi sequence khởi động
  lại; không làm thất bại phiên OTA đã kiểm chứng.

## Test và giới hạn nghiệm thu

Đã kiểm chứng phần cứng: ST-Link boot/app, reboot Pi, INFO, một manual OTA thật,
metadata readback, controller mở PTY và ownership UART, HTTP WebUI.
Gói source dùng lại bản đã pass 185 Python/PTY và 7 JavaScript tests;
không chạy lại toàn bộ suite trong lần reinstall không đổi code này.

Chưa chạy soak, ngắt nguồn giữa OTA, regression chức năng chuyển động/VDA đầy đủ,
hoặc auto-OTA end-to-end. Rủi ro NVM 0x08080000/0x080A0000 trên target báo
512 KiB còn nguyên; pinout chỉ ở trạng thái **FIRMWARE_ONLY**.
Không dùng kết quả một phiên OTA để kết luận toàn bộ sản phẩm đã nghiệm thu.
Điều kiện merge phần tích hợp: hoàn tất regression còn lại theo phạm vi release.
Chưa commit/push.

Evidence:
`C:\Users\Admin\Documents\STM32\b300-stlink-evidence\pi-reinstall-20261009`
gồm `before.bin`, `bootloader.jsonl`, `app-plan.json`, `application.jsonl`,
`ota-result.json`, `ota-metadata.json`, `pi-final.txt`, `info-with-controller.txt`.
