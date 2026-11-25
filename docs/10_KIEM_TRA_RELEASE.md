# 10. Kiểm tra trước khi phát hành

## 1. Source

```text
[ ] Branch bắt đầu từ baseline đúng
[ ] Không có thay đổi firmware/hardware ngoài phạm vi
[ ] Không còn import Unix Socket cũ
[ ] Không có client mở UART vật lý
[ ] Protocol registry rõ ràng
[ ] YAML và docs đồng bộ
```

## 2. Automated validation

```text
[ ] compileall pass
[ ] gateway.yaml validation pass
[ ] unit tests pass
[ ] CI Python 3.9 pass
[ ] CI Python 3.11 pass
```

### 2.1 Gateway WebUI / schema v2

```text
[ ] gateway.yaml v2 validate pass
[ ] gateway.yaml v1 compatibility test pass
[ ] OTA/VDA protected rules pass
[ ] delimiter fragmented/oversized tests pass
[ ] WebUI API/token smoke test pass
[ ] Save/backup/rollback backend tests pass
[ ] Apply is blocked while otad is in active OTA phase
```

## 3. Raspberry Pi

```text
[ ] systemd start
[ ] /run/b300/tty-ota tồn tại
[ ] /run/b300/tty-vda tồn tại
[ ] gateway là process duy nhất mở UART
[ ] restart tạo lại PTY
[ ] stop xóa symlink
```

## 4. OTA

```text
[ ] INFO APP trước OTA
[ ] Bootloader transition
[ ] Erase/program pass
[ ] CRC32 match
[ ] START.OK
[ ] INFO.OK.APP
[ ] Version mới đúng
[ ] Baseline thời gian/tốc độ được ghi lại
```

## 5. VDA

```text
[ ] VDA request/response pass
[ ] Request ID đúng
[ ] VDA bị block khi OTA active
[ ] VDA hoạt động lại sau OTA release
[ ] CRC8 status được ghi rõ: verified hoặc not verified
```

## 6. Resilience

```text
[ ] Gateway restart idle
[ ] Client restart
[ ] PTY reconnect
[ ] UART unplug/replug behavior được ghi lại
[ ] Soak test phù hợp
[ ] Không kẹt active mode
```

## 7. Documentation

```text
[ ] README cập nhật
[ ] Architecture cập nhật
[ ] Config guide cập nhật
[ ] Client/protocol guide cập nhật
[ ] Troubleshooting cập nhật
[ ] AGENTS.md cập nhật
[ ] Known limitations được ghi rõ
```

## 8. Merge gate

Chỉ chuyển PR khỏi draft khi:

```text
CI xanh
+ OTA hardware regression pass
+ VDA smoke test pass
+ review diff hoàn tất
+ rollback commit đã xác định
```

Không dùng “production-ready” nếu chưa có soak test và reconnect strategy phù hợp.
