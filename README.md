# B300 Pi Gateway + Watch · 2026-11-25

Gói cài đầy đủ cho Pi, gồm Gateway MUX, VDA, OTA Main, Watch CH5, OTA laser CH7 và `service-check` CH8. Gói cũng chỉnh ngưỡng RX cho PL011 tương thích.
Ví dụ cài hoặc nâng cấp từ thư mục đã giải nén, với xe dùng UART trực tiếp:

```bash
sudo bash tools/install_pi_gateway.sh --source "$PWD" --user admin --uart /dev/serial0
```

UART và RS485 dùng chung bộ điều phối hỏi–đáp MUX. Chọn đường dẫn cổng thực tế bằng `--uart`. Tuỳ chọn `--link` chỉ đổi nhãn hiển thị.
Trình cài tự nhận bản Gateway cũ. Khi xe đã dừng và OTA đang rảnh, trình cài tạm dừng Controller nếu đang chạy, nâng cấp Gateway, rồi khôi phục Controller. Cấu hình WebUI, kho firmware và các kênh hiện hữu được giữ. Dùng `--uart` để chỉ định đúng cổng của xe. [Hướng dẫn tích hợp Service và OTA laser](docs/19_MAIN_TICH_HOP_SERVICE_LASER.md)
Log `UART RX: verified` xác nhận ngưỡng RX 2 byte; `skipped` hoặc `deferred` cho biết lý do.
Xem kết quả trên Pi bằng `cat /run/b300-uart-rx.status`. Gói không chứa firmware STM32.

# B300 Raspberry Pi Gateway

`gatewayd` là bộ điều phối serial cho B300. Nó sở hữu duy nhất UART vật lý kết nối STM32, tạo các cổng serial ảo cố định và chuyển frame về đúng client theo protocol.

```text
OTA client <-> /run/b300/tty-ota --\
                                      gatewayd <-> UART cấu hình trong gateway.yaml <-> STM32
VDA client <-> /run/b300/tty-vda --/
```

## Chức năng hiện có

- UART vật lý: cấu hình trong `gateway.yaml`.
- PTY chức năng: `/run/b300/tty-ota`, `/run/b300/tty-vda`.
- Protocol riêng: `gateway/protocols/ota.py`, `gateway/protocols/vda.py`.
- TX scheduler theo priority, FIFO khi cùng priority.
- Frame đang truyền không bị preempt.
- RX chỉ được chuyển về đúng PTY.
- OTA mode tự động chặn VDA TX.
- OTA mode chỉ nhả sau `START.OK -> INFO.OK.APP`.
- Khi UART vật lý mất tạm thời, gateway giữ PTY còn sống, bỏ frame TX chưa ghi
  với cảnh báo rõ ràng và tự kết nối lại UART; client tự áp dụng timeout/recovery
  theo protocol của mình.

## Quick start

### Kết nối từ laptop Windows

Luôn ưu tiên tên Pi qua mDNS, không ghi cứng IP DHCP vào tài liệu hay script:

```powershell
ssh admin@b300-o-edgebox.local
```

IP Wi-Fi có thể đổi sau khi Pi hoặc router khởi động lại. Nếu mDNS chưa hoạt động,
đăng nhập trực tiếp trên Pi và dùng `ip addr` để lấy địa chỉ `wlan0`/`wlan1` hiện tại;
sau đó chỉ dùng IP đó như phương án tạm thời.

```bash
sudo apt install -y python3-serial
python3 -m compileall -q gateway gatewayd.py tools
python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"
python3 -m unittest discover -s tests -p "test_gateway_*.py" -v
sudo install -d -o admin -g dialout -m 0770 /run/b300
python3 gatewayd.py --config gateway.yaml --log-level INFO
```

Terminal khác:

```bash
ls -l /run/b300
export B300_WEBUI_TOKEN='YOUR_UNIQUE_WEBUI_TOKEN'
python3 webui.py
```

Vận hành dài hạn dùng thêm `otad.service`: daemon này sở hữu
`/run/b300/tty-ota`, tự xử lý `OTACHECK`; WebUI đọc trạng thái và gửi yêu cầu
thủ công qua control socket. Xem tài liệu 11 trước khi bật daemon.

## Tài liệu theo nhu cầu

| Nhu cầu | Tài liệu |
|---|---|
| Chạy lần đầu | [01_HUONG_DAN_NHANH.md](docs/01_HUONG_DAN_NHANH.md) |
| Hiểu data flow | [02_KIEN_TRUC_GATEWAY.md](docs/02_KIEN_TRUC_GATEWAY.md) |
| Sửa YAML | [03_CAU_HINH_GATEWAY.md](docs/03_CAU_HINH_GATEWAY.md) |
| Đổi client cũ sang PTY | [04_TICH_HOP_CLIENT.md](docs/04_TICH_HOP_CLIENT.md) |
| Thêm protocol mới | [05_PHAT_TRIEN_GIAO_THUC.md](docs/05_PHAT_TRIEN_GIAO_THUC.md) |
| Chạy OTA | [06_VAN_HANH_OTA.md](docs/06_VAN_HANH_OTA.md) |
| OTA chạy nền + WebUI | [11_OTA_DAEMON_NEN_VA_WEBUI.md](docs/11_OTA_DAEMON_NEN_VA_WEBUI.md) |
| Cài systemd/vận hành Pi | [07_CAI_DAT_VA_VAN_HANH_PI.md](docs/07_CAI_DAT_VA_VAN_HANH_PI.md) |
| Setup hàng loạt Pi mới | [15_SETUP_HANG_LOAT_PI.md](docs/15_SETUP_HANG_LOAT_PI.md) |
| Test | [08_KIEM_THU.md](docs/08_KIEM_THU.md) |
| Xử lý lỗi | [09_KHAC_PHUC_SU_CO.md](docs/09_KHAC_PHUC_SU_CO.md) |
| Chuẩn bị release | [10_KIEM_TRA_RELEASE.md](docs/10_KIEM_TRA_RELEASE.md) |

## Cấu hình Gateway

WebUI control plane: [14_WEBUI_GATEWAY.md](docs/14_WEBUI_GATEWAY.md).
Trên EdgeBox đang kiểm chứng, RS485 STM32 B300 dùng symlink ổn định
`/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00`, không dùng số
`ttyACM<N>` có thể đổi sau reboot. Cách kiểm tra/đổi cổng: [03_CAU_HINH_GATEWAY.md](docs/03_CAU_HINH_GATEWAY.md).

## Trạng thái

- Unit test và CI: đã có.
- PTY architecture: đã triển khai.
- OTA hardware regression với branch PTY: bắt buộc thực hiện trước khi merge.
- VDA CRC8 gateway-side: chưa verify; hiện chỉ kiểm tra marker, declared length và ETX.
