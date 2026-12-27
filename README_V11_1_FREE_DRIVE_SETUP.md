# VETENT JR V11.1 — Google Drive miễn phí qua Apps Script

## Những gì phiên bản này làm
- Chỉ sao lưu hai bảng AI: `ai_memory` và `ai_chat_history` (nội dung hội thoại mà bot đã tham gia xử lý).
- Mã hóa bằng Fernet ngay trong Python trước khi gửi; Apps Script/Drive chỉ nhận ciphertext dạng Base64.
- Tạo/cập nhật bản `LATEST`, bản theo ngày và bản theo tháng; giữ 45 ngày backup ngày và giữ các bản tháng.
- Tự thử sao lưu ngay khi bot sẵn sàng, sau đó lặp theo chu kỳ (mặc định 10 phút; tối thiểu 5 phút).
- Khôi phục từ bản mới nhất bằng `!aicloudrestore CONFIRM`; thao tác ghép dữ liệu, không xóa dữ liệu đang có.
- Không tải nội dung ảnh/tệp đính kèm lên Drive. Phần này chỉ sao lưu text và metadata vốn đã được lưu trong các bảng AI.

## A. Tạo thư mục Drive
1. Mở Google Drive bằng tài khoản Gmail của bạn.
2. Tạo thư mục `VETENT_JR_STORAGE`.
3. Mở thư mục, lấy ID trong URL sau `/folders/` (không gửi ID này lên chat nếu không muốn; nhập trực tiếp vào Script Properties).

## B. Tạo Apps Script
1. Mở https://script.google.com/ và tạo dự án mới `VETENT_JR_DRIVE_BACKUP`.
2. Thay nội dung `Code.gs` bằng toàn bộ nội dung file `VETENT_JR_DRIVE_BACKUP_APPS_SCRIPT.gs` trong gói này.
3. Vào **Project Settings** → **Script Properties** → **Add script property**, tạo đúng hai thuộc tính:
   - `TOKEN` = chuỗi bí mật ngẫu nhiên tối thiểu 32 bytes.
   - `FOLDER_ID` = ID thư mục Drive vừa tạo.
4. Không dán TOKEN vào mã nguồn, GitHub, Discord hoặc cuộc trò chuyện này.
5. Chọn **Deploy** → **New deployment** → loại **Web app**.
6. **Execute as:** Me. **Who has access:** Anyone (nếu tài khoản hiển thị lựa chọn này). Ứng dụng công khai URL nhưng mọi thao tác đều cần TOKEN bí mật trong POST body.
7. Bấm Deploy, cấp quyền Drive khi Google hỏi. Sao chép URL Web App kết thúc bằng `/exec`.

Nếu Google không cho phép `Anyone`, dừng ở bước này và báo lại; không tự chuyển sang quyền truy cập khác.

## C. Render Environment
Trong Render → service VETENT JR V11 → Environment, thêm/cập nhật:
- `DRIVE_BACKUP_WEBAPP_URL` = URL `/exec` của Web App.
- `DRIVE_BACKUP_WEBAPP_TOKEN` = đúng TOKEN đã đặt trong Script Properties.
- `DRIVE_BACKUP_ENCRYPTION_KEY` = Fernet key mới do bạn tự tạo và lưu ngoại tuyến an toàn.
- `DRIVE_BACKUP_INTERVAL_SECONDS` = `600` (tùy chọn).

Không cần `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_DRIVE_FOLDER_ID`, Google Cloud project hay Service Account cho cách này.

## D. Tạo Fernet key trên máy Windows
Mở CMD tại thư mục dự án sau khi cài `cryptography`, chạy:
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
Copy kết quả trực tiếp vào Render Environment và lưu một bản offline an toàn. Không gửi key vào chat, Discord hoặc GitHub. Nếu key mất, không thể giải mã các backup cũ.

## E. Deploy và xác minh
1. Đưa `VETENT_JR_V11_1_FULL_CONVERSATION_MEMORY.py`, `memory_sync.py`, `requirements.txt` lên thư mục gốc GitHub repo.
2. Render Build Command: `pip install -r requirements.txt`.
3. Start Command: `python VETENT_JR_V11_1_FULL_CONVERSATION_MEMORY.py`.
4. Sau deploy, mở Render Logs. Chỉ coi là hoạt động khi thấy `V11.1 encrypted Google Drive backup scheduled` và tiếp theo `V11.1 encrypted Drive backup OK`.
5. Mở Drive, kiểm tra có các file `.vjm.enc` trong thư mục lưu trữ.
6. Giữ lại bản backup độc lập trước khi thử khôi phục. Lệnh khôi phục chủ bot: `!aicloudrestore CONFIRM`.

## Giới hạn và lưu ý an toàn
- Render Free dùng filesystem tạm; SQLite cục bộ có thể mất khi restart, deploy hoặc spin-down. Drive backup là cơ chế phục hồi, không phải ổ đĩa trực tiếp. Có thể mất tối đa khoảng một chu kỳ backup nếu sự cố xảy ra trước lần sao lưu tiếp theo.
- Tài khoản Google miễn phí có hạn mức lưu trữ chung; theo dõi dung lượng Drive/Gmail/Photos.
- Apps Script chạy theo quota tài khoản Google và có thể bị giới hạn tốc độ/dung lượng. Backup lỗi sẽ được ghi log và thử lại ở chu kỳ sau.
- Giữ token và Fernet key bí mật. Nếu lộ token, đổi `TOKEN` trong Script Properties và cập nhật Render; nếu lộ Fernet key, backup đã mã hóa bằng key đó cần được coi là có nguy cơ.
- Không có cách nào đảm bảo dữ liệu vĩnh viễn tuyệt đối trên dịch vụ miễn phí. Nên tải định kỳ một bản backup mã hóa về máy riêng.
