# 03. Cấu hình Gateway

File runtime là `gateway.yaml`. Schema hiện hành là **version 2**. `gatewayd`
chỉ đọc file khi start; sửa file không có hiệu lực cho tới khi restart service.

## Schema chuẩn

```yaml
version: 2
runtime:
  directory: /run/b300
drivers:
  stm32_uart:
    type: serial
    enabled: true
    label: Main STM32 RS485 (đã kiểm chứng)
    connection:
      port: /dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
      baudrate: 230400
      data_bits: 8
      parity: none
      stop_bits: 1
      flow_control: none
    io:
      read_size: 4096
      read_timeout: 0.05
      write_timeout: 2.0
protocols:
  ota: {type: mux_v1, protected: false, label: B300 OTA, max_payload: 480}
  vda: {type: mux_v1, protected: false, label: B300 VDA, max_payload: 480}
channels:
  ota: {enabled: true, protected: true, label: OTA Firmware Update,
        driver: stm32_uart, protocol: ota, channel_id: 1,
        virtual_port: tty-ota, priority: 255, blocked_by: []}
  vda: {enabled: true, protected: false, label: VDA Communication,
        driver: stm32_uart, protocol: vda, channel_id: 2,
        virtual_port: tty-vda, priority: 60, blocked_by: [ota]}
```

MVP chỉ chạy **một** driver `serial` có `enabled: true`. Driver disabled được
lưu được nhưng không chạy. `runtime.directory` phải là đường dẫn POSIX tuyệt
đối; `virtual_port` chỉ là basename, không chứa `/`, `\` hoặc `..`.

## Cổng RS485 đã kiểm chứng trên EdgeBox B300

Trên EdgeBox đang test, RS485 kết nối STM32 B300 là interface `if00` của USB
Dual Serial có serial `5AFA019614`:

```text
/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
```

Không ghi `/dev/ttyACM0` vào `gateway.yaml`: số `ttyACM<N>` có thể đổi sau
reboot hoặc rút/cắm USB. Symlink `by-id` giữ nguyên khi interface này bị Linux
đánh lại số ACM. Đây là mapping **đã kiểm chứng trên EdgeBox hiện tại**, không
phải khẳng định pinout cho mọi phần cứng khác.

## Quy ước MUX ID

Chỉ **MUX ID 1** là cố định và được bảo vệ cho OTA. ID 0 và 255 là ID kỹ thuật,
không cấp cho client. Các ID 2..254 còn lại là ID cấu hình: chúng chỉ không dùng
được khi đã có channel khác dùng thật trong cấu hình hiện hành.

VDA mặc định đang dùng ID 2, nhưng không được bảo vệ. FMS, Route hoặc client mới
đều phải được tạo qua WebUI với một ID đang trống; không còn giữ sẵn ID 3/4.
Nếu Application sau này bật FMS/Route thì firmware và channel tương ứng trên Pi
phải đăng ký cùng một ID trước khi truyền dữ liệu.

## Protocol và channel

Transport chuẩn là `mux_v1`. Không có import module/class/code từ YAML. Một
protocol payload riêng (delimiter, length hoặc CRC) chỉ được khai báo bên trong
payload MUX sau khi đã có implementation và test vector riêng; không thêm
delimiter trực tiếp vào UART vật lý.

Ví dụ khung khai báo client MUX khi STM32 đã đăng ký cùng ID:

```yaml
channels:
  diagnostics:
    enabled: true
    protected: false
    label: Diagnostics
    driver: stm32_uart
    protocol: mux_v1
    channel_id: 192
    virtual_port: tty-diagnostics
    priority: 30
    blocked_by: [ota]
```

Channel ID phải được đăng ký đồng thời ở STM32. Payload có marker/length/CRC
riêng vẫn do client định nghĩa; gateway chỉ bọc/tháo MUX và route theo ID.

Chỉ OTA là `protected` và không được đổi: `ota`/`tty-ota`/priority 255. VDA là
client có thể bật/tắt hoặc xóa qua WebUI, nhưng giữ `tty-vda`/priority 60 và
`blocked_by: [ota]` để TX VDA luôn bị chặn trong OTA mode. `protected` là quyền
quản lý cấu hình; `blocked_by` mới là chính sách truyền dữ liệu khi OTA.

## Quy tắc priority

Priority nằm trong `0..255`; số lớn hơn được scheduler chọn trước khi có nhiều
frame đang chờ. `255` được dành riêng cho OTA, nên module khai báo thêm chỉ dùng
`0..254`. Priority không ngắt một frame đang ghi; các frame cùng priority vẫn theo
FIFO. WebUI hiển thị danh sách channel theo thứ tự này ngay cạnh ô nhập priority.

## Tương thích và quy trình sửa

YAML version 1 cũ vẫn load được và chỉ migrate trong bộ nhớ. `gatewayd` không
tự ghi lại file cũ. Dùng WebUI lần Save đầu tiên để chuyển có chủ đích sang v2:

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
python3 webui.py
```

Hoặc sửa bằng editor, sau đó:

```bash
python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"
sudo systemctl restart gatewayd
sleep 2
systemctl is-active gatewayd
ls -l /run/b300/tty-ota /run/b300/tty-vda
```

Ưu tiên `/dev/serial/by-id/` thay vì `/dev/ttyACM<N>` vì số ACM có thể đổi sau
rút/cắm. Client OTA/VDA không đổi cổng vật lý: luôn dùng PTY tương ứng.

WebUI vận hành bằng form, không hiển thị/trực tiếp sửa YAML. Mỗi thao tác **Lưu &
áp dụng**, thêm/sửa/xóa/bật/tắt module đều validate YAML nội bộ, tạo backup và
restart `gatewayd`. WebUI từ chối áp dụng trong lúc otad đang OTA; xem
[14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md). Không restart gateway đang thực hiện
OTA nếu không có quy trình recovery đã xác nhận.
