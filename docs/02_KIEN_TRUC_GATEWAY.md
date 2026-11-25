# 02. Kiến trúc Gateway — cổng serial ảo theo giao thức

## 1. Mục tiêu

Kiến trúc này giải quyết ba yêu cầu:

1. Chỉ một tiến trình sở hữu UART vật lý.
2. Client serial cũ chỉ cần đổi đường dẫn cổng.
3. Gateway hiểu ranh giới frame để định tuyến RX và xếp lịch TX an toàn.

```text
OTA client <-> /run/b300/tty-ota --\
                                      gatewayd <-> UART thật <-> STM32
VDA client <-> /run/b300/tty-vda --/
```

Data plane không dùng Unix Domain Socket, JSON-lines, Base64, topic bus hoặc
register API: payload luôn đi qua PTY và UART vật lý. Ngoại lệ duy nhất là
`/run/b300/otad.sock`, control socket nội bộ giữa WebUI và `otad`; nó không
mang payload UART và không thay thế PTY.

## 2. Thành phần

```text
gatewayd.py
  └── GatewayRouter
      ├── UartDriver
      ├── VirtualSerialPort[ota]
      ├── VirtualSerialPort[vda]
      ├── StreamDecoder từng PTY
      ├── MultiplexedDecoder cho UART RX
      ├── OtaProtocol / VdaProtocol
      └── TxScheduler
```

### `UartDriver`

- Mở duy nhất cổng vật lý.
- Đọc chunk byte.
- Ghi nguyên frame.
- Không hiểu protocol và không quyết định route.

### `VirtualSerialPort`

- Tạo một PTY pair.
- Giữ master FD trong gateway.
- Tạo symlink ổn định trong `/run/b300`.
- Chuyển byte client ghi vào PTY tới router.
- Ghi frame RX đã route về slave PTY.

### Protocol module

- Khai báo marker khởi đầu.
- Xác định chiều dài frame.
- Validate frame.
- Quan sát frame TX/RX để phát sinh `ProtocolAction`.
- Không mở UART hoặc PTY.

### Router

- Tạo runtime cho từng channel.
- Tách frame từ PTY client.
- Kiểm tra `blocked_by`.
- Áp dụng mode action.
- Enqueue frame vào scheduler.
- Decode UART RX và ghi về đúng PTY.

### Scheduler

- Priority lớn hơn được chọn trước.
- FIFO khi cùng priority.
- Chỉ chọn frame kế tiếp sau khi frame hiện tại hoàn tất.
- Không preempt và không trộn byte.

## 3. Luồng TX

```text
client write(bytes)
  -> PTY master
  -> StreamDecoder(protocol)
  -> complete frame
  -> blocked_by policy
  -> protocol.on_tx()
  -> TxScheduler(priority)
  -> UartDriver.write(full_frame)
  -> STM32
```

Một lần `serial.write()` của client không bắt buộc tương ứng một frame. PTY có thể chia hoặc gộp chunk; `StreamDecoder` chịu trách nhiệm ráp đúng frame.

### Ví dụ priority

```text
A: VDA đang gửi
B: VDA đang chờ, priority 60
C: OTA tới sau, priority 255
```

Thứ tự:

```text
A hoàn tất -> C -> B
```

## 4. Luồng RX

```text
STM32
  -> UART chunk
  -> MultiplexedDecoder
  -> protocol marker + frame_length + validate
  -> channel
  -> VirtualSerialPort.write_to_client()
  -> đúng client
```

- OTA frame chỉ tới `tty-ota`.
- VDA frame chỉ tới `tty-vda`.
- Frame invalid không được chuyển tiếp.
- Dữ liệu trước marker hợp lệ bị loại bỏ.
- Marker partial ở cuối chunk được giữ lại cho lần đọc tiếp theo.

## 5. OTA mode

OTA protocol kích hoạt mode `ota` khi client gửi một command mutating:

```text
HMKA, HA20, HA21, HA22, START
```

Channel có:

```yaml
blocked_by: [ota]
```

sẽ drop TX trong mode này.

Mode không nhả khi chỉ gửi `START`. Điều kiện nhả:

```text
client gửi START
-> STM32 trả START.OK
-> STM32 application trả INFO.OK.APP
-> release ota
```

Mục tiêu là không cho VDA chen vào khi STM32 vẫn đang ở bootloader hoặc đang chuyển trạng thái.

## 6. Cấu hình và code

`gateway.yaml` chỉ chứa:

- UART vật lý.
- Runtime directory.
- Tên PTY.
- Tên protocol.
- Priority.
- `blocked_by`.

Wire format nằm trong:

```text
gateway/protocols/ota.py
gateway/protocols/vda.py
```

## 7. Giới hạn hiện tại

- Một PTY chức năng nên có một service nghiệp vụ.
- Không có fan-out monitor qua PTY.
- Monitor dùng log/journal.
- Khi UART mất kết nối, gateway giữ PTY, đóng handle lỗi và thử mở lại theo exponential backoff 1s -> 2s -> ... -> 30s.
- Gateway không tự gửi lại frame bị lỗi trong khi reconnect; client phải tự xử lý timeout theo protocol của mình.
- VDA CRC8 chưa được verify tại gateway.
- Mode hiện hỗ trợ policy `ota`; mode mới cần cập nhật config validation và test.
- PTY chỉ có trên Linux/Unix.

## 8. Nguyên tắc mở rộng

Thêm protocol mới không được sửa scheduler hoặc UART driver. Thay đổi thường giới hạn ở:

```text
gateway/protocols/<name>.py
gateway/protocols/registry.py
gateway.yaml
tests/
docs/
```
