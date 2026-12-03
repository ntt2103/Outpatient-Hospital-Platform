# Thiết kế bản nền v0.1

Dựa trên `CNPM_Implementation_Base_v0.1.md`, sử dụng nhóm mã ở SRS D.1/D.2. Trạng thái và mô hình giá là quyết định tạm để nhóm có thể chạy thử trước khi duyệt nghiệp vụ.

## Luồng và ranh giới dữ liệu

```mermaid
flowchart LR
    R[Lễ tân] --> E[Lượt khám]
    E --> C[Hồ sơ khám]
    C --> X[Chỉ định CLS]
    X --> K[Kết quả có phiên bản]
    K --> C
    C --> D[Đơn thuốc]
    E --> P[Phí khám]
    X --> P2[Phí CLS khi gửi phiếu]
    P --> T[Thu ngân]
    P2 --> T
    T --> H[Bác sĩ đóng lượt]
    E --> A[(PostgreSQL CNPM)]
    A -. tổng hợp theo ngày .-> W[(BTL_DW, tùy chọn)]
```

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> WAITING
    RECEIVED --> CANCELLED
    WAITING --> CANCELLED
    WAITING --> IN_EXAM
    IN_EXAM --> WAITING_CLS
    WAITING_CLS --> IN_EXAM
    IN_EXAM --> CLINICAL_DONE
    CLINICAL_DONE --> COMPLETED
```

Khóa của lượt nối hồ sơ khám, đơn, phiếu, phí và giao dịch. Các mục CLS nối tới phiếu và dịch vụ, mỗi bản kết quả nối với một mục. Bảng phiên bản lưu bản nháp và lịch sử. PostgreSQL áp dụng ràng buộc duy nhất để mỗi mục có tối đa một kết quả đang hiệu lực và mỗi sự kiện nguồn tạo tối đa một khoản phí. Xem DDL phiên bản [0001](../backend/migrations/versions/0001_clinic_transactional_schema.py).

## Quy tắc của bản nền

- Một giao dịch tiếp nhận walk-in ghi lịch sử tiếp nhận, cấp số thứ tự theo phòng và ngày Việt Nam, chụp phí khám và đưa lượt vào hàng chờ. Hàng chờ chỉ nhận thêm lượt mới khi bệnh nhân đã xong lượt đang xử lý ở cùng phòng. Các lượt cũ ghi trùng được giữ để tiếp tục xử lý. Đổi phòng trước thu cấp số mới và cập nhật phí hiện hành cùng lịch sử giá.
- Bác sĩ đọc lượt được giao. Nhân viên CLS đọc mục đã gửi của bộ phận và nhập nháp theo phân công. Thu ngân thấy nhận diện tối thiểu và dữ liệu tài chính. Quản lý đọc số liệu tổng hợp. API kiểm tra quyền trong từng yêu cầu.
- Nếu bác sĩ phụ trách đã bị khóa hoặc thu hồi vai trò, lễ tân có thể bàn giao lượt đang xử lý cho bác sĩ khác cùng khoa. Lượt giữ phòng, số thứ tự và hồ sơ đã ghi. Nhật ký lưu lý do bàn giao.
- Nhân viên có quyền xác nhận CLS có thể tiếp quản mục đang xử lý trong cùng bộ phận khi người được giao đã mất quyền truy cập. Lượt giữ phí, thời điểm tiếp nhận và bản nháp trước đó.
- Phiếu CLS mới tạo một khoản phí cho mỗi mục ngay khi gửi. Mục đã gửi từ bản cũ mà chưa có phí tiếp tục áp dụng giá lúc tiếp nhận vì cơ sở dữ liệu cũ chưa lưu giá tại thời điểm gửi.
- Lượt có thể thu từng phần trước khi chuyên môn hoàn tất và trong lúc có vấn đề đối chiếu mở. Sau lần thu đầu tiên, đề nghị sửa hoặc hủy khoản phí tạo vấn đề đối chiếu. Quản lý tra cứu vấn đề theo loại, trạng thái và ngày mở, rồi chốt đối chiếu sau khi số dư của lượt về 0. Vấn đề mới trên lượt đã hoàn tất mở lại phần tài chính và giữ xác nhận chuyên môn.
- Đóng lượt cần hồ sơ khám xác nhận, phiếu/mục CLS đã xử lý, đơn hết nháp, số dư bằng 0 và các vấn đề đối chiếu đã xử lý. Phiên bản kết quả hiệu lực tiếp tục được dùng cho đến lúc xác nhận bản thay thế hoặc thu hồi bản hiện tại.
- Tệp CLS dùng kho cục bộ riêng, với giới hạn 5 MB và định dạng PDF, PNG hoặc JPEG. Tải tệp qua API được phân quyền. Sao lưu kèm volume tệp nếu đã có kết quả đính kèm.
- Mã thao tác lặp dùng cùng giao dịch với thay đổi nghiệp vụ. Các lệnh cập nhật kiểm tra version, các lệnh phát sinh phí/thu tiền khóa lượt để tuần tự hóa. Nhật ký lưu tác nhân, thời điểm, trạng thái và trường thay đổi phù hợp với từng vai trò.

## Mức kiểm chứng

[Bảng truy vết theo nhóm yêu cầu](coverage.csv) liên kết module và ca kiểm thử của bản nền. Ngưỡng hiệu năng và khả dụng, kiểm thử nhiều trình duyệt, RPO/RTO, và nghiệm thu chính thức cần bằng chứng riêng.

Đã chạy 9 ca pytest trên PostgreSQL 16 và 2 ca Playwright trên Chromium. Ca trình duyệt đi qua tiếp nhận, khám, hai mục CLS, đính kèm PDF, thu phí, xem trước chứng từ, đóng lượt và báo cáo. Ca còn lại kiểm tra điều hướng quản trị ở chiều rộng 390 px. Các ca chạy trên cơ sở dữ liệu kiểm thử riêng.

Khi sao lưu, lưu bản `pg_dump` của database `clinic` cùng nội dung volume `clinic-files`. Trong khoảng lấy hai bản sao, dừng luồng ghi của API để giữ tệp và metadata nhất quán. Dùng volume và database mới khi thử khôi phục.
