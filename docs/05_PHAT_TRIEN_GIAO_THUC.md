# 05. Phát triển giao thức payload trong MUX

## 1. Mục tiêu

UART vật lý B300 chỉ dùng MUX V1. Gateway route theo `channel_id`; nó không suy
đoán task từ marker của payload. Mỗi protocol nghiệp vụ bên trong một channel
vẫn được triển khai trong một file nhỏ, test độc lập và đăng ký rõ ràng.

```text
gateway/protocols/
├── base.py
├── decoder.py
├── registry.py
├── ota.py
└── vda.py
```

## 2. Contract `FrameProtocol`

Protocol phải khai báo:

```python
class ExampleProtocol(FrameProtocol):
    name = "example"
    marker = b"..."
    max_frame = 1024

    def frame_length(self, buffer: bytearray) -> int | None:
        ...

    def validate(self, frame: bytes) -> bool:
        ...
```

`frame_length()` được gọi khi buffer đã bắt đầu bằng `marker`:

- `None`: frame chưa đủ.
- `-1` hoặc giá trị <= 0: frame invalid, decoder resync.
- Số dương: tổng chiều dài frame hoàn chỉnh.

`validate()` không được thay đổi bytes trên wire.

## 3. Protocol action

Protocol có thể quan sát frame hoàn chỉnh:

```python
def on_tx(self, frame: bytes) -> ProtocolAction:
    return ProtocolAction(activate_mode="ota")

def on_rx(self, frame: bytes) -> ProtocolAction:
    return ProtocolAction(release_mode="ota")
```

Chỉ dùng action cho state thuộc protocol. Không mở UART, PTY hoặc gọi scheduler trong protocol module.

## 4. Ví dụ delimiter

```python
class DiagnosticsProtocol(FrameProtocol):
    name = "diagnostics"
    marker = b"$D"
    suffix = b"\r\n"
    max_frame = 1024

    def frame_length(self, buffer: bytearray):
        end = buffer.find(self.suffix, len(self.marker))
        if end < 0:
            return -1 if len(buffer) > self.max_frame else None
        return end + len(self.suffix)

    def validate(self, frame: bytes) -> bool:
        return (
            super().validate(frame)
            and frame.startswith(self.marker)
            and frame.endswith(self.suffix)
        )
```

## 5. Ví dụ length field

Protocol phải xác định rõ:

```text
marker
header size
length offset
length size
endianness
fixed overhead
max payload
end marker
CRC/checksum
```

Không đoán các giá trị này. Phải đối chiếu source, spec hoặc captured frame đáng tin cậy.

## 6. Đăng ký

Trong `registry.py`:

```python
from .diagnostics import DiagnosticsProtocol

_PROTOCOLS = {
    "ota": OtaProtocol,
    "vda": VdaProtocol,
    "diagnostics": DiagnosticsProtocol,
}
```

Không dùng auto-discovery `importlib` ở giai đoạn hiện tại.

## 7. Đăng ký MUX channel và YAML

Trước khi thêm channel, phải chọn một `channel_id` chưa dùng và đăng ký cùng ID
ở STM32 (`Task_Gateway_COM3`). Không cấp ID 0 hoặc 255. ID 1 là OTA được bảo vệ;
ID 2..254 có thể dùng khi không trùng channel đang có. VDA đang dùng ID 2 theo
cấu hình mặc định, còn FMS/Route không còn giữ sẵn ID 3/4.

```yaml
protocols:
  diagnostics:
    type: delimiter
    protected: false
    label: Diagnostics payload
    marker_hex: 2444
    suffix_hex: 0D0A
    max_frame: 1024
channels:
  diagnostics:
    enabled: true
    protected: false
    virtual_port: tty-diagnostics
    protocol: diagnostics
    channel_id: 192
    priority: 30
    blocked_by: [ota]
```

`channel_id` là địa chỉ route của MUX. Marker, length hoặc CRC là framing của
payload sau khi MUX đã tháo envelope; không dùng chúng để nhận diện trực tiếp
trên UART vật lý.

## 8. Test bắt buộc

Cho mỗi protocol:

```text
[ ] Frame hoàn chỉnh
[ ] Frame bị chia nhiều chunk
[ ] Hai frame nối tiếp trong một chunk
[ ] Noise trước marker
[ ] Partial marker ở cuối chunk
[ ] Declared length quá lớn
[ ] Sai suffix/ETX
[ ] Buffer vượt max_frame
[ ] Marker protocol khác nằm trong payload
[ ] on_tx/on_rx action nếu có
```

Với protocol binary có CRC, test:

```text
valid CRC
invalid CRC
known vector
```

## 9. Marker ambiguity bên trong payload

MUX channel ID đã quyết định PTY đích trước. Marker chỉ được parser của chính
client dùng sau đó, nên marker của hai channel khác nhau không xung đột trên
UART vật lý. Hai protocol cùng **một** channel vẫn không được dùng marker giống
nhau hoặc prefix mơ hồ nếu chưa có rule phân biệt và test đầy đủ.

## 10. Review checklist

- Protocol module nhỏ và không phụ thuộc runtime I/O.
- `channel_id` duy nhất, đã đăng ký cùng giá trị ở STM32.
- Không hard-code channel path.
- `max_frame` hữu hạn.
- Invalid data có đường resync.
- Không làm decoder giữ buffer vô hạn.
- Tài liệu wire format và giới hạn được cập nhật.

## 11. Generator delimiter cũ

`tools/generate_channel.py` là generator phát triển của kiến trúc trước MUX.
Manifest hiện chưa sinh `channel_id` hay đăng ký STM32. Vì vậy **không dùng nó
để thêm client vào hệ thống MUX hiện tại**. Việc thêm MUX channel phải làm theo
mục 7, đồng bộ source Pi, `gateway.yaml`, STM32 và test.

Không có lệnh generator nào trong quy trình MUX hiện hành. Chỉ chọn delimiter
khi marker/suffix đã có wire specification rõ. Frame binary, length field, CRC
hoặc protocol có action mode riêng phải có implementation và test vector riêng.
