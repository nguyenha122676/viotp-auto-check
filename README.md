# ViOTP Auto Check SĐT (Windows Desktop)

Tool tự động thuê số điện thoại từ **ViOTP API v1**, dán vào cửa sổ ứng dụng trên Windows (hoặc giả lập Android), kiểm tra thông báo trả về bằng nhận diện hình ảnh OpenCV và lặp lại cho tới khi tìm được số hợp lệ.

---

## Tính năng chính

* **Tự động thuê số ViOTP v1:** Chọn dịch vụ, lọc nhà mạng (`VIETTEL`, `VINAPHONE`, `MOBIFONE`, ...) và đầu số lấy / đầu số loại trừ.
* **Thao tác trực tiếp trên màn hình Windows:** Tự click ô nhập SĐT, nhấn `Ctrl+A` → `Ctrl+V` (hoặc gõ từng phím đối với giả lập không nhận paste), luôn chuẩn hóa SĐT Việt Nam có số `0` ở đầu (`09xxxxxxxx`).
* **Nhận diện banner lỗi thông minh:** Dùng so mẫu màu đa tỉ lệ OpenCV (`BannerDetector`), tự mở rộng vùng quét ROI thêm `40px` về 4 phía để tránh bị cắt hụt viền khung thông báo.
* **Tự dừng & báo khi gặp số hợp lệ:** Không thấy banner báo lỗi → dừng vòng lặp, tự động copy SĐT vào clipboard, phát âm báo và hiện popup kèm `Rental ID`. Hỗ trợ nút **Kiểm tra OTP** ngay trên giao diện nếu cần lấy mã.
* **Xử lý giới hạn ViOTP an toàn:**
  * Tự nghỉ giữa các lần thuê (`>= 3.2s`) và tự chờ theo `Retry-After` khi gặp `too_many_requests`.
  * Tự nghỉ khi chạm `waiting_limit` (mặc định `15s`).
  * Khi **hết tiền (`insufficient_balance`)**, tool không dừng hẳn mà **tạm nghỉ đếm ngược (mặc định `7` phút)** để chờ các lượt cũ tự hết hạn hoàn tiền về tài khoản rồi chạy tiếp.
* **Chế độ chạy thử không tốn tiền (`CHẠY THỬ (NO API)`):** Dán danh sách số test có sẵn để kiểm tra thao tác & độ khớp ảnh trước khi cắm API thật.
* **Dừng khẩn cấp bất kỳ lúc nào:** Nhấn **F8**, bấm nút **DỪNG (F8)** hoặc đưa chuột sát góc trên-trái màn hình `(0, 0)`.

---

## Yêu cầu hệ thống

* **Hệ điều hành:** Windows 10 / Windows 11.
* **Python:** Python 3.10 trở lên (khuyên dùng Python 3.12+ có sẵn lệnh `py`).

---

## Cài đặt nhanh (3 bước)

1. **Tải mã nguồn về máy:**
   ```bat
   git clone https://github.com/nguyenha122676/viotp-auto-check.git
   cd viotp-auto-check
   ```
   *(Hoặc bấm **Code → Download ZIP** trên GitHub rồi giải nén).*

2. **Cài thư viện & tạo file `.env`:**
   * Nhấp đúp file **`install.bat`** (hoặc mở terminal trong thư mục và chạy):
     ```bat
     py -m pip install -r requirements.txt
     copy .env.example .env
     ```

3. **Điền API Token ViOTP:**
   * Đăng nhập tại [viotp.net/tai-lieu-api](https://viotp.net/tai-lieu-api) để lấy **API Token (32 ký tự)** *(tài khoản cần được cấp quyền dùng API)*.
   * Mở file **`.env`** bằng Notepad và điền token vào dòng:
     ```env
     VIOTP_API_TOKEN=nhap_token_32_ky_tu_cua_ban_vao_day
     ```
   * *(Hoặc bạn cũng có thể dán trực tiếp Token vào ô **API Token** trên giao diện tool — tool sẽ tự lưu vào `.env`).*

---

## Hướng dẫn sử dụng chi tiết

### 1. Chạy thử trước (Không gọi API, không tốn tiền)
1. Nhấp đúp **`run.bat`** (hoặc chạy `py main.py`) để mở tool.
2. Đặt cửa sổ app đích bên cạnh cửa sổ tool để không bị che khuất.
3. Ở mục **2. Tọa độ & Nhận diện cửa sổ đích**:
   * Bấm **Chọn điểm** ở dòng **Ô nhập SĐT (X, Y)** → click vào ô nhập SĐT trên app đích.
   * *(Khuyên dùng)* Bấm **Khoanh vùng** ở dòng **Vùng kết quả (ROI)** → kéo chuột khoanh vùng nơi hiện thông báo *"Không tìm thấy người dùng..."*.
   * **Click Kiểm tra / ra ngoài (X, Y):** chỉ bật tick **Bật click này** nếu app bắt buộc phải bấm nút *Kiểm tra* hoặc click ra ngoài mới chịu tra cứu. Nếu app tự tra cứu ngay sau khi dán SĐT (như app giả lập mặc định), **để trống không tick**.
   * Nếu muốn kiểm tra nhận diện ngay: mở app ở trạng thái đang hiện thông báo lỗi rồi bấm **Test nhận diện ngay**.
4. Ở mục **4**, nhập các SĐT test vào ô **Chạy thử (Không gọi API)** (cách nhau bởi dấu phẩy) rồi bấm **CHẠY THỬ (NO API)**.

### 2. Chạy thật với ViOTP API
1. Ở mục **1. Kết nối ViOTP**: kiểm tra **API Token** đã nạp từ `.env` (hoặc nhập mới) → bấm **Tải dịch vụ & Số dư**.
2. Chọn **Dịch vụ** (hoặc nhập `Service ID`).
   * *Mẹo:* Nếu chỉ lọc tìm số hợp lệ và **không cần nhận OTP**, bạn nên chọn dịch vụ có giá rẻ nhất (trừ Zalo vì ViOTP không hỗ trợ Zalo qua API) để kiểm tra được nhiều số nhất trước khi phải chờ hoàn tiền.
   * *Nếu cần nhận OTP cho số hợp lệ:* hãy chọn **đúng dịch vụ của app đó** (hoặc dịch vụ *"Khác"*) ngay từ đầu, vì ViOTP lọc SMS theo đúng `Service ID` đã thuê. Khi tìm thấy số hợp lệ, bạn có thể bấm nút **Kiểm tra OTP** ngay trong tool hoặc xem trực tiếp trên web `viotp.net`.
3. Kiểm tra lại mục **3. Tham số chạy** rồi bấm nút xanh lá **BẮT ĐẦU**.

---

## Bảng giải thích các tham số chạy

| Tham số | Mặc định | Ý nghĩa |
|---|---|---|
| **Chờ sau khi dán SĐT (s)** | `2.5` | Thời gian chờ app tra cứu và hiện kết quả trước khi chụp màn hình kiểm tra. |
| **Nghỉ giữa 2 lần thuê (s)** | `3.2` | Khoảng nghỉ tối thiểu giữa 2 lần gọi `POST /v1/rentals` (nên giữ `>= 3.2s` vì ViOTP giới hạn 15 lần liên tiếp nếu dưới `3s`). |
| **Chờ khi chạm waiting_limit (s)** | `15` | Thời gian nghỉ trước khi thuê lại nếu số lượt đang chờ mã đồng thời đạt trần của tài khoản. |
| **Chờ khi hết tiền (phút)** | `7` | Khi gặp `insufficient_balance`, tool tạm nghỉ đếm ngược để các số cũ hết hạn (4–7 phút) và tự hoàn tiền rồi chạy tiếp. |
| **Ngưỡng khớp lỗi (0-1)** | `0.78` | Độ tương đồng tối thiểu để kết luận đang hiện thông báo lỗi. |
| **Gõ từng số thay vì dán (Ctrl+V)** | Tắt | Bật tùy chọn này nếu cửa sổ giả lập Android không nhận tổ hợp phím `Ctrl+V`. |

---

## Lưu ý bảo mật

* **Tuyệt đối không chia sẻ hoặc đẩy lên GitHub** các file sau (đã được cấu hình sẵn trong `.gitignore`):
  * `.env` — chứa `VIOTP_API_TOKEN` của riêng bạn.
  * `config.json` — lưu tọa độ màn hình và cấu hình cục bộ (tool **không** lưu API Token trong file này).
  * `history.csv` — nhật ký các số điện thoại đã kiểm tra trên máy bạn.

---

## Xử lý sự cố & Lưu ý khi dùng với LDPlayer / giả lập Android

* **LDPlayer không nhận `Ctrl+A` / `Ctrl+V` hoặc không click được:**
  1. **Chạy tool với quyền Administrator:** LDPlayer mặc định chạy dưới quyền Admin, nên Windows sẽ chặn app chạy quyền thường gửi phím/chuột vào LDPlayer. Hãy mở tool bằng file **`run_admin.bat`** (hoặc chuột phải vào `run.bat` → **Run as administrator**).
  2. **Nếu vẫn không dán được `Ctrl+V` (hoặc LDPlayer chưa đồng bộ clipboard):** Tick vào ô **Gõ từng số thay vì dán (Ctrl+V)** ở mục 3 — tool sẽ tự xóa sạch số cũ và gõ phím số trực tiếp vào LDPlayer.
* **Nhận diện sai trên độ phân giải / mức phóng to (DPI) khác:** Cho app hiện sẵn khung thông báo lỗi, bấm **Chụp lại ảnh mẫu lỗi** để cắt lại trực tiếp mẫu trên màn hình máy của bạn, sau đó bấm **Test nhận diện ngay** để kiểm tra `score`.
* **App phản hồi chậm chưa kịp hiện thông báo:** Tăng **Chờ sau khi dán SĐT (s)** từ `2.5` lên `3.5` hoặc `4.0`.
