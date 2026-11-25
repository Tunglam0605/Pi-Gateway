# Setup hàng loạt Raspberry Pi B300

## Mục tiêu

Từ máy Windows, triển khai cùng gateway, OTA daemon và WebUI lên một Pi mới bằng
một lệnh. Bộ cài tạo mật khẩu WebUI riêng cho mỗi Pi mới. Mỗi Pi phải dùng
đúng UART ổn định `/dev/serial/by-id/...` hoặc `/dev/serial0` đã xác minh.

Phạm vi hỗ trợ của bộ cài này:

- Raspberry Pi Zero 2 W, Compute Module 4 và các Raspberry Pi mới hơn.
- Raspberry Pi OS Bookworm hoặc Trixie, kiến trúc `armv7l` hoặc `aarch64`.
- Python 3.9 trở lên; package được lấy từ repository Debian của hệ điều hành.

Raspberry Pi Zero W đời đầu (`armv6`) và hệ điều hành trước Bookworm không nằm
trong phạm vi hỗ trợ. Installer sẽ dừng trước khi thay service nếu phát hiện sai
hệ điều hành hoặc kiến trúc.

## Chuẩn bị cho mỗi Pi

1. Cài Raspberry Pi OS, kết nối mạng và bật SSH.
2. Tạo user `admin` có quyền `sudo`; kết nối UART tới STM32.
3. Chọn đúng một đường dẫn UART ổn định theo profile phần cứng:

```bash
ls -l /dev/serial/by-id/
ls -l /dev/serial0
```

- EdgeBox USB-RS485: dùng đúng `/dev/serial/by-id/<thiết-bị-đã-xác-minh>`.
- Pi `B300-3-01` dùng UART tích hợp đã quan sát runtime:
  `/dev/serial0 -> /dev/ttyAMA0`. Mapping từ GPIO14/GPIO15 tới connector board
  V2 vẫn là `FIRMWARE_ONLY` vì chưa có schematic V2 được phê duyệt.
- Không dùng `/dev/ttyUSB*` hoặc `/dev/ttyACM*`; installer cố ý từ chối các tên
  kernel động này.

## Một lệnh từ Windows

Mở PowerShell tại thư mục `software/raspberry-pi-gateway` và chạy:

```powershell
.\tools\deploy_b300_pi.ps1 -PiHost 192.168.1.150 -User admin -UartPort "/dev/serial/by-id/usb-1a86_USB_Dual_Serial_<SERIAL>-if00"
```

Với Pi `B300-3-01` dùng UART tích hợp:

```powershell
.\tools\deploy_b300_pi.ps1 -PiHost 10.1.200.31 -User admin -UartPort "/dev/serial0"
```

Nhập mật khẩu SSH/sudo của Pi khi được hỏi. Bộ cài tạo token WebUI ngẫu nhiên
khi cài mới và giữ token hiện có khi cài lại. Mật khẩu SSH không thay đổi.
File cấu hình WebUI cũ được sao lưu tại `/etc/b300/webui.env.bak.<thời-gian>`.

## Đóng gói để copy sang nhiều Pi

Trên Windows cần Python 3.9 trở lên (lệnh `python`), OpenSSH và PowerShell.
Mở PowerShell tại thư mục `software/raspberry-pi-gateway`:

```powershell
.\tools\package_b300_pi.ps1 -OutputPath "$env:USERPROFILE\Downloads\B300-Pi-Gateway.tar.gz"
```

Gửi file `.tar.gz` và `.sha256` đi cùng nhau. Gói chứa gateway, OTA daemon,
WebUI, systemd, công cụ cài và tài liệu. Không chứa firmware STM32, dữ liệu
runtime, bản sao file `(1)`/`(2)`, test hay thông tin SSH của máy đóng gói.

Copy hai file vào thư mục home của Pi. Tại thư mục home đó chạy:

```bash
sha256sum -c B300-Pi-Gateway.tar.gz.sha256
mkdir -p ~/B300-Pi-Gateway
tar -xzf B300-Pi-Gateway.tar.gz -C ~/B300-Pi-Gateway
cd ~/B300-Pi-Gateway
sudo bash tools/install_pi_gateway.sh --source "$PWD" --user admin --uart /dev/serial0
```

Với USB-UART, thay `/dev/serial0` bằng đường dẫn `/dev/serial/by-id/...` của
chính Pi đó. Cài lần đầu cần mạng để tải gói Debian nếu chưa có dependency.
Với UART GPIO, dùng `sudo raspi-config`: tắt serial login shell, bật serial
hardware rồi reboot trước khi cài. Bộ cài không tự sửa cấu hình boot của Pi.

Controller phải dùng `/run/b300/tty-vda`, baud `230400`; bộ cài không tự sửa
source/cấu hình riêng của controller. Nạp bootloader/application tương thích
MUX lên STM32 và đưa HEX cần OTA vào thư mục firmware trước khi thử OTA.

## Sau cài đặt

```bash
systemctl is-active gatewayd otad b300-webui
ls -l /run/b300/tty-ota /run/b300/tty-vda /run/b300/otad.sock
```

Mở `http://<IP-Pi>:8080/` và đăng nhập bằng token của Pi. Có thể xem lại
bằng `sudo b300-webui-token show`. Sau đó nạp firmware HEX phù hợp vào
`/home/admin/B300_OTA/firmware/` và kiểm tra `INFO` trước OTA.

## Xem hoặc đổi token WebUI

```bash
sudo b300-webui-token show
sudo b300-webui-token set
```

## Lưu ý

- Script không tự chọn UART khi có nhiều thiết bị; sai cổng sẽ dừng cài đặt.
- Khi package bắt buộc đã đủ, script bỏ qua `apt update`; trên Pi Zero 2 W việc
  cài lại vì vậy không bị chậm bởi thao tác mạng không cần thiết.
- Script chờ có giới hạn cho service, PTY, control socket và cổng WebUI. Nếu hết
  thời gian, script in trạng thái systemd liên quan rồi thoát lỗi.
- Cài đặt sẽ thay code ở `InstallRoot` (mặc định `/opt/b300-gateway`) và thay ba unit service B300.
- Không triển khai/cập nhật khi Pi đang OTA.
- Kiểm tra installer và unit test trên máy phát triển không thay thế regression
  restart/reconnect, soak và OTA thật trên Pi Zero 2 W/CM4 với STM32.
