# VETENT JR V11 — Full Conversation Memory

## Hành vi lưu trữ
- Chỉ lưu các lượt hội thoại mà VETENT JR AI xử lý (tin nhắn người dùng + câu trả lời của bot, bao gồm tương tác voice).
- Chỉ lưu văn bản; không tải/lưu bytes của ảnh hoặc tệp đính kèm. Với ảnh, bot vẫn có thể dùng ảnh để trả lời theo chức năng V10, nhưng nội dung ảnh không được đưa vào kho hội thoại.
- Lịch sử hội thoại trong `ai_chat_history` không còn tự động xóa ở mốc 200 mẩu. Các ghi nhớ `ai_memory` cũng không còn tự động cắt theo giới hạn 250. Dữ liệu chỉ bị xóa khi có thao tác chủ động như `!aiclear` hoặc `!aiforget`.
- RAM/Gemini chỉ nạp ngữ cảnh gần nhất (mặc định 16 mẩu); điều này KHÔNG xóa lịch sử cũ khỏi SQLite.
- SQLite trên Persistent Disk là kho dữ liệu hoạt động. Google Drive là kho backup mã hóa, không phải database trực tiếp.

## Files
- `VETENT_JR_V11_FULL_CONVERSATION_MEMORY.py` — main bot V11; thay thế file main V10 khi triển khai.
- `memory_sync.py` — module backup/restore V11; đặt cùng thư mục với main file.
- `requirements_google_drive_additions.txt` — các package cần thêm vào requirements hiện tại.

## Cài đặt Google Drive
1. Dùng một Google account riêng và tạo thư mục `VETENT_JR_STORAGE`.
2. Google Cloud Console: bật Google Drive API, tạo Service Account và tải JSON key.
3. Chia sẻ riêng thư mục backup với `client_email` trong JSON key, quyền Editor.
4. Lấy folder ID từ URL của thư mục.

## Render environment variables
- `DATABASE_PATH=/var/data/vetent_jr.sqlite3` — bắt buộc nếu Persistent Disk Render được mount tại `/var/data`.
- `GOOGLE_SERVICE_ACCOUNT_JSON` — toàn bộ nội dung JSON key của service account.
- `GOOGLE_DRIVE_FOLDER_ID` — ID thư mục backup.
- `DRIVE_BACKUP_ENCRYPTION_KEY` — khóa Fernet riêng, không được lưu trong Drive/GitHub/Discord.
- `DRIVE_BACKUP_INTERVAL_SECONDS=600` — mặc định 10 phút, tối thiểu 300 giây.

Tạo khóa Fernet một lần trên máy tin cậy sau khi cài cryptography:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Sao chép kết quả vào `DRIVE_BACKUP_ENCRYPTION_KEY` trên Render và cất một bản ngoại tuyến ở nơi an toàn. Mất khóa đồng nghĩa không thể giải mã backup. Không gửi khóa vào Discord hoặc commit lên GitHub.

## Backup và khôi phục
- Mỗi 10 phút: cập nhật `VETENT_JR_FULL_MEMORY_LATEST.vjm.enc`.
- Mỗi ngày: cập nhật một snapshot ngày; giữ 45 ngày gần nhất.
- Mỗi tháng: cập nhật một snapshot tháng.
- Nội dung JSON được nén gzip và mã hóa Fernet trước khi upload.
- Chủ bot có thể chạy `!aicloudrestore CONFIRM` để GHÉP backup mới nhất vào SQLite. Lệnh không ghi đè dữ liệu đang có và bỏ qua bản ghi trùng.
- `!aimemoryexport` / `!aimemoryimport` vẫn được giữ; import thủ công hiện cũng nhận toàn bộ lịch sử trong file, không chỉ 200 mẩu.

## Deploy an toàn
1. Tạo backup thủ công của SQLite hiện tại trước khi thay file.
2. Thay main file V10 bằng `VETENT_JR_V11_FULL_CONVERSATION_MEMORY.py`; cập nhật `memory_sync.py` cùng thư mục.
3. Thêm các dòng trong `requirements_google_drive_additions.txt` vào requirements hiện tại, không xóa các dependency V10.
4. Đảm bảo Render Persistent Disk đang mount `/var/data` và `DATABASE_PATH` trỏ đúng vào đó.
5. Đặt đủ biến môi trường ở trên rồi deploy.
6. Kiểm tra Render Logs có dòng `V11 encrypted Google Drive backup scheduled` và `V11 Drive backup OK`.
7. Sau backup đầu tiên, kiểm tra thư mục Drive có file `LATEST`, `DAILY`, `MONTHLY` với đuôi `.vjm.enc`.

## Lưu ý quyền riêng tư
Lịch sử chứa nội dung người dùng gửi cho bot và câu trả lời bot. Hãy thông báo điều này trong Discord server, giới hạn quyền truy cập database/Drive, và chỉ bật lưu ở các server/kênh có sự đồng ý phù hợp. `!aiclear` vẫn xóa lịch sử của người dùng trong server hiện tại; thao tác xóa local không tự xóa các bản backup Drive đã tạo trước đó.
