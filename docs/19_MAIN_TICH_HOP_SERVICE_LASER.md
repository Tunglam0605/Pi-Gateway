# Bổ sung Service và OTA Laser trên bộ setup Pi gốc

Nền là Pi Gateway từ NAS công ty, đã tích hợp Watch CH5 và bộ điều phối MUX hỏi–đáp. Xe dùng một firmware Main tích hợp. Kiểm tra phần cứng bằng `service-check` trong Service.

## Những phần giữ nguyên

- AGV_Controller và agvctl của công ty; giao thức chuyển mode TCP gốc.
- UART/baud, VDA CH2, OTA Main CH1, tài khoản WebUI và thư viện firmware Main.
- Engine OTA CAN trên Main: gói Pi 448 byte, double buffer 2 × 3584 byte, SDO 7 byte.

## Phần bổ sung

| Phần | Vai trò |
|---|---|
| CH7 `/run/b300/tty-laser-ota` | Nạp laser bằng SDO master có sẵn trong Main |
| CH8 `/run/b300/tty-service` | Điều khiển và đọc dữ liệu độc lập với CH2 |
| `tools/ota_session.py` | Một quyền OTA Main hoặc laser, lưu trạng thái phục hồi qua restart |
| `tools/laser_ota/` | Chọn tất cả node online, cố định danh sách, nạp và xác minh |
| `tools/update_integrated_pi.py` | Bổ sung trên cấu hình xe, sao lưu, cài release mới và rollback nếu kiểm chứng thất bại |

Gateway dùng metadata phiên để phân quyền. Với CH7 và CH8, Gateway gom frame từ PTY và ghép phản hồi theo định danh giao thức, rồi chuyển nguyên frame giữa Pi và Main. Lệnh bị chặn và dữ liệu còn đọng ở PTY được loại bỏ, không phát lại sau OTA. Auto OTA giữ cấu hình hiện có, tự nhường khi phiên laser đang giữ quyền. AGV_Controller không bị dừng/khởi động bởi quy trình OTA laser.

F4 lắng nghe heartbeat CANopen trên CAN2 rồi đọc API laser, cấu hình 64 vùng, Node-ID đang hoạt động và UID qua SDO. F4 chốt tối đa 10 mắt tương thích đang online cho mỗi phiên OTA. Pi lưu danh sách và UID F4 trả về vào hồ sơ phiên để phục hồi đúng đích nếu gián đoạn. Nếu F4 không chốt được danh sách hợp lệ thì phiên kết thúc trước khi ghi flash.

Node-ID phải là ID CANopen hợp lệ, duy nhất trên bus. Định vị mắt theo slot và nhóm bảo vệ khi xe vận hành vẫn do cấu hình laser của Main quyết định.

## Cài nâng cấp

Cài firmware Main hỗ trợ CH7 adapter v2 và CH8 bằng luồng OTA Main gốc trước. Hoàn tất phiên phục hồi từ bản CH7 v1 trước khi nâng cấp cả hai phía. Đặt xe trong cửa sổ bảo trì. Bộ cài Pi không nạp MCU.

Dùng cùng lệnh cho Pi mới và Pi đã chạy bộ Gateway cũ. Chạy từ thư mục vừa giải nén, khi xe đã dừng và OTA đang rảnh:

```bash
sudo bash tools/install_pi_gateway.sh --source "$PWD" --user admin --uart /dev/serial0
```

Thay `/dev/serial0` bằng đường dẫn UART thực tế của xe. Khi nâng cấp, trình cài nhận diện bản cũ, sao lưu, cài Watch CH5, OTA laser CH7, Service CH8 và lệnh `service-check`. Nếu Controller đang chạy, trình cài tạm dừng rồi khôi phục dịch vụ. Thư viện firmware và mã đăng nhập WebUI được giữ. Tùy chọn `--upgrade-mux-router` của gói Watch rời dành cho bản Gateway trước CH7/CH8.

Có thể dùng trình nâng cấp trực tiếp để xem trước hoặc quản lý Controller thủ công.

Đọc kế hoạch, chưa thay đổi dịch vụ:

```bash
python3 tools/update_integrated_pi.py --root /opt/b300-gateway --user admin
```

Áp dụng trực tiếp sau khi đã dừng Controller:

```bash
sudo python3 tools/update_integrated_pi.py --root /opt/b300-gateway --user admin --apply
```

Chỉ trên xe từng cài các thành phần Factory thử nghiệm (như xe số 4), thêm `--retire-factory`. Tùy chọn này chuyển các unit/drop-in/profile Factory cũ vào backup; không sửa binary AGV_Controller/agvctl. Các xe đang dùng bộ setup gốc không cần tùy chọn này.

WebUI và service-check giữ đường dẫn gọi quen thuộc. Bản gốc trước nâng cấp, systemd và launcher nằm trong thư mục backup được trình cài in ra. Lỗi kiểm chứng cài đặt sẽ tự rollback. Không trộn file vào thư mục release cũ.

## OTA laser

Trong **Quản lý firmware → Firmware laser CANopen**, tải tệp APP2 BIN lên Pi rồi chọn **Chuyển vào firmware chờ OTA**. Bấm **OTA laser online** tại Tổng quan để nạp bản đang chờ. Pi tạm chặn gửi VDA, Watch và Service trong phiên và mở lại chỉ sau xác minh, phản hồi CLOSE và xác nhận cổng đã đóng.

Thư viện laser nằm trong `~/B300_OTA/laser-canopen-ota/`, gồm `uploads/` (file đã tải lên), `firmware/` (một bản chờ nạp) và `backup/` (bản được thay thế hoặc đã nạp thành công). File `firmware.app.bin` từ bản Pi cũ vẫn được dùng nếu thư mục chờ chưa có bản khác. Nút **Phục hồi phiên dang dở** xuất hiện trong mục firmware laser khi có phiên cần phục hồi.

CLI tương đương:

```bash
python3 /opt/b300-gateway/tools/laser_ota/laser_ota.py \
  --image /home/admin/B300_OTA/laser-canopen-ota/firmware/laser.app.bin --flash
```

Bỏ `--flash` chỉ kiểm tra file, không truy cập UART/CAN. Không có `--nodes`: phiên mới luôn lấy tất cả node online. Node mất kết nối giữa phiên vẫn thuộc danh sách, không bị bỏ qua để báo thành công.

Phiên nạp dở giữ nguyên journal và quyền phục hồi. Dùng đúng firmware cũ và thêm `--recover-incomplete --flash`; danh sách phục hồi là toàn bộ node đã chọn trong journal, gồm cả mạch đang ở bootloader. Không xóa marker để mở lại VDA.

## Giới hạn nghiệm thu

Main hiện tại đã thử thực tế 10 laser, ảnh Optical50 114064 byte/node, 173,16 giây. Đây là bằng chứng cho engine Main đang giữ nguyên. Bộ điều phối Pi và bộ setup sạch mới phải nghiệm thu riêng với Controller còn chạy, hai yêu cầu OTA cạnh tranh và mất kết nối/restart; không suy ra chúng đã đạt chỉ từ lượt thử engine đó.

### Kiểm tra phần cứng qua CH8

Chạy `service-check` trên Pi qua SSH. Giao diện hiển thị Check All liên tục và các mục kiểm tra riêng. Main cần firmware hỗ trợ CH8 tương ứng.
