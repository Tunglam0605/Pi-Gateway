# 08. Kiểm thử

## 1. Các tầng test

```text
Static/compile
-> Config validation
-> Unit test
-> PTY integration test
-> Raspberry Pi smoke test
-> STM32 OTA/VDA regression
-> Restart/reconnect
-> Soak/stress
```

CI không thay thế hardware regression.

## 2. Lệnh chuẩn

Chạy từ thư mục `software/raspberry-pi-gateway` của repo đầy đủ. Bộ test có
source-contract cần cây `firmware/` và fixture YAML mặc định trong repo; không
dùng nguyên bộ test này với YAML đã đổi profile trong `/opt/b300-gateway`.
Test JavaScript cần Node.js trên máy phát triển/CI; runtime WebUI Python không
cần Node.js. Test PTY cần Linux/Unix và được skip trên Windows.

```bash
python3 -m compileall -q gateway gatewayd.py tools
python3 -c "from gateway.config import load_gateway_config; load_gateway_config('gateway.yaml'); print('gateway.yaml OK')"
python3 -m unittest discover -s tests -p "test_gateway_*.py" -v
```

## 3. Phạm vi unit test

### Config

- Missing UART.
- Invalid timeout.
- Runtime path không tuyệt đối.
- Duplicate PTY.
- Unknown mode.
- Legacy Unix schema bị từ chối.

### Protocol

- Complete, fragmented và concatenated frame.
- Noise/resync.
- Invalid length/suffix/ETX.
- Mixed OTA/VDA.
- Marker khác nằm trong payload.
- OTA mode actions.

### Scheduler

- Frame đang gửi không bị preempt.
- Priority chọn frame kế tiếp.
- FIFO khi cùng priority.
- Completion/error propagation.

### PTY

- Client -> gateway.
- Gateway -> client.
- Symlink lifecycle.
- Client đóng/mở lại.
- Không ghi được khi port stop.

### Router

- TX tới đúng scheduler.
- RX tới đúng PTY.
- `blocked_by` hoạt động.
- Mode activate/release.
- Unknown channel bị từ chối.

## 4. Raspberry Pi smoke test

```text
[ ] gatewayd start
[ ] tty-ota xuất hiện
[ ] tty-vda xuất hiện
[ ] symlink trỏ /dev/pts/*
[ ] OTA client mở được
[ ] VDA client mở được
[ ] gateway stop xóa symlink
[ ] restart tạo symlink mới
[ ] otad start khi PTY chưa có rồi tự nối lại
[ ] otad.sock xuất hiện và WebUI đọc được trạng thái OTAD
```

## 5. Hardware OTA regression

```text
[ ] INFO APP
[ ] HMKA chuyển bootloader
[ ] HA20/HA21 pass
[ ] Toàn bộ HA22 chunks pass
[ ] CRC32 match
[ ] START.OK
[ ] INFO.OK.APP
[ ] Version mới đúng
[ ] Gateway log không lỗi
[ ] Mất UART trong HA22: Pi timeout chunk, bootloader quay recovery OTACHECK
[ ] Application set UpdateCheckRequest: khác version thì OTA, cùng version thì quay APP sau 3 giây
```

Ghi lại baseline:

```text
image bytes
chunk count
elapsed seconds
KiB/s
CRC32
firmware version
```

## 6. VDA regression

```text
[ ] Request/response bình thường
[ ] Request ID đúng
[ ] Declared length đúng
[ ] ETX đúng
[ ] VDA bị block trong OTA
[ ] VDA phục hồi sau OTA release
```

CRC8 chỉ đánh dấu pass khi có known vector hoặc đối chiếu implementation firmware.

## 7. Restart/reconnect test

- Restart gateway khi idle.
- Restart VDA client.
- Restart OTA client trước phiên.
- Không restart gateway giữa erase/program trừ test failure recovery có kiểm soát.
- Rút/cắm USB UART và ghi lại behavior hiện tại.

## 8. Soak/stress

Mục tiêu release:

- Chạy nhiều giờ.
- Frame traffic đại diện thực tế.
- Không tăng memory vô hạn.
- Không mất PTY.
- Không deadlock scheduler.
- Không kẹt OTA mode.
- Không restart service ngoài dự kiến.

## 9. Báo cáo test

Mẫu:

```text
Commit:
Pi model/OS:
UART path:
STM32 firmware:
Test:
Expected:
Actual:
Duration:
Logs:
Result: PASS/FAIL
```
