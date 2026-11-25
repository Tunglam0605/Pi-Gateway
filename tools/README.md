# Công cụ B300 trên Pi

Vận hành thường ngày dùng WebUI: `../webui.py`. WebUI đọc trạng thái otad,
yêu cầu INFO/upload thủ công qua `/run/b300/otad.sock`, đồng thời quản lý cấu
hình gateway. Nó không mở UART hoặc PTY.

`otad.py` là daemon nền duy nhất mở `/run/b300/tty-ota` khi `otad.service`
active. `uart.py` vẫn là CLI recovery kỹ thuật; chỉ dùng khi đã dừng otad và
không có gateway client khác chiếm PTY.

Không còn OTA/config curses TUI trong source. Hướng dẫn vận hành WebUI:
[14_WEBUI_GATEWAY.md](../docs/14_WEBUI_GATEWAY.md).
