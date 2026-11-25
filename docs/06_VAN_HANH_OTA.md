# 06. Vận hành OTA bằng WebUI

Tài liệu này dành cho người vận hành. Khi dùng bình thường, không chạy trực tiếp
`otad.py` hoặc mở `/dev/ttyACM*`.

```text
gatewayd.service  -> chạy nền, giữ UART vật lý và tạo PTY
otad.service      -> chạy nền, giữ /run/b300/tty-ota và tự recovery OTA
b300-webui.service -> chạy nền, cung cấp trang quản trị WebUI
```

WebUI không mở UART hoặc PTY. WebUI gửi lệnh điều khiển nội bộ cho `otad`; vì vậy
mở hoặc đóng trình duyệt không làm dừng phiên OTA đang chạy.

## 1. Kiểm tra hai daemon

Trên Raspberry Pi:

```bash
systemctl is-active gatewayd
systemctl is-active otad
ls -l /run/b300/tty-ota /run/b300/otad.sock
```

Kết quả đúng là hai dòng `active`, có symlink `tty-ota` và socket `otad.sock`.
Nếu không đúng, xử lý theo [07_CAI_DAT_VA_VAN_HANH_PI.md](07_CAI_DAT_VA_VAN_HANH_PI.md)
trước khi OTA.

## 2. Chuẩn bị firmware

Có hai cách chuẩn bị file `.hex`, `.ihx` hoặc `.bin`:

1. Chép trực tiếp vào folder mặc định:

```text
/home/admin/B300_OTA/firmware/
```

2. Trong tab **Quản lý OTA**, chọn file tại vùng **Firmware tải lên thủ công**
   rồi nhấn **Tải lên Pi**. File phải nhỏ hơn hoặc bằng 2 MiB và chỉ được lưu
   dưới `uploads/<board>/<version>/` sau khi WebUI xác minh manifest `ROLE=APP`,
   `BASE=0x08010000` và từng record HEX nằm trong vùng
   `0x08010000..0x0807FFFF`. WebUI từ chối đường dẫn hoặc thư mục symbolic link.

File trong `uploads/` chưa phải firmware chờ OTA. Khi `otad` báo `IDLE`, nhấn
**Chuyển vào firmware chờ OTA**. WebUI xác minh lại package, chuyển firmware
đang chờ trước đó vào `backup/<board>/<version>/`, rồi chuyển file đã chọn vào
`firmware/`. Trong giao dịch này, WebUI giữ khóa liên tiến trình
`B300_OTA_HOME/.firmware-library.lock` và đồng thời lấy lease ngắn từ `otad`.
`otad` tạm không nhận `OTACHECK`; tiến trình `otad` mới sau một lần restart cũng
phải chờ khóa hệ điều hành, vì vậy OTA không thể bắt đầu giữa hai lần di chuyển file.
Thao tác này không tự yêu cầu STM32 OTA.

`otad` không tự xóa firmware cũ. Khi có nhiều file, nó chỉ chọn package phù hợp
board và ưu tiên tuyệt đối file có thời gian lưu mới nhất. Version Application đang
chạy và version trong `OTACHECK` không được dùng để loại firmware: cùng version,
thấp hơn hoặc cao hơn đều được nạp nếu đó là file mới nhất của board.

## 3. Mở WebUI

Từ máy cùng mạng, mở địa chỉ đã cấu hình, mặc định là:

```text
http://b300-o-edgebox.local:8080/
```

Điền token `B300_WEBUI_TOKEN`. Xem [14_WEBUI_GATEWAY.md](14_WEBUI_GATEWAY.md)
để biết cách đặt token, đổi port và chạy service WebUI.

Trong WebUI:

1. Nhấn **Refresh** để xem trạng thái gateway, otad và STM32.
2. Nếu dùng upload thủ công, tải file lên và chuyển package đã xác minh vào
   **Firmware chờ OTA**.
3. Nhấn **Read STM32 INFO** nếu cần đọc lại board/mode/version.
4. Kiểm tra package firmware được chọn, đúng board và version mong muốn.
5. Nhấn **Yêu cầu STM32 kiểm tra & OTA**, rồi xác nhận trên giao diện.
6. Chỉ coi là thành công sau khi otad báo `COMPLETE`, STM32 vào `APP` và version
   Application đúng với package.

Không tắt nguồn robot, restart `gatewayd`/`otad`, hay đổi `gateway.yaml` trong lúc
OTA đang chạy.

## 4. Recovery tự động

Nếu Application không hợp lệ hoặc một phiên OTA lỗi sau khi bootloader đã xóa App,
bootloader gửi `OTACHECK` mỗi giây. `otad` đang chạy nền tự chọn firmware hợp lệ
mới lưu nhất cho đúng board và bắt đầu recovery, không so sánh version. WebUI chỉ
hiển thị tiến trình; không cần nhấn phím hay mở một cổng serial khác.

Trong lúc OTA, gateway kích hoạt OTA mode: VDA TX bị chặn, còn frame đang ghi được
hoàn tất trước khi chọn OTA frame tiếp theo. OTA mode chỉ nhả sau `START.OK` rồi
`INFO.OK.APP`.

Nếu không có firmware hợp lệ, `otad` tiếp tục chờ `OTACHECK`; hãy chép package đúng
vào folder firmware và xem lại trạng thái trên WebUI.

## 5. Khi có lỗi

Thu thập trạng thái, không mở UART vật lý để thử song song:

```bash
sudo systemctl status gatewayd otad b300-webui --no-pager
journalctl -u gatewayd -u otad -u b300-webui --since "-10 min" --no-pager
ls -l /run/b300/tty-ota /run/b300/otad.sock
```

Chỉ dùng `tools/uart.py` cho chẩn đoán kỹ thuật có kiểm soát. Tool này mở
`/run/b300/tty-ota`, vì vậy **giữ `gatewayd` chạy** để PTY còn tồn tại và dừng
`otad` trước để nhả quyền sở hữu PTY:

```bash
sudo systemctl stop otad
python3 tools/uart.py --port /run/b300/tty-ota --info
sudo systemctl start otad
```

Không dùng cách này cho vận hành OTA thường ngày và không mở UART vật lý
`/dev/tty*` trực tiếp khi `gatewayd` đang chạy.

## 6. Chế độ OTA tự động và lịch sử

Trong WebUI, công tắc **OTA tự động** chỉ đổi được khi `otad=IDLE` và trạng
thái được giữ lại sau reboot. Khi tắt, `otad` vẫn giữ `tty-ota` nhưng bỏ qua
`OTACHECK` tự động. Nút yêu cầu OTA thủ công vẫn dùng được khi STM32 ở App
và không đang upload; daemon vẫn chờ `UPDCHECK.OK -> OTACHECK` trước khi truyền.
Dùng chế độ tắt tự động trước khi nạp bằng ST-Link và không bấm OTA thủ công.

WebUI hiển thị lỗi gần nhất và thời điểm OTACHECK ngay cả khi không có thanh
tiến độ. Sau lỗi upload, daemon chờ OTACHECK mới thay vì tự gửi lại phiên cũ.

Lịch sử OTA được lưu tại `/home/admin/B300_OTA/notifications/` dưới dạng JSONL.
Nó phân biệt `AUTO`, `MANUAL` và `SYSTEM`, bao gồm thay đổi công tắc, bắt đầu,
hoàn tất, lỗi, recovery và `OTACHECK` bị bỏ qua. Tổng dung lượng được giới hạn
0.5 GiB; khi cần chỗ trống, file lịch sử cũ nhất được xóa trước.

Khi chuyển một upload vào `firmware/`, WebUI chỉ bỏ qua backup cũ nếu đã có một
backup trùng cả `BOARD`, `VER` và `CRC32`; cùng board/version nhưng CRC32 khác
vẫn được backup như một image khác.
