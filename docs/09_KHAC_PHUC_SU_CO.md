# 09. Khắc phục sự cố

## 1. Gateway không khởi động

Nếu đang dùng service nền, dừng nó trước khi chạy lệnh debug để không tranh UART
và PTY:

```bash
sudo systemctl stop otad gatewayd
```

```bash
python3 gatewayd.py --config gateway.yaml --log-level DEBUG
```

Kiểm tra:

```bash
python3 -c "from gateway.config import load_gateway_config; print(load_gateway_config('gateway.yaml'))"
```

Lỗi thường gặp:

- YAML sai indent.
- `uart.port` không tồn tại.
- User không thuộc `dialout`.
- UART đang bị process khác mở.
- Runtime directory không ghi được.
- Protocol trong YAML chưa đăng ký.

## 2. `Permission denied` với UART

```bash
PORT=/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
ls -l "$PORT"
groups
sudo usermod -aG dialout admin
```

Đăng xuất/đăng nhập hoặc reboot sau khi đổi group.

## 3. PTY không xuất hiện

```bash
systemctl status gatewayd
journalctl -u gatewayd -n 100 --no-pager
ls -ld /run/b300
```

Kiểm tra `RuntimeDirectory=b300` trong service và `runtime.directory` trong YAML phải cùng mục tiêu.

## 4. PTY tồn tại nhưng client không mở được

```bash
namei -l /run/b300/tty-ota
readlink -f /run/b300/tty-ota
```

Gateway restart sẽ tạo `/dev/pts/N` mới; client phải mở lại symlink, không cache target cũ.

## 5. Client không nhận response

Xác định:

- Client gửi đúng PTY?
- Frame có đủ marker/suffix/length?
- Gateway có drop frame invalid?
- STM32 có trả response?
- Response thuộc protocol/channel nào?
- Client parser có timeout quá ngắn?

Chạy gateway với DEBUG và thu frame/client log đồng thời.

## 6. VDA bị drop

Log:

```text
drop TX channel=vda blocked_by=ota
```

Nghĩa là OTA mode đang active. Kiểm tra OTA đã có:

```text
START.OK -> INFO.OK.APP
```

Nếu OTA thất bại trước release, không tự xóa mode bằng cách sửa runtime; xác định trạng thái STM32 trước.

## 7. WebUI hoặc client OTA cố dùng cổng vật lý

Xóa/chỉnh settings cũ hoặc chọn:

```text
/run/b300/tty-ota
```

Không cho tool fallback tới UART vật lý (`/dev/ttyACM*`, `/dev/ttyUSB*` hoặc
`/dev/serial/by-id/*`).

## 8. Gateway báo UART busy

```bash
PORT=/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
sudo lsof "$PORT"
sudo fuser -v "$PORT"
```

Dừng direct OTA tool, serial terminal, ModemManager hoặc service khác đang mở cổng.

## 9. Frame bị mất hoặc sai route

Kiểm tra protocol:

- Marker có mơ hồ không?
- `frame_length()` có trả đúng tổng chiều dài không?
- `max_frame` đủ lớn không?
- ETX/suffix có nằm trong payload không?
- Có test marker OTA trong VDA payload chưa?

Không khắc phục bằng cách broadcast frame sang mọi PTY.

## 10. Service restart liên tục

```bash
systemctl show gatewayd -p NRestarts
journalctl -u gatewayd --since "-10 min"
```

Nguyên nhân thường:

- UART mất.
- PTY path là file thật, gateway từ chối thay.
- Exception trong protocol registry.
- Permission/runtime directory.

## 11. Thu thập gói chẩn đoán

```bash
git rev-parse HEAD
python3 --version
uname -a
cat gateway.yaml
systemctl status gatewayd --no-pager
journalctl -u otad -n 300 --no-pager
journalctl -u gatewayd -n 300 --no-pager
ls -l /run/b300
ls -l /dev/serial/by-id/
PORT=/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
sudo lsof "$PORT"
```

Ẩn thông tin nhạy cảm trước khi chia sẻ.
