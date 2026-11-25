# 13. Triển khai MUX V1

Trạng thái: `DRAFT — Bootloader và Application đã build sạch; chưa test board B300 V2`.

## Quy ước wire bắt buộc

UART vật lý chỉ mang B300 MUX V1. Payload bên trong không đổi.

| Kênh | ID | PTY Pi | Payload |
|---|---:|---|---|
| OTA | 1 | `/run/b300/tty-ota` | OTA ASCII/binary (`INFO`, `HA20`… ) |
| VDA | 2 | `/run/b300/tty-vda` | frame VDA hiện hữu |
| FMS | 3 | `/run/b300/tty-fms` | FMS fleet frame |
| Route | 4 | `/run/b300/tty-route` | Route map frame |

Gateway Pi và `Task_Gateway_COM3` chỉ bọc/tháo MUX và route theo ID. OTA/VDA là
cấu hình runtime chuẩn. Route/FMS được giữ sẵn contract nhưng mặc định
`B300_ROUTE_FMS_MODE_DISABLED` và `enabled: false`; chỉ bật đồng thời ở
Application và `gateway.yaml` khi integration test Route/FMS đã hoàn tất.

## Thứ tự deploy bắt buộc

1. Dừng `gatewayd` và `otad` trên Pi.
2. SCP code gateway mới sang Pi, kiểm tra OTA 1 và VDA 2 đang bật; FMS 3 và Route 4 phải để tắt mặc định.
3. Build sạch hai Keil project: `bootloader_std.uvprojx`, `application/Main.uvprojx`.
4. Nạp **Bootloader bằng ST-Link**, sau đó nạp **Application MUX V1 bằng ST-Link**.
5. Khởi động lại `gatewayd`, sau đó `otad`.
6. Test `INFO`, VDA, OTACHECK và OTA một ảnh test; kiểm tra `START.OK` rồi `INFO.OK.APP`.

Trong test OTA, kiểm tra VDA bị từ chối trong khi OTA đang chạy và chỉ hoạt động
lại sau khi gateway nhận event MUX control từ Application sau `INFO.OK.APP`.

Không nạp từng thành phần riêng lẻ: firmware cũ gửi raw UART, còn firmware V3 chỉ hiểu MUX.

## Lệnh Windows an toàn

Từ root repository, mặc định chỉ kiểm tra Pi/ST-Link và file HEX, không thay đổi
thiết bị nào:

```powershell
.\scripts\Deploy-MuxV3.ps1
```

Chỉ khi cả Pi và ST-Link đều `READY`, mới chạy triển khai đồng bộ:

```powershell
.\scripts\Deploy-MuxV3.ps1 -FlashStm32 -CopyGateway -RestartServices
```

Script sẽ dừng nếu thiếu một trong hai thiết bị. Nó nạp Bootloader trước,
Application sau, rồi mới copy/restart gateway trên Pi.

## Lệnh Pi sau khi đã SCP

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
python3 -m compileall -q gateway gatewayd.py tools
python3 -c "from gateway.config import load_gateway_config; print(load_gateway_config('gateway.yaml').enabled_channels)"
sudo systemctl restart gatewayd
sudo systemctl restart otad
systemctl --no-pager --full status gatewayd otad
```

## Test tối thiểu

```bash
python3 tools/uart.py --port /run/b300/tty-ota --info
```

Kết quả phải là phản hồi `INFO.OK` qua PTY. Nếu không có phản hồi, dừng tại đây và lấy log:

```bash
journalctl -u gatewayd -u otad -n 100 --no-pager
```

## Giới hạn đã biết

- Build C/Keil đã chạy sạch; hardware regression chưa được chạy trên board B300 V2.
- OTA mode ownership trên Pi phải được kiểm tra end-to-end trước release; gateway payload-neutral không được tự suy diễn từ `HA20` hoặc `START`.
