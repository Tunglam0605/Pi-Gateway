# Bổ sung Service và OTA Laser trên bộ setup Pi gốc

Nền là Pi Gateway từ NAS công ty, đã tích hợp Watch CH5 và bộ điều phối MUX hỏi–đáp. Xe dùng một firmware Main tích hợp. Kiểm tra phần cứng bằng `agvctl2` trong Service.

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

Thay `/dev/serial0` bằng đường dẫn UART thực tế của xe. Khi nâng cấp, trình cài nhận diện bản cũ, sao lưu, cài Watch CH5, OTA laser CH7, Service CH8 và lệnh `agvctl2`. Nếu Controller đang chạy, trình cài tạm dừng rồi khôi phục dịch vụ. Thư viện firmware và mã đăng nhập WebUI được giữ. Tùy chọn `--upgrade-mux-router` của gói Watch rời dành cho bản Gateway trước CH7/CH8.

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

WebUI và agvctl2 giữ đường dẫn gọi quen thuộc. Bản gốc trước nâng cấp, systemd và launcher nằm trong thư mục backup được trình cài in ra. Lỗi kiểm chứng cài đặt sẽ tự rollback. Không trộn file vào thư mục release cũ.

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

### Kiểm tra thủ công B300 qua CH8 độc lập

Dùng cặp Main F407 và agvctl2 hỗ trợ loại 0x1A, mở phiên 01 00 04. Chỉ thử trên bệ phù hợp. Chưa nghiệm thu phần cứng.

- Pi có Gateway đang chạy và /run/b300/tty-service dùng `python3 agvctl2.pyz` hoặc `agvctl2` nếu đã cài đúng bản.
- PC nối cổng vật lý riêng khi đã tách Pi khỏi UART Main. Kiểm tra đúng chuẩn điện của cổng, dùng 230400 8N1. Cài pyserial cho Python 3, Windows cần thêm windows-curses. Chạy `python3 agvctl2.pyz --serial /dev/ttyUSB0` trên Linux hoặc `py agvctl2.pyz --serial COM5` trên Windows. Thay tên cổng theo máy. Không mở UART đang do Gateway sử dụng.
- Main phải ở STOP, không nâng hạ hoặc chờ nâng hạ, CH2 chưa giữ Service. Mở ứng dụng sẽ yêu cầu Service bằng CH8. Dùng một công cụ tại một thời điểm. Chọn trang 1–8, gõ lệnh rồi Enter. Esc xóa dòng, Q nhả phiên. Không lưu biên bản.

| Phím | Trang | Thao tác |
|---|---|---|
| 1 | Main | Theo dõi nút, driver, IMU, SD, phiên bản |
| 2 | Bánh | Chọn tốc độ bằng `speed N` với N từ 1 đến 255 rồi dùng mũi tên. Space gửi dừng. M lấy mốc xung |
| 3 | Nâng | U nâng, J hạ theo hành trình gốc. Quan sát công tắc và cảm biến hàng |
| 4 | Laser | `groups 63` bật cả 6 nhóm, `groups 0` tắt, `roi 1 6 2 5` chọn hàng 1–6, cột 2–5, `reset` khôi phục |
| 5 | QR | Theo dõi mã, X, Y, góc |
| 6 | Pin và sạc | V6 có thêm lệnh O5/O7 với xác nhận trên màn hình |
| 7 | Đèn | `both 2` đỏ hai bên, `left 0` tắt trái, `head 1` bật đèn đầu, `tail 0` tắt đèn đuôi |
| 8 | Loa | `track 1` phát bài 1, `track 0` dừng, `volume 30` đặt mức 30. Giá trị 255 trả đầu ra về mặc định |

CANopen dùng Node-ID online trên trang 4. Ví dụ `eye 51 1` bật, `eye 51 0` tắt, `locate 51 5` nháy 5 giây. Lệnh nhóm thay thế lựa chọn riêng. Cột yêu cầu thể hiện lệnh đích. Kiểm tra thêm cờ cấu hình và phản hồi thực tế.

Main giữ logic RUN, STOP, E-STOP. Điều khiển bánh chỉ khi RUN, mỗi lệnh CH8 có hiệu lực tối đa 300 ms theo bộ đếm Main. Kiểm tra riêng mất kết nối trên bệ trước khi vận hành. Quay dùng vận tốc gốc. Lệnh nâng hạ chỉ gửi lúc STOP, Q không hủy hành trình nâng hạ. O5 có thể cấp điện tiếp điểm và O7 có thể cắt nguồn xe ngay khi kích hoạt. Lệnh vào queue chưa xác nhận thao tác vật lý.
