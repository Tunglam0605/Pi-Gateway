# Mục lục tài liệu Gateway B300

Đọc theo thứ tự dưới đây. Người mới vận hành chỉ cần bắt đầu từ tài liệu 01,
sau đó dùng 06 khi nạp firmware và 09 khi có lỗi.

| Thứ tự | Tài liệu | Dành cho |
|---|---|---|
| 01 | [Hướng dẫn nhanh](01_HUONG_DAN_NHANH.md) | Cài/chạy lần đầu trên Pi |
| 02 | [Kiến trúc gateway](02_KIEN_TRUC_GATEWAY.md) | Hiểu PTY, UART và luồng dữ liệu |
| 03 | [Cấu hình gateway](03_CAU_HINH_GATEWAY.md) | Sửa `gateway.yaml` |
| 04 | [Tích hợp client](04_TICH_HOP_CLIENT.md) | Chuyển code serial cũ sang PTY |
| 05 | [Phát triển giao thức](05_PHAT_TRIEN_GIAO_THUC.md) | Thêm protocol/channel mới |
| 06 | [Vận hành OTA](06_VAN_HANH_OTA.md) | Nạp firmware STM32 từng bước |
| 07 | [Cài đặt và vận hành Pi](07_CAI_DAT_VA_VAN_HANH_PI.md) | systemd, quyền, restart, UART |
| 08 | [Kiểm thử](08_KIEM_THU.md) | Unit test và hardware test |
| 09 | [Khắc phục sự cố](09_KHAC_PHUC_SU_CO.md) | Chẩn đoán lỗi PTY/UART/OTA/VDA |
| 10 | [Kiểm tra release](10_KIEM_TRA_RELEASE.md) | Điều kiện phát hành |
| 11 | [OTA daemon nền và WebUI](11_OTA_DAEMON_NEN_VA_WEBUI.md) | Vận hành OTA tự động an toàn |
| 12 | [B300 MUX Transport V1](12_B300_MUX_TRANSPORT_V1.md) | Transport envelope và migration |
| 13 | [Triển khai MUX V1](13_TRIEN_KHAI_MUX_V1.md) | Nạp đồng bộ Bootloader, Application và Pi |
| 14 | [Gateway WebUI](14_WEBUI_GATEWAY.md) | Cấu hình, giám sát và API nội bộ |
| 15 | [Setup hàng loạt Raspberry Pi](15_SETUP_HANG_LOAT_PI.md) | Cài đồng bộ gateway, OTA daemon và WebUI lên Pi mới |
| 16 | [Rà soát và đồng bộ Pi B300-3-01](16_AUDIT_PI_B300_3_01_20261009.md) | Bằng chứng runtime, khác biệt triển khai và kết quả đồng bộ OTA/WebUI ngày 09/10/2026 |
| 17 | [Triển khai Pi mới B300-O-1](17_DEPLOY_PI_B300_O_1_20261009.md) | Setup và ST-Link đã xác minh; OTA end-to-end còn vướng UART TTL |
| 18 | [Cài lại Pi và OTA thành công](18_REINSTALL_PI_OTA_PASS_20261009.md) | Trạng thái mới nhất: INFO và một phiên OTA thật đã pass, controller mở PTY VDA |

## Luồng vận hành hằng ngày

```text
01 cài lần đầu và chọn chạy thủ công hoặc systemd
→ 07 xem chi tiết hai chế độ vận hành
→ 06 chạy OTA
→ 09 khi có lỗi
```

Tài liệu cho coding agent: `../AGENTS.md` và `AGENTS.md` trong thư mục mục tiêu.

WebUI control plane và publish nội bộ: [14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md).

Khi thêm module mới cho hệ thống MUX hiện tại, trước hết phải đăng ký một
`channel_id` duy nhất ở cả STM32 và `gateway.yaml`; xem tài liệu 03 và 05.
Delimiter/length/CRC, nếu có, là protocol của **payload bên trong MUX**, không
phải cơ chế route trên UART vật lý.
