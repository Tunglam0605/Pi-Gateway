# 14. Gateway WebUI

`webui.py` là giao diện vận hành duy nhất chạy trên Raspberry Pi. Nó dùng
chung validator/backend cấu hình và otad control socket; không mở UART,
`tty-ota` hay `tty-vda`, không gửi frame OTA/VDA. Gatewayd và otad vẫn giữ
đúng trách nhiệm hiện tại.

## Chạy thử cục bộ

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
export B300_WEBUI_TOKEN='YOUR_UNIQUE_WEBUI_TOKEN'
python3 webui.py
```

Mặc định chỉ listen tại `127.0.0.1:8080`; do đó không bị lộ ra LAN. Có thể SSH
tunnel từ Windows:

```powershell
ssh -L 8080:127.0.0.1:8080 admin@b300-o-edgebox.local
```

Sau đó mở `http://127.0.0.1:8080`, nhập mã truy cập tại trang đăng nhập riêng
và thao tác WebUI. Mã không được lưu trong `localStorage` hoặc `sessionStorage`;
sau khi xác thực, trình duyệt chỉ giữ cookie phiên `HttpOnly`, `SameSite=Strict`.

## Publish nội bộ qua mDNS

Sau khi mDNS đã hoạt động và chỉ trong mạng nội bộ tin cậy, đặt bind LAN:

```bash
sudo install -d -m 0750 /etc/b300
sudo nano /etc/b300/webui.env
```

Nội dung tối thiểu:

```ini
B300_WEBUI_TOKEN=1
B300_WEBUI_BIND=0.0.0.0
B300_WEBUI_PORT=8080
B300_WEBUI_SESSION_SECONDS=1800
```

Khi service active, địa chỉ dự kiến là:

```text
http://b300-o-edgebox.local:8080
```

Không port-forward API này ra Internet. Cấu hình triển khai hiện dùng token mặc
định `1`; nếu WebUI được truy cập ngoài mạng nội bộ tin cậy, đổi
`B300_WEBUI_TOKEN` sang chuỗi riêng trước khi khởi động service.

Trên Pi, dùng lệnh sau để xem hoặc đổi token. Lệnh `set` hỏi token mới hai lần,
tạo backup `/etc/b300/webui.env.bak.<timestamp>` và chỉ restart WebUI:

```bash
sudo b300-webui-token show
sudo b300-webui-token set
```

## Đăng nhập và an toàn phiên

WebUI luôn trả về **trang đăng nhập riêng** khi chưa có phiên hợp lệ. Sau khi
nhập mã truy cập đúng, server tạo phiên có thời hạn (mặc định 30 phút) và đặt
cookie `HttpOnly; SameSite=Strict`. Token gốc không được gửi theo các API sau
đăng nhập và không xuất hiện trong Storage khi mở F12.

- Sai tối đa 5 lần từ một IP trong 5 phút; lần thứ 6 bị tạm chặn.
- Nút **Đăng xuất** hủy cookie và hủy phiên trên server.
- Có thể đặt `B300_WEBUI_SESSION_SECONDS` (ít nhất 60 giây).
- Nếu dùng HTTPS qua reverse proxy, đặt thêm `B300_WEBUI_COOKIE_SECURE=1` để
  browser chỉ gửi cookie qua HTTPS.

`0.0.0.0:8080` vẫn là HTTP thường. Cookie `HttpOnly` không thay thế HTTPS:
trên mạng LAN không tin cậy, dùng SSH tunnel hoặc reverse proxy HTTPS và
firewall giới hạn máy được phép truy cập.

## Cài service

```bash
cd /home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway
sudo cp systemd/b300-webui.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now b300-webui
systemctl status b300-webui --no-pager
journalctl -u b300-webui -n 50 --no-pager
```

Service chạy user `admin`, không tự chạy root. Vì vậy Save hoạt động nếu source
directory ghi được; Apply/restart gatewayd chỉ hoạt động khi `sudo -n
systemctl restart gatewayd` đã được cấp quyền hẹp ngoài service. Nếu chưa có
quyền, WebUI báo lỗi rõ ràng và không nói sai rằng gateway đã restart.

## Chọn cổng vật lý trong WebUI

WebUI chỉ hỗ trợ **lựa chọn cấu hình**; sau Apply, chỉ `gatewayd` mở cổng vật
lý. Trên EdgeBox đang kiểm chứng, bộ lọc có quy ước:

| Kiểu dây | Danh sách hiển thị | Ghi chú |
|---|---|---|
| RS485 qua UART | Toàn bộ cổng ACM; cổng RS485 đã test đứng đầu | Mục đầu hiển thị số ACM hiện tại và khi chọn sẽ lưu `/dev/serial/by-id/usb-1a86_USB_Dual_Serial_5AFA019614-if00`, không dùng số ACM cố định. |
| UART TTL / RS232 | Các `/dev/ttyACM*` còn lại | Cần test đúng connector trước khi Apply. |
| USB-UART | Các `/dev/ttyUSB*` | Có thể gồm modem 4G; chỉ chọn adapter đã xác nhận. |

Khi chọn RS485, WebUI vẫn cho phép thử mọi connector ACM; cổng đã kiểm chứng
được ưu tiên đứng đầu. Nếu giữ lựa chọn đề xuất, WebUI tự điền symlink `by-id`
vào trường đường dẫn kỹ thuật. Nếu reboot làm `ttyACM0` đổi số, không cần sửa
YAML khi symlink này vẫn tồn tại.
Sau mỗi thay đổi cổng: **Kiểm tra → Lưu → Áp dụng** khi OTA đang idle, rồi đọc
STM32 INFO để xác nhận giao tiếp.

## Vận hành bằng form

WebUI gồm **Tổng quan**, **Quản lý OTA**, **Cấu hình Gateway** và **Module
client**. YAML vẫn là file nội bộ của gateway để validator, atomic backup và
rollback sử dụng, nhưng không có tab sửa YAML cho người vận hành.

- Nút **Lưu & áp dụng** tại Cấu hình Gateway kiểm tra cấu hình, tạo backup rồi
  restart `gatewayd`.
- Tạo, sửa, xóa, bật hoặc tắt module đều có xác nhận và áp dụng/restart ngay.
- Chỉ MUX ID 1/OTA là protected. ID 0 và 255 không cấp được; các ID 2..254 còn
  lại chỉ bị từ chối khi đang trùng với một channel thực tế.
- Khi sửa module, tên kỹ thuật module được giữ nguyên; có thể sửa nhãn, PTY,
  MUX ID, priority và chính sách chặn OTA.

Nếu `otad` đang OTA, backend từ chối thao tác áp dụng để không cắt ngang UART
hoặc làm mất PTY trong phiên cập nhật.

## Quản lý thư viện OTA

Tab **Quản lý OTA** chỉ quản lý file package, không mở UART và không tự khởi
động OTA. Nó hiển thị ba vùng dưới `B300_OTA_HOME` (mặc định
`/home/admin/B300_OTA`):

| Vùng | Đường dẫn | Ý nghĩa |
|---|---|---|
| Firmware tải lên thủ công | `uploads/<board>/<version>/` | Package được trình duyệt tải lên và đã qua kiểm tra nghiêm ngặt; chưa được `otad` chọn. |
| Firmware chờ OTA | `firmware/` | Package `.hex`, `.ihx` hoặc `.bin` mà `otad` sẽ xét khi STM32 gửi `OTACHECK`. |
| Backup OTA thành công | `backup/` | Các package đã được `otad` sao lưu theo board/version. |

Upload dùng body nhị phân, giới hạn 2 MiB và chỉ nhận tên file basename có đuôi
`.hex`, `.ihx` hoặc `.bin`. WebUI ghi vào file tạm, parse Intel HEX/BIN, yêu cầu
`TLAMANIFEST` hợp lệ với `ROLE=APP`, `BASE=0x08010000`, board/version an toàn và
image không vượt `0x08010000..0x0807FFFF`; file lỗi không được công bố trong
`uploads/`. Parser chặn từng record HEX ngoài vùng Application trước khi tạo
image đặc; OTA root, thư mục cha và file symbolic link đều bị từ chối.

Mỗi upload hợp lệ có nút **Chuyển vào firmware chờ OTA**. Chỉ khi `otad=IDLE`,
WebUI giữ khóa liên tiến trình `B300_OTA_HOME/.firmware-library.lock`, lấy lease
ngắn từ `otad`, xác minh lại file, chuyển package đang chờ vào
`backup/<board>/<version>/` rồi chuyển upload vào `firmware/`. Trong giao dịch,
`otad` không đọc `OTACHECK`, không chọn/quét firmware và status trả snapshot gần
nhất. Khóa kernel vẫn còn hiệu lực nếu `otad` bị restart giữa giao dịch. Nếu bước chuyển upload
lỗi, WebUI thử khôi phục package chờ cũ; nếu chính rollback cũng lỗi, API báo rõ
cả đường dẫn backup và đường dẫn cần phục hồi thủ công. Thao tác này không gọi
`request-update` và không bắt đầu OTA.

Mỗi file backup có nút **Đổi vào firmware chờ OTA**. Nếu `firmware/` đang có
một package, thao tác là một hoán đổi nguyên tử theo thứ tự an toàn: backup
được chuyển tạm, package chờ OTA được đưa vào đúng vị trí backup vừa chọn,
sau đó backup được đưa vào `firmware/`. Nếu `firmware/` trống, backup chỉ được
chuyển vào đó. Không có file nào bị xoá.

Mỗi file backup cũng có nút **Xóa backup**. WebUI yêu cầu xác nhận, chỉ nhận
đường dẫn tương đối nằm dưới `backup/` và chỉ xóa file `.hex`, `.ihx` hoặc
`.bin` đã chọn. Firmware trong `firmware/` không có nút xóa. File backup đã
xóa không thể khôi phục từ WebUI.

WebUI từ chối hoán đổi khi `otad` đang ở `PRECHECK`, `BOOTLOADER`, `TRANSFER`
hoặc `APP_CHECK`, khi không đọc được trạng thái `otad`, hoặc khi `firmware/`
có hơn một image hợp lệ. Hãy xử lý thủ công tình trạng nhiều file trước rồi
mới đổi package.

Thiết lập quyền hẹp một lần trên Pi (chỉ restart/kiểm tra `gatewayd`, không cấp
root chung cho WebUI):

```bash
sudo install -m 0440 /dev/stdin /etc/sudoers.d/b300-webui-gatewayd <<'EOF'
admin ALL=(root) NOPASSWD: /usr/bin/systemctl restart gatewayd, /usr/bin/systemctl is-active gatewayd
EOF
sudo visudo -cf /etc/sudoers.d/b300-webui-gatewayd
```

## API

Mọi `/api/*` nghiệp vụ cần cookie phiên sau khi đăng nhập. Endpoint duy nhất
không cần phiên là `POST /api/auth/login`, chỉ nhận mã truy cập để tạo cookie.

| API | Chức năng |
|---|---|
| `POST /api/auth/login` | tạo phiên đăng nhập từ mã truy cập |
| `POST /api/auth/logout` | hủy phiên hiện tại |
| `GET /api/status` | trạng thái gatewayd, otad, PTY dự kiến |
| `GET /api/config` | candidate configuration đã normalize |
| `GET /api/serial-ports` | danh sách cổng ACM/USB và symlink ổn định phát hiện được |
| `POST /api/config/validate` | kiểm tra candidate |
| `POST /api/config/diff` | preview diff |
| `POST /api/config/save` | atomic save + backup |
| `POST /api/config/apply` | save + restart gatewayd khi OTA idle |
| `POST /api/config/rollback` | khôi phục file backup gần nhất, không tự restart |
| `GET /api/ota/status` | trạng thái recovery OTA hiện tại của `otad` |
| `GET /api/ota/notifications` | đọc tối đa 100 sự kiện OTA đã lưu bền từ `otad` |
| `POST /api/ota/info` | yêu cầu `otad` đọc lại thông tin STM32 |
| `POST /api/ota/request-update` | yêu cầu Application dừng an toàn, vào Bootloader và chờ `OTACHECK`; dùng được khi automatic tắt, không gửi OTA trực tiếp khi STM32 đang ở App |
| `POST /api/ota/auto-ota` | bật/tắt automatic OTA khi `otad=IDLE`; body: `{ "enabled": true|false }` |
| `GET /api/ota-library` | liệt kê upload đã xác minh, firmware chờ OTA và các backup đã có |
| `POST /api/ota-library/upload?filename=<name>` | tải body `application/octet-stream` tối đa 2 MiB, xác minh nghiêm ngặt rồi lưu dưới `uploads/` |
| `POST /api/ota-library/promote` | chuyển upload đã chọn vào firmware chờ OTA khi `otad=IDLE`; body: `{ "upload_path": "..." }` |
| `POST /api/ota-library/swap` | hoán đổi backup đã chọn với firmware chờ OTA; body: `{ "backup_path": "..." }` |
| `POST /api/ota-library/delete` | xóa backup đã chọn khi OTA idle; body: `{ "backup_path": "..." }` |

WebUI chặn Apply/Rollback khi otad ở PRECHECK, BOOTLOADER, TRANSFER hoặc
APP_CHECK. Sau Apply thành công vẫn cần hardware regression OTA/VDA riêng.

Trang tổng quan hiển thị trạng thái OTA gần nhất, lỗi từ `last_result` và
`last_otacheck_at`. Trạng thái `WAIT_OTACHECK` thể hiện daemon đang chờ yêu cầu
từ STM32, chưa truyền lại phiên OTA. Nút OTA thủ công bị khóa trong các pha
upload hoặc khi target không phải App; công tắc automatic chỉ đổi khi IDLE.

Thông báo OTA tự động/thủ công được ghi bởi `otad` trong
`B300_OTA_HOME/notifications/`; WebUI hiển thị lại các thông báo này trong tab
**Thông báo**. Lịch sử tối đa 512 MiB và tự xóa segment cũ nhất trước.
