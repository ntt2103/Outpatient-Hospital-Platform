# Nghiệm thu người dùng theo NFR-CH-05

**Trạng thái hiện tại** `NOT_RUN` cho yêu cầu `NFR-CH-05`, tiêu chí `AC-BLD-NFR-05` và ca `TC-BLD-NFR-05`.

## Chuẩn bị cho người tổ chức

- Chọn 10 người đại diện, mỗi vai trò 2 người. Vai trò gồm lễ tân, bác sĩ, cận lâm sàng, thu ngân và quản lý hoặc quản trị. Cấp tài khoản QA đúng vai trò và phạm vi khoa. Người thử đăng nhập bằng tài khoản được giao.
- Chạy seed trên một Docker Compose project QA riêng. Chỉ dùng dữ liệu mô phỏng và xuất phiếu giao việc tương ứng cho từng người, gồm mã bệnh nhân hoặc lượt, số tiền, dữ liệu nháp và lý do nghiệp vụ khi cần. Chuẩn bị hai bộ dữ liệu tương đương cho mỗi vai trò để thao tác của người trước không ảnh hưởng người sau.
- Ghi mã commit, phiên bản trình duyệt, kích thước màn hình và mã bộ dữ liệu. Dùng mã người thử từ `P01` đến `P10`. Ghi kết quả thực tế ngay khi kết thúc từng tác vụ.

## Phiếu giao việc

Người quan sát đưa tên tác vụ và dữ liệu đầu vào. Người thử tự tìm cách thao tác. Nếu cần người quan sát chỉ cách làm, ghi tác vụ đó là chưa đạt.

| Vai trò | Tác vụ 1 | Tác vụ 2 | Tác vụ 3 |
| --- | --- | --- | --- |
| Lễ tân | Tìm hồ sơ bệnh nhân theo mã được giao và xác nhận đúng ngày sinh. | Tiếp nhận một lượt với phòng, bác sĩ và lý do được giao. | Tra hàng chờ của phòng và đọc đúng số thứ tự vừa cấp. |
| Bác sĩ | Mở lượt đang chờ được giao và bắt đầu khám. | Lưu nháp hồ sơ từ bộ dữ liệu khám mô phỏng. | Gửi phiếu gồm các dịch vụ được giao và xác nhận rằng phiếu đã chuyển trạng thái. |
| Cận lâm sàng | Tìm và nhận mục đang chờ trong khoa được giao. | Lưu nháp kết quả và gửi duyệt. | Tải lại và đối chiếu mã mục, nội dung nháp và trạng thái chờ duyệt. |
| Thu ngân | Tìm lượt và đọc đúng số dư trước thu. | Ghi khoản thu theo số tiền và phương thức trên phiếu giao việc. | Mở bản in phiếu thu và đối chiếu mã lượt, số tiền và số dư còn lại. |
| Quản lý | Lọc dashboard theo kỳ, phòng và bác sĩ được giao. | Mở vấn đề đối chiếu của lượt trên danh sách và xác nhận đúng mã. | Xem báo cáo tài chính của kỳ và đọc đúng ghi nhận thu ròng. |

## Phiếu ghi kết quả

Ghi `Đạt` cho tác vụ có kết quả đúng và hoàn tất không cần hướng dẫn. Ghi `Chưa đạt` và mô tả vướng mắc nếu thực hiện sai, dừng giữa chừng hoặc cần chỉ cách thao tác. Một người được tính đạt khi hoàn tất cả 3 tác vụ. Tiêu chí đạt là ít nhất 9/10 người.

| Mã người thử | Vai trò | Tác vụ 1 | Tác vụ 2 | Tác vụ 3 | Cả 3 đạt | Bằng chứng hoặc vướng mắc |
| --- | --- | --- | --- | --- | --- | --- |
| P01 | Lễ tân | | | | | |
| P02 | Lễ tân | | | | | |
| P03 | Bác sĩ | | | | | |
| P04 | Bác sĩ | | | | | |
| P05 | Cận lâm sàng | | | | | |
| P06 | Cận lâm sàng | | | | | |
| P07 | Thu ngân | | | | | |
| P08 | Thu ngân | | | | | |
| P09 | Quản lý | | | | | |
| P10 | Quản lý | | | | | |
