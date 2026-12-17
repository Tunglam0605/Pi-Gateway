"""Kiểm tra thủ công B300 qua CH8."""
import argparse
import curses
from contextlib import closing
import math
import struct
import time

from .service_client import ServiceClient

PAGES = {15: 'Main', 8: 'Bánh xe', 9: 'Nâng hạ', 10: 'Laser', 12: 'QR', 13: 'Pin và sạc'}
LENGTHS = {15: (34,), 8: (43,), 9: (15,), 10: (131,), 12: (11, 27), 13: (22,)}
WHEEL = ('Nghỉ', 'Chờ', 'Đạt', 'Mất xung', 'Ngược dấu', 'Lệch tốc độ')
LIFT = ('Chưa thử', 'Đang thử', 'Đạt', 'Thiếu hành trình', 'Trùng công tắc', 'Quá giờ', 'Lỗi')


def read_config(client, cmd):
    if cmd not in PAGES:
        raise ValueError('Chỉ cho phép lệnh đọc.')
    payload = client.config(cmd)
    if payload[2:] == b'\0':
        return None
    if len(payload) not in LENGTHS[cmd] or payload[2] != 1:
        raise ValueError('Sai độ dài hoặc trạng thái Config.')
    return payload


def rate(previous, tick, yaw):
    if previous:
        dt = (tick - previous[0]) & 0xffffffff
        if 0 < dt <= 500:
            return ((yaw - previous[1] + 180) % 360 - 180) * 1000 / dt


def describe(cmd, data, prev=None):
    if data is None:
        return ['Chưa có mẫu hợp lệ. Kiểm tra Service và thiết bị.'], None
    lines = []
    if cmd == 15:
        inputs, profile, qr, auto, sd, mount, rd, wr, fresh, err, local, now, ver, capacity, tick, yaw = struct.unpack_from('<11B4If', data, 3)
        lines.append(f'V{profile}   Main OTA {ver:08X}   QR {qr} / Auto {auto}   Service tại xe {local}')
        buttons = ['RUN','STOP','E-STOP']
        if profile in (5,6):
            buttons.extend(['UP','DOWN'])
        lines.append('  '.join(f'{name}={(inputs >> i) & 1}' for i, name in enumerate(buttons)))
        if profile == 3:
            lines.append('V3 không có đầu vào nút UP/DOWN')
        lines.append(f'Alarm driver trái {(inputs >> 5) & 1}   phải {(inputs >> 6) & 1}')
        lines.append(f'SD trạng thái {sd}   mount {mount}   {capacity} MiB   đọc {rd}   ghi {wr}  (0 chưa thử, 1 đủ, 2 lỗi)')
        if fresh and not err and math.isfinite(yaw):
            speed = rate(prev, tick, yaw)
            lines.append(f'IMU RS485   yaw {yaw:.2f}°   ' + ('chờ mẫu mới' if speed is None else f'ước tính {speed:.2f}°/s'))
            return lines, (tick, yaw)
        lines.append(f'IMU thiếu mẫu mới   lỗi liên lạc {err}')
    elif cmd == 8:
        for i, side in enumerate(('Trái', 'Phải')):
            total, delta, target, measured, error, result, last = struct.unpack_from('<ihhiiBB', data, 7+18*i)
            lines.append(f'{side}   tổng {total}   xung/10 ms {delta}   yêu cầu {target} mm/s')
            lines.append(f'  {WHEEL[result]}   gần nhất {WHEEL[last]}')
            if result >= 2:
                lines.append(f'  đo {measured}   lệch {error} mm/s')
    elif cmd == 9:
        bits, order, state, moving, timeout, error, up, down = data[7:]
        lines.append('  '.join(f'{name}={(bits >> i) & 1}' for i, name in enumerate(('Hàng trước','Hàng sau','Trên','Dưới'))))
        lines.append(f'Lệnh {order}   trạng thái {state}   chạy {moving}   quá giờ {timeout}   lỗi {error}')
        lines.append(f'Nâng {LIFT[up]}   Hạ {LIFT[down]}')
        if bits & 12 == 12:
            lines.append('CẢNH BÁO cả hai công tắc đang tác động')
    elif cmd == 10:
        lines.append(f'Giao thức {data[7]}   nhóm bật {data[8]:06b}   Locate {data[9]}   bảo trì {data[10]}')
        lines.append('Nhóm / hàng / cột   ' + ' '.join(data[i:i+3].hex('/') for i in range(11,29,3)))
        lines.append('Slot  Node  Nhóm  Yêu cầu  Online  Cấu hình  Báo  Chất lượng  Lỗi  mm')
        for i in range(29,129,10):
            node, slot, group, live, cfg, warn, quality, fault, mm = struct.unpack_from('<8BH', data, i)
            enabled = (int.from_bytes(data[129:], 'little') >> ((i-29)//10)) & 1
            if data[7] == 2:
                enabled = '-'
                node = cfg = quality = '-'
            lines.append(f'{slot:>4}  {node:>4}  {group:>4}  {enabled:>7}  {live:>6}  {cfg:>8}  {warn if warn!=255 else "-":>3}  {quality:>10}  {fault:>3}  {mm if mm!=65535 else "-"}')
    elif cmd == 12:
        fresh, detected, repair, err = data[7:11]
        lines.append(f'Mẫu mới {fresh}   phát hiện {detected}   phục hồi {repair}   lỗi {err}')
        if detected and fresh and not repair and not err:
            code, x, y, angle = struct.unpack_from('<Ifff', data, 11)
            lines.append(f'QR {code}   X {x:.2f} mm   Y {y:.2f} mm   góc {angle:.2f}°')
    elif cmd == 13:
        mv, ma, soc, profile, bms, charging, atc, link, contact, protect, done, phase, cut, relay = struct.unpack_from('<ihH11B', data, 3)
        lines.append(f'V{profile}   {mv} mV   {ma} mA   {soc/10:.1f}%   sạc {charging}' if bms else 'Mất liên lạc BMS')
        lines.append(f'Trạm {link}   tiếp điểm {contact if link else "-"}   xong {done}   giai đoạn {phase}' if atc else 'Thiếu dữ liệu trạm')
        lines.append(f'Bảo vệ {protect}   cắt nguồn {cut}   relay {relay}   (255 không có chân)')
    return lines, None


def wheel_totals(data):
    return tuple(struct.unpack_from('<i', data, pos)[0] for pos in (7,25))


OUTPUTS = {'left': (0,7), 'right': (1,7), 'both': (6,7), 'head': (2,1),
           'tail': (3,1), 'track': (4,29), 'volume': (5,100)}
MENU = list(PAGES.values()) + ['Đèn', 'Loa']
HELP = {
    2: ['speed 1..255 chọn tốc độ tiến/lùi, mũi tên chạy, Space dừng, M lấy mốc xung'],
    3: ['U nâng   J hạ   Lệnh một lần theo hành trình gốc'],
    4: ['groups 0..63 (bit 0–5)   roi hàng_đầu hàng_cuối cột_đầu cột_cuối (0–7)',
        'eye ID 0|1   locate ID giây (1–60)   locate 0 0 hủy   reset trả cấu hình'],
    6: ['V6   o5 1 confirm cấp điện tiếp điểm   o7 1 confirm CẮT NGUỒN XE',
        'o5 0 / o7 0 nhả đầu ra   Main giới hạn thử 2 giây'],
    7: ['left / right / both + mã màu    head / tail + 0 hoặc 1',
        '0 tắt   1 trắng   2 đỏ   3 vàng   4 xanh lá   5 xanh dương   6 cyan   7 tím',
        'Ví dụ both 2 hoặc left 255 để trả về mặc định. Hai bên dùng chung màu.'],
    8: ['track 1..29 phát bài   track 0 dừng   volume 0..100   255 trả mặc định'],
}


def encode_test(page, line, data):
    """Chỉ tạo lệnh ghi của trang đang mở, sau khi người dùng nhấn Enter."""
    name, *args = line.lower().split()
    if page == 6 and name in ('o5','o7') and data and data[11] == 6:
        if args in (['0'], ['1','confirm']):
            return 14, bytes([int(name[1]), int(args[0])])
    if not all(a.isascii() and a.isdecimal() for a in args):
        raise ValueError('Sai cú pháp hoặc thiếu confirm.')
    values = list(map(int, args))
    if name in OUTPUTS and len(values) == 1:
        output, limit = OUTPUTS[name]
        if page == (8 if output in (4,5) else 7) and (values[0] <= limit or values[0] == 255):
            return 7, bytes([output, *values])
    if page == 4 and data:
        if name == 'reset' and not values:
            return 11, bytes([0])
        if name == 'groups' and len(values) == 1 and values[0] < 64:
            return 11, bytes([1, *values])
        if name == 'roi' and len(values) == 4:
            a,b,c,d = values
            if a <= b <= 7 and c <= d <= 7 and (b-a+1)*(d-c+1) >= 3:
                return 11, bytes([2, *values])
        if data[7] == 1 and len(values) == 2:
            node, value = values
            if name == 'locate' and values == [0,0]:
                return 11, bytes([3,0,0])
            if node and any(data[i] == node and data[i+3] for i in range(29,129,10)):
                if name == 'eye' and value <= 1:
                    return 11, bytes([4,node,value])
                if name == 'locate' and 1 <= value <= 60:
                    return 11, bytes([3,node,value])
    raise ValueError('Kiểm tra trang, tham số, phiên bản xe và Node-ID online.')


def screen(win, client, speed):
    if hasattr(curses, 'set_escdelay'):
        curses.set_escdelay(30)
    win.timeout(80)
    win.keypad(True)
    page, prev, baseline = 1, None, None
    feedback = line = ''
    arrows = {curses.KEY_UP:'F', curses.KEY_DOWN:'B', curses.KEY_LEFT:'L', curses.KEY_RIGHT:'R'}
    stop_at = None
    try:
        while True:
            if stop_at and time.monotonic() >= stop_at:
                client.move()
                stop_at = None
            cmd = list(PAGES)[page-1] if page <= 6 else 15
            data = read_config(client, cmd)
            if not data and (cmd == 15 or not read_config(client, 15)):
                raise RuntimeError('Main chưa xác nhận phiên kiểm tra.')
            lines, prev = describe(cmd, data, prev) if page <= 6 else ([], None)
            if page == 2:
                lines.append(f'Tốc độ tiến/lùi {speed or "chưa chọn"}   Quay dùng tốc độ Controller')
                if baseline and data:
                    left, right = (a-b for a,b in zip(wheel_totals(data), baseline))
                    lines.append(f'Xung từ mốc   trái {left}   phải {right}')
            height, width = win.getmaxyx()
            win.erase()
            rows = [f'B300   Service   CH8   /   {MENU[page-1]}    Q thoát',
                    '  '.join(f'{i} {name}' for i,name in enumerate(MENU,1))] + lines
            footer = HELP.get(page, []) + [feedback, '> ' + line]
            rows = rows[:max(0,height-len(footer)-1)] + footer
            for y, text in enumerate(rows[:height-1]):
                win.addnstr(y, 0, text, max(1,width-2), curses.A_BOLD if y == 0 else 0)
            win.refresh()
            key = win.getch()
            if key < 0:
                continue
            # Bỏ phím chạy lặp trong lúc chờ UART, giữ phím dừng và thoát.
            if (page == 2 and key in arrows) or (page == 3 and key in (85,117,74,106)):
                win.timeout(0)
                while True:
                    pending = win.getch()
                    if pending < 0:
                        break
                    if pending in (81,113):
                        return
                    if page == 2 and pending == 32 or page == 3 and pending in (83,115):
                        key = pending
                win.timeout(80)
            if stop_at and (key not in arrows or time.monotonic() >= stop_at) and key != 32:
                client.move()
                stop_at = None
            if key in (ord('q'),ord('Q')):
                break
            if key == 27:
                line = ''
            elif not line and ord('1') <= key <= ord('8'):
                page, prev, feedback = key-48, None, ''
            elif page == 2 and key in arrows and not line:
                if not speed:
                    feedback = 'Chọn tốc độ bằng speed trước.'
                    continue
                direction = arrows[key]
                stop_at = time.monotonic() + 0.30
                feedback = direction if client.move(direction,speed) else 'Main từ chối, kiểm tra RUN'
            elif page == 2 and key == 32 and (stop_at or not line):
                stop_at = None
                feedback = 'Dừng bánh' if client.move() else 'Từ chối dừng'
            elif page == 2 and not line and key in (77,109) and data:
                baseline = wheel_totals(data)
            elif page == 3 and chr(key).lower() in 'uj' and not line:
                action = {'u':'up','j':'down'}[chr(key).lower()]
                feedback = 'Đã vào queue' if client.lift(action) else 'Main từ chối, kiểm tra STOP'
            elif key in (curses.KEY_BACKSPACE,127,8):
                line = line[:-1]
            elif key in (10,13,curses.KEY_ENTER) and line.strip():
                request, line = line.strip(), ''
                try:
                    if page == 2 and request.startswith('speed '):
                        value = int(request[6:])
                        if not 1 <= value <= 255:
                            raise ValueError('Tốc độ từ 1 đến 255.')
                        speed, feedback = value, ''
                        continue
                    code, payload = encode_test(page, request, data)
                except ValueError as exc:
                    feedback = str(exc)
                    continue
                feedback = request + (' đã vào queue' if client.config(code,payload)[2] else ' bị Main từ chối')
            elif 32 <= key < 127 and len(line) < 60 and page in (2,4,6,7,8):
                line += chr(key)
    finally:
        if stop_at:
            client.move()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--speed', type=int, choices=range(1,256), metavar='1..255')
    parser.add_argument('--service', default='/run/b300/tty-service')
    parser.add_argument('--serial', help='PC nối trực tiếp Main, ví dụ COM5 hoặc /dev/ttyUSB0')
    args = parser.parse_args()
    try:
        with closing(ServiceClient(args.service, serial_port=args.serial)) as client:
            client.open_test()
            try:
                for _ in range(15):
                    if read_config(client, 15):
                        break
                    time.sleep(0.05)
                else:
                    raise RuntimeError('Chưa nhận được dữ liệu Main.')
                curses.wrapper(screen, client, args.speed)
            finally:
                if not client.close_test():
                    raise RuntimeError('Main không xác nhận nhả phiên CH8.')
    except (ImportError, OSError, RuntimeError, ValueError, IndexError, struct.error, curses.error, KeyboardInterrupt) as exc:
        parser.error(str(exc) or 'Đã ngắt phiên.')


if __name__ == '__main__':
    main()
