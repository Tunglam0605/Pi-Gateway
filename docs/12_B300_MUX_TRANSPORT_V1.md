# 12. B300 MUX Transport V1

## Trang thai

MUX V1 la envelope cua UART vat ly giua Raspberry Pi va STM32. Trong ban trien
khai V3, OTA va VDA deu bat buoc di qua MUX. Payload nghiep vu ben trong khong
doi: OTA van la ASCII/binary hien co, VDA van la frame VDA hien co.

Can nap dong bo Bootloader V3, Application V3 va gateway.yaml MUX. Chua duoc
coi la da kiem chung tren phan cung B300 V2 cho den khi hoan thanh regression
tren board that.

## Wire contract

```text
0..1  SOF             A5 5A
2     Version         01
3     Channel ID      0..254; 255 invalid
4     Flags           00 only in V1
5..6  Payload length  uint16 little-endian
7..8  Sequence        uint16 little-endian
9..N  Payload         opaque bytes
N+1..2 CRC16          uint16 little-endian
```

`frame_length = 11 + payload_length`. CRC la CRC-16/CCITT-FALSE, tinh tu byte
Version den het payload; khong gom SOF va CRC. Vector `123456789` phai ra
`0x29B1`.

Payload toi da 480 byte, hard limit 512 byte. PTY la byte stream, nen gateway
co the tach mot luong dai thanh nhieu payload MUX; MUX khong hieu noi dung OTA
hay VDA.

## ID co dinh

| ID | Kenh | PTY Pi | Payload |
|---:|---|---|---|
| 1 | OTA | `/run/b300/tty-ota` | OTA ASCII/binary |
| 2 | VDA | `/run/b300/tty-vda` | VDA hien co |
| 3 | FMS | `/run/b300/tty-fms` | FMS fleet frame; tat mac dinh |
| 4 | Route | `/run/b300/tty-route` | Route map frame; tat mac dinh |
| 5..191 | application module | tuy khai bao | transport-neutral |
| 192..239 | lab/diagnostic | tuy khai bao | transport-neutral |
| 240..254 | reserved | khong cap cho client | reserved |

Khong dung ID 1 hay 2 cho module moi. ID cua mot channel phai duy nhat trong
`gateway.yaml`.

Channel 0 khong co PTY. Application gui event control
`B300.OTA.APP_READY.V1` tren channel nay chi sau khi da gui thanh cong
`INFO.OK.APP`. Gateway Pi dung event vat ly nay de nhả khoa OTA.

## Ownership va safety

- Gateway Pi chi CRC-validate envelope, route theo `channel_id`, va scheduler
  frame hoan chinh; khong parse payload OTA/VDA.
- Task_Gateway_COM3 la reader COM3 duy nhat trong Application. No giai MUX va
  dua payload vao queue cua OTA (ID 1), VDA (ID 2), FMS (ID 3) hoac Route (ID 4).
  O che do mac dinh `B300_ROUTE_FMS_MODE_DISABLED`, chi queue OTA/VDA duoc dang ky.
- Bootloader chi nhan/gui payload OTA qua ID 1.
- Frame sai version, flags, length hoac CRC bi drop; ID khong dang ky khong
  duoc phat sang PTY khac.
- VDA duoc khai bao `blocked_by: [ota]`. Can regression end-to-end bo sung co
  che ownership OTA payload-neutral truoc khi release.
- Gateway Pi kich hoat OTA ownership ngay khi PTY OTA gui byte dau tien. Khi
  ownership dang active, VDA/Route/FMS khong duoc scheduler gui xuong UART.
- Gateway chi nhả ownership khi nhan dung event `B300.OTA.APP_READY.V1` tren
  MUX channel 0; event local, socket hay file khong duoc dung de nhả khoa.

## Rollback

Khong rollback mot dau UART. Muon quay lai raw legacy phai dong bo ca
Bootloader, Application va `gateway.yaml` legacy, sau do restart `gatewayd`.
