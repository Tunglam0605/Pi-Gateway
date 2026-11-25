# 07. Cài đặt và vận hành trên Raspberry Pi

## 0. Kết nối SSH từ máy phát triển

Tên mDNS chuẩn của thiết bị là `b300-o-edgebox.local`. Trên laptop Windows, luôn
dùng tên này để không phụ thuộc IP do router cấp:

```powershell
ssh admin@b300-o-edgebox.local
```

Nếu không kết nối được, kiểm tra Pi còn cùng mạng và trên Pi chạy `ip addr` để xem
IP Wi-Fi hiện tại. IP chỉ là phương án dự phòng; không sửa tài liệu/service theo IP.

## 1. Cài đặt

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
sudo apt update
sudo apt install -y python3-serial
python3 -c "import serial; print('pyserial=', serial.__version__)"
```

Raspberry Pi OS mới chặn `pip install` trực tiếp vào Python hệ thống theo PEP
668. Vì gateway chỉ cần `pyserial`, dùng gói `python3-serial` của hệ điều hành
thay vì thêm `--break-system-packages`.

Kiểm tra user:

```bash
id
groups
```

User chạy service cần quyền truy cập UART, thường qua group `dialout`.

## 2. Chọn cổng UART ổn định

Không dùng số động như `/dev/ttyACM0`, `/dev/ttyACM1` hoặc `/dev/ttyUSB0` trong
`gateway.yaml`. Liệt kê định danh ổn định:

```bash
ls -l /dev/serial/by-id/
```

và cấu hình đường dẫn ổn định. Với RS485 STM32 B300 đã kiểm chứng trên EdgeBox
hiện tại, dùng:

```yaml
drivers:
  stm32_uart:
    connection:
      port: /dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
```

Symlink này bám theo serial USB và interface `if00`, nên không đổi khi Linux
đánh lại số `ttyACM*` sau reboot. Xem thêm [03_CAU_HINH_GATEWAY.md](03_CAU_HINH_GATEWAY.md).

## 3. Validate trước khi cài service

```bash
python3 -m compileall -q gateway gatewayd.py tools
python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"
python3 -m unittest discover -s tests -p "test_gateway_*.py" -v
```

## 4. Chọn chế độ chạy

Gateway có hai chế độ loại trừ lẫn nhau:

| Chế độ | Dùng khi | Đặc điểm |
|---|---|---|
| Thủ công | Test, phát triển, chẩn đoán | Chạy trong terminal; `Ctrl+C` là dừng; không tự chạy sau reboot. |
| systemd | Vận hành dài hạn | Chạy nền, tự khởi động sau reboot, log qua `journalctl`. |

Không chạy lệnh `python3 gatewayd.py ...` khi `gatewayd.service` còn active:
cả hai sẽ tranh quyền tạo PTY và mở UART.

## 5. Chạy thủ công để test

```bash
# Bảo đảm service nền không giữ UART hoặc runtime directory.
sudo systemctl disable --now gatewayd
sudo install -d -o admin -g dialout -m 0770 /run/b300

cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
python3 gatewayd.py --config gateway.yaml --log-level INFO
```

Giữ terminal này mở. Dừng bằng `Ctrl+C`. `/run` là filesystem tạm; sau reboot
hoặc sau khi systemd cleanup runtime directory, chạy lại `sudo install -d ...`
trước khi chạy thủ công.

Terminal khác:

```bash
ls -l /run/b300
```

## 6. Cài systemd để chạy nền

```bash
sudo cp systemd/gatewayd.service /etc/systemd/system/gatewayd.service
sudo systemctl daemon-reload
sudo systemctl enable --now gatewayd
sudo systemctl status gatewayd
```

Service dùng:

```ini
RuntimeDirectory=b300
RuntimeDirectoryMode=0770
ReadWritePaths=/run/b300
```

Systemd tạo `/run/b300` ở mỗi lần start.

### 6.1. Cài `otad` cho OTA recovery nền

Sau khi `gatewayd` đã active, cài daemon OTA. Daemon không mở UART vật lý; nó
chỉ mở `/run/b300/tty-ota` do gateway tạo và tự kết nối lại nếu PTY/UART gián đoạn.
`otad.service` bị ràng buộc vòng đời với `gatewayd.service`: khi gateway restart và
tạo lại `/run/b300`, systemd cũng restart otad sau gateway để tạo lại
`/run/b300/otad.sock` và mở PTY mới.

```bash
sudo cp systemd/otad.service /etc/systemd/system/otad.service
sudo systemctl daemon-reload
sudo systemctl enable --now otad
systemctl status otad --no-pager
ls -l /run/b300/otad.sock
```

Điều khiển daemon:

```bash
sudo systemctl restart otad
sudo systemctl stop otad
sudo systemctl disable --now otad
journalctl -u otad -n 200 --no-pager
```

Khi `otad` active, dùng WebUI để monitor và yêu cầu OTA; WebUI không chiếm PTY.
Chỉ dừng `otad` trước khi test direct CLI recovery; xem tài liệu 11.

### 6.2. Cài `b300-webui` để quản lý bằng trình duyệt

WebUI là service thứ ba, không thay thế `gatewayd` hoặc `otad`. Tạo token trước:

```bash
sudo install -d -m 0750 /etc/b300
sudo nano /etc/b300/webui.env
```

```ini
B300_WEBUI_TOKEN=YOUR_UNIQUE_WEBUI_TOKEN
B300_WEBUI_BIND=0.0.0.0
B300_WEBUI_PORT=8080
```

```bash
sudo cp systemd/b300-webui.service /etc/systemd/system/b300-webui.service
sudo systemctl daemon-reload
sudo systemctl enable --now b300-webui
systemctl status b300-webui --no-pager
```

Khi bind LAN, mở `http://b300-o-edgebox.local:8080/`; không expose port này ra
Internet. Nếu không publish LAN, đặt bind `127.0.0.1` và dùng SSH tunnel. Chi tiết
token, API và Apply cấu hình xem [14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md).

Folder firmware mặc định là `/home/admin/B300_OTA/firmware/`. Muốn đổi nơi chứa
HEX/BIN, không sửa source: cấu hình `B300_OTA_HOME` và `ReadWritePaths` cùng lúc
theo phần 3.1 của tài liệu 11, sau đó `daemon-reload` và restart `otad`.

Quay lại chế độ thủ công:

```bash
# Dừng hẳn service và ngăn nó tự chạy sau reboot.
sudo systemctl disable --now gatewayd
```

Điều khiển service nền:

```bash
# Khởi động ngay và bật tự khởi động sau reboot.
sudo systemctl enable --now gatewayd

# Chỉ dừng tạm; reboot sau đó service sẽ chạy lại.
sudo systemctl stop gatewayd

# Dừng hẳn và bỏ tự khởi động.
sudo systemctl disable --now gatewayd

# Kiểm tra có đang chạy và có được bật tự khởi động không.
systemctl is-active gatewayd
systemctl is-enabled gatewayd
```

## 7. Log

```bash
journalctl -u gatewayd -f
journalctl -u gatewayd -n 200 --no-pager
journalctl -u gatewayd --since today
```

Log cần theo dõi:

```text
UART open/close
virtual serial ready
mode activated/released
blocked TX
traceback
restart count
```

## 8. Restart an toàn

Với schema version 2, dùng WebUI để validate, backup, save và Apply. WebUI từ
chối Apply nếu `otad` đang ở pha OTA; xem tài liệu 13. Nếu sửa YAML bằng editor,
vẫn phải validate rồi restart thủ công.

Trước restart:

- Dừng OTA đang chạy.
- Xác nhận không có mutating transaction đang giữa chừng.
- Thông báo cho service VDA.

```bash
sudo systemctl restart gatewayd
systemctl is-active gatewayd otad
ls -l /run/b300/tty-ota /run/b300/otad.sock
```

Client phải reconnect PTY sau restart. Nếu `otad.sock` không xuất hiện, kiểm tra
`journalctl -u gatewayd -u otad -n 200 --no-pager`; không dùng reset STM32 để
khắc phục lỗi control socket.

## 9. Quyền runtime

Kiểm tra:

```bash
namei -l /run/b300/tty-ota
ls -ld /run/b300
```

Không dùng `chmod 777` như giải pháp mặc định. Dùng owner/group rõ ràng.

## 10. Health check khi chạy systemd

```bash
systemctl is-active gatewayd
test -L /run/b300/tty-ota
test -L /run/b300/tty-vda
readlink -f /run/b300/tty-ota
PORT=/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00
sudo lsof "$PORT"
```

Chỉ process `gatewayd` được giữ UART thật.

## 11. Mất kết nối UART và quyền sở hữu cổng

Gateway mở UART với exclusive lock, giữ nguyên hai PTY trong lúc UART mất kết
nối và thử mở lại theo backoff tối đa 30 giây. Frame TX lỗi không được tự gửi
lại, vì gateway không thể biết STM32 đã nhận một phần command hay chưa.

Theo dõi reconnect:

```bash
journalctl -u gatewayd -f
```

Log mong đợi khi rút/cắm UART:

```text
physical UART unavailable (...); retrying in ...s
physical UART connected: stm32_uart
```

`exclusive` của pyserial là advisory lock, không thể ngăn root hoặc một chương
trình cố tình bỏ qua lock. Để chặn user `pi` mở UART thật ở mức Linux, phải
chạy gateway bằng service account riêng có group `dialout` và bỏ `pi` khỏi
group đó; đây là thay đổi quyền vận hành cần được triển khai riêng.

## 12. Backup và rollback

Trước cập nhật gateway:

```bash
git rev-parse HEAD
cp gateway.yaml gateway.yaml.backup
```

Rollback:

```bash
git switch <known-good-branch>
git reset --hard <known-good-commit>
sudo systemctl restart gatewayd
```

Không rollback firmware STM32 và gateway cùng lúc trừ khi đã xác định compatibility matrix.

## 13. Hạn chế production hiện tại

- Chưa có health metrics endpoint.
- Monitor dựa trên journal.
- PTY không chạy trên Windows.
- VDA CRC8 gateway-side chưa verify.
