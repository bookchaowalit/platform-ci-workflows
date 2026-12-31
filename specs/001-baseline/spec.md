# SPEC-001 ชุดตรวจ CI กลาง

เกณฑ์รับงานของสิ่งที่ใช้อยู่จริง เขียนย้อนหลัง 2026-12-31 จาก `PRODUCT.md` และการทดสอบที่มี ไม่ได้เพิ่มความต้องการใหม่

repo อื่นเรียกใช้ด้วย commit ที่ล็อกไว้

## เกณฑ์รับงาน (acceptance criteria)

| ข้อ | ต้องเป็นจริง | พิสูจน์ด้วย |
|---|---|---|
| AC-01 | เครื่องสแกนที่ล้มทำให้งานล้มด้วย | `tests/scanner_exit_test.py`: "test_propagates_scanner_exit_status" |
| AC-02 | อ่าน repo ไม่ได้ไม่นับว่าไม่มีอะไรให้ตรวจ | `tests/scanner_exit_test.py`: "test_no_packages_fails_when_git_cannot_read_the_checkout" |
| AC-03 | ไฟล์ที่ลายนิ้วมือไม่ตรงไม่ถูกติดตั้ง | `tests/tool_download_test.py`: "test_checksum_mismatch_never_installs_the_asset_after_retry" |
| AC-04 | กุญแจที่ขาดถูกบอกด้วยชื่อ ไม่แสดงค่า | `tests/mobile_store_test.py`: "test_a_missing_key_is_named_not_shown" |
| AC-05 | ตรวจ image ข้ามได้เฉพาะขั้นเก็บผล | `tests/security_upload_test.py`: "test_image_scan_only_storing_may_fail" |
| AC-06 | ทุกแอปและระบบในรายการมีวิธี build | `tests/mobile_try_test.py`: "test_every_listed_app_and_system_has_a_build" |

## นอกขอบเขต

การรวม PR และการตัดสินว่า repo ไหนควรปล่อย
