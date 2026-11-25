# 01. Hướng dẫn nhanh: chạy Gateway và OTA trên Raspberry Pi

Thực hiện lần lượt từng bước. Mọi lệnh dưới đây chạy trên Raspberry Pi qua SSH.

## Trước bước 1 — Kết nối vào Pi từ laptop

Trên Windows PowerShell, dùng tên mDNS cố định của Pi thay cho IP có thể thay đổi:

```powershell
ssh admin@b300-o-edgebox.local
```

Không dùng lại một IP cũ như `192.168.1.x` sau khi Pi đổi Wi-Fi hoặc router cấp DHCP
lại. Nếu tên `.local` không phân giải được, đăng nhập trực tiếp trên Pi, chạy
`ip addr`, lấy IP hiện tại của `wlan0` hoặc `wlan1`, rồi dùng IP đó tạm thời.

## Bước 1 — Vào đúng thư mục dự án

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
pwd
```

Kết quả phải kết thúc bằng `software/raspberry-pi-gateway`.

## Bước 2 — Kiểm tra source và dependency

```bash
sudo apt update
sudo apt install -y python3-serial
python3 -c "import serial; print('pyserial=', serial.__version__)"

python3 -m compileall -q gateway gatewayd.py tools
python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"
python3 -m unittest discover -s tests -p "test_gateway_*.py" -v
```

Chỉ tiếp tục khi test hoàn tất không có `FAILED` hoặc `ERROR`.

## Bước 3 — Chọn một cách chạy gatewayd

Không chạy đồng thời hai cách dưới đây. Cả hai cách đều tạo cùng hai PTY
`/run/b300/tty-ota` và `/run/b300/tty-vda`; khác nhau ở chỗ gateway có chạy
nền/tự khởi động hay không.

### Cách A — Chạy thủ công để test (khuyến nghị khi đang phát triển)

Gateway chỉ chạy khi Terminal 1 còn mở. Nhấn `Ctrl+C` hoặc đóng terminal là
dừng; sau khi Pi reboot, cần tạo lại `/run/b300`.

**Terminal SSH 1:**

```bash
sudo systemctl disable --now gatewayd
sudo install -d -o admin -g dialout -m 0770 /run/b300

cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
python3 gatewayd.py --config gateway.yaml --log-level DEBUG
```

Chỉ tiếp tục khi terminal này hiện:

```text
virtual serial ready: /run/b300/tty-ota -> /dev/pts/...
virtual serial ready: /run/b300/tty-vda -> /dev/pts/...
physical UART connected: stm32_uart
```

### Cách B — Chạy nền qua systemd (dùng khi vận hành lâu dài)

Gateway chạy nền và tự khởi động sau mỗi lần Pi reboot. Không cần giữ terminal
gateway mở.

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
sudo cp systemd/gatewayd.service /etc/systemd/system/gatewayd.service
sudo systemctl daemon-reload
sudo systemctl enable --now gatewayd
sleep 2
sudo systemctl status gatewayd --no-pager
ls -l /run/b300/tty-ota /run/b300/tty-vda
```

Kết quả cần có:

```text
Active: active (running)
/run/b300/tty-ota -> /dev/pts/...
/run/b300/tty-vda -> /dev/pts/...
```

Muốn quay lại chạy thủ công, chạy `sudo systemctl disable --now gatewayd` trước.

### Bước 3B — Bật OTA daemon khi vận hành dài hạn

Sau khi chạy gatewayd bằng systemd, đây là chế độ mặc định khuyến nghị. `otad`
sở hữu duy nhất PTY OTA, chờ `OTACHECK` từ STM32 và tự khôi phục OTA.

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
sudo cp systemd/otad.service /etc/systemd/system/otad.service
sudo systemctl daemon-reload
sudo systemctl enable --now otad
systemctl is-active gatewayd
systemctl is-active otad
ls -l /run/b300/tty-ota /run/b300/otad.sock
```

Không chạy `python3 otad.py` thứ hai khi `otad.service` đang active.
Chi tiết bật/tắt: [11_OTA_DAEMON_NEN_VA_WEBUI.md](11_OTA_DAEMON_NEN_VA_WEBUI.md).

### Bước 3C — Bật WebUI khi vận hành dài hạn

Tạo token một lần (khuyến nghị tối thiểu 8 ký tự), sau đó cài service. WebUI không thay thế
hai daemon: nó chỉ quản lý cấu hình và giám sát/yêu cầu OTA qua `otad`.

```bash
sudo install -d -m 0750 /etc/b300
sudo nano /etc/b300/webui.env
```

Nội dung file:

```ini
B300_WEBUI_TOKEN=<token-it-nhat-8-ky-tu>
B300_WEBUI_BIND=0.0.0.0
B300_WEBUI_PORT=8080
```

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
sudo cp systemd/b300-webui.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now b300-webui
systemctl is-active gatewayd otad b300-webui
```

Mở `http://b300-o-edgebox.local:8080/` từ máy trong mạng nội bộ. Nếu chưa muốn
publish WebUI ra LAN, đặt `B300_WEBUI_BIND=127.0.0.1` và dùng SSH tunnel theo
[14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md).

### Điều khiển gateway chạy nền

```bash
# Khởi động ngay và tự chạy lại sau reboot.
sudo systemctl enable --now gatewayd

# Dừng tạm; sau reboot service vẫn tự chạy lại vì vẫn enable.
sudo systemctl stop gatewayd

# Dừng hẳn và không tự chạy lại sau reboot.
sudo systemctl disable --now gatewayd

# Xem trạng thái hiện tại.
systemctl is-active gatewayd
systemctl is-enabled gatewayd
```

## Bước 4 — Chạy OTA tool

Mở terminal SSH thứ hai:

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
python3 webui.py
```

WebUI không mở serial. `otad.service` vẫn chạy nền, sở hữu
`/run/b300/tty-ota`; không có thành phần giao diện nào được mở PTY này.
Không để client hoặc WebUI mở trực tiếp bất kỳ `/dev/ttyACM*`, `/dev/ttyUSB*`
hay symlink UART vật lý nào khi gatewayd đang active.

## Bước 5 — Nạp firmware

1. Chép file firmware vào `/home/admin/B300_OTA/firmware/`.
2. Mở WebUI tại `http://b300-o-edgebox.local:8080/` và điền token đã cấu hình.
3. Nhấn **Read STM32 INFO**, kiểm tra board và version.
4. Nhấn **Request manual OTA** và xác nhận trên WebUI.
5. Chờ `COMPLETE` và `INFO ... APP`.

Chi tiết: [06_VAN_HANH_OTA.md](06_VAN_HANH_OTA.md).

## Bước 6 — Khi có lỗi

Nếu chạy **Cách A**, xem lỗi ngay tại Terminal 1 đang chạy `gatewayd.py`.

Nếu chạy **Cách B**, dùng log systemd:

```bash
sudo systemctl status gatewayd --no-pager
journalctl -u gatewayd -n 100 --no-pager
ls -l /run/b300
```

Xem [09_KHAC_PHUC_SU_CO.md](09_KHAC_PHUC_SU_CO.md) trước khi thử OTA lại.
