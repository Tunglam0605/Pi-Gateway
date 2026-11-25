# 04. Tích hợp client — chuyển serial trực tiếp sang Gateway PTY

## 1. Mục tiêu

Client cũ vẫn dùng API serial. Chỉ thay cổng vật lý thành PTY chức năng.

Trước:

```python
serial.Serial("/dev/serial/by-id/<physical-uart>", 230400)
```

Sau:

```python
serial.Serial("/run/b300/tty-ota", 230400)
```

VDA:

```python
serial.Serial("/run/b300/tty-vda", 230400)
```

## 2. Phần nên giữ nguyên

- Frame encoder.
- Frame parser.
- CRC/checksum phía client.
- Request ID.
- Timeout nghiệp vụ.
- Retry policy.
- State machine.
- Compatibility validation.
- UI không liên quan quyền sở hữu UART.

## 3. Phần cần thay

- Default port.
- Port scan: chỉ hiển thị PTY chức năng hoặc bỏ scan.
- Help text và config persistence.
- Error message khi gateway chưa chạy.
- Không reset/reconfigure physical UART từ client.

Baud truyền vào `serial.Serial` được giữ để tương thích API, nhưng baud vật lý do `gateway.yaml` quyết định.

## 4. Quy tắc ownership

- Chỉ `gatewayd` mở UART thật.
- Client không được fallback tự động về bất kỳ UART vật lý nào (`/dev/ttyACM*`,
  `/dev/ttyUSB*` hoặc `/dev/serial/by-id/*`).
- Không chạy direct mode đồng thời với gateway.
- Một PTY nghiệp vụ nên do một service mở.
- Monitor không mở PTY nghiệp vụ để tranh RX.

## 5. Hành vi serial cần lưu ý

PTY hỗ trợ tốt:

- `read()`
- `write()`
- timeout phía client
- `in_waiting`
- blocking/non-blocking cơ bản

PTY không đại diện đầy đủ cho:

- physical baud change
- DTR/RTS wiring
- USB VID/PID
- physical disconnect/reconnect
- `exclusive=True` trên mọi nền tảng

Client không nên dùng PTY để suy ra loại USB adapter.

## 6. Startup order

```text
gatewayd start
-> PTY symlink xuất hiện
-> client mở PTY
-> client gửi request
```

Client nên xử lý trường hợp PTY chưa tồn tại bằng backoff:

```python
import time
import serial

while True:
    try:
        port = serial.Serial("/run/b300/tty-vda", 230400, timeout=0.1)
        break
    except serial.SerialException:
        time.sleep(1.0)
```

Không tự chuyển sang physical UART khi retry.

## 7. Request/response

Gateway chỉ route theo protocol/channel, không thay state machine client.

Client vẫn phải:

- Ghép response theo Request ID nếu protocol có ID.
- Bỏ unsolicited frame không liên quan.
- Quản lý timeout.
- Không tự phát lại mutating request sau khi không biết trạng thái thiết bị.

## 8. Checklist migration

```text
[ ] Thay default port bằng /run/b300/tty-<channel>
[ ] Xóa fallback tới UART vật lý
[ ] Giữ parser/encoder/CRC
[ ] Kiểm tra fragmented RX
[ ] Kiểm tra nhiều frame nối tiếp
[ ] Kiểm tra gateway restart
[ ] Kiểm tra client restart
[ ] Kiểm tra behavior khi PTY chưa tồn tại
[ ] Chạy hardware smoke test
```

## 9. Khi nào phải thêm protocol module

Chỉ thay port là đủ khi channel/protocol đã tồn tại.

Phải thêm module mới khi:

- Marker khác.
- Cách xác định chiều dài khác.
- CRC/validation khác.
- Cần mode action riêng.
- RX phải route sang PTY mới.
