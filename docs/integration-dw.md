# Đối chiếu kho dữ liệu BTL_DW

Đối chiếu dựa trên DDL, migration, bộ sinh dữ liệu và mã batch tại thư mục `BTL_DW`. Bản CNPM khởi tạo với danh mục và dữ liệu nghiệp vụ trống. Trang Báo cáo quản lý đọc dữ liệu từ PostgreSQL của CNPM. Đọc lịch sử BTL_DW và xuất tổng hợp CNPM là hai tùy chọn cấu hình riêng.

## Thành phần có thể dùng lại

| Thành phần kiểm tra | Cách sử dụng trong CNPM |
|---|---|
| Danh mục khoa và loại xét nghiệm | Có thể tham khảo mã và tên từ `public.departments` và `public.lab_test_types` khi nhóm tạo danh mục. Bộ sinh hiện dùng `DEP-xx` và `TEST-xxx`. Các mã này có thể nhập thủ công để thuận tiện đối chiếu sau này. Đơn giá, phòng và phạm vi vai trò được thiết lập trong CNPM. [Khoa](../../BTL_DW/src/data_sources/department_catalog.py) · [Xét nghiệm](../../BTL_DW/src/data_sources/generator/lab_catalog.py) · [Bộ sinh hiện hành](../../BTL_DW/src/data_sources/generator/phase5.py) |
| `public.patients` và `public.doctors` | Schema nguồn cũ giữ mã, trường nhân khẩu học và khóa tham chiếu. CNPM cần tên, liên hệ và phát hiện hồ sơ nghi trùng, còn bác sĩ gắn với tài khoản phân quyền và phòng. Khóa nghiệp vụ do CNPM cấp độc lập. [DDL nguồn](../../BTL_DW/sql/design/source_schema_draft.sql) · [Migration tiếp nhận](../../BTL_DW/sql/migrations/013_booking_reception.sql) |
| `dw.fact_encounter`, một lượt ngoại trú hoặc một đợt nội trú | Có thể đọc `mart.outpatient_arrivals_daily` để xem lượt ngoại trú có check-in trong bộ dữ liệu lịch sử. Mart `outpatient_daily` đếm theo ngày bắt đầu khám và tiêu chí đủ điều kiện của kho. CNPM đếm lượt theo ngày tiếp nhận, bỏ lượt hủy và giữ trạng thái chờ CLS/hoàn tất chuyên môn riêng. [Fact và mart lượt khám](../../BTL_DW/sql/migrations/007_phase5_warehouse.sql) · [Mart lượt đến](../../BTL_DW/sql/migrations/016_clinical_analytics.sql) |
| `dw.fact_lab_order`, một chỉ định xét nghiệm | Grain gần với một mục xét nghiệm trên phiếu CNPM. Kho cũ tính thời gian từ chỉ định đến kết quả và nhóm theo khoa chỉ định. CNPM tính từ nhận thực hiện tới xác nhận đầu tiên và nhóm theo khoa thực hiện. Hai số liệu có định nghĩa riêng. CNPM quản lý cả phiếu nhiều mục, kết quả điều chỉnh và các loại CLS khác. [Fact xét nghiệm](../../BTL_DW/sql/design/warehouse_schema_draft.sql) · [Mart xét nghiệm](../../BTL_DW/sql/migrations/019_outpatient_lab_analytics.sql) |
| `dw.fact_appointment`, `dw.fact_bed_assignment`, `dw.fact_bed_snapshot_daily` | Theo dõi lịch hẹn, từng khoảng cấp giường và mỗi giường theo ngày. Ba fact thuộc các quy trình lịch hẹn và nội trú ngoài phạm vi bản ngoại trú hiện tại. [Danh mục và grain của fact](../../BTL_DW/README.md) |
| Các dimension và bridge khám bệnh | Dùng mã khoa để đối chiếu danh mục. Các khóa surrogate, lịch sử SCD Type 2 của bác sĩ và các bridge gắn bác sĩ/chẩn đoán thuộc mô hình phân tích sẵn có của kho. [Thiết kế chiều](../../BTL_DW/sql/design/warehouse_schema_draft.sql) · [SCD và bridge](../../BTL_DW/sql/migrations/007_phase5_warehouse.sql) |
| PostgreSQL kho, Metabase và cơ chế batch | Dùng PostgreSQL sẵn có làm đích cho schema `cnpm_analytics`. Có thể cấp quyền đọc schema này cho Metabase. Batch `hospital_batch` hiện lấy schema nguồn cũ, kiểm tra tính nhất quán và đối chiếu watermark `updated_at`/PK nên luồng CNPM có lệnh đồng bộ riêng. [Batch hiện có](../../BTL_DW/src/batch_pipeline/jobs/batch.py) · [Quyền đọc mart](../../BTL_DW/src/operations/foundation.py) |

## Các chỉ số báo cáo

Ngày báo cáo theo `Asia/Ho_Chi_Minh`. Số lượt, trạng thái chờ và hoàn tất theo ngày tiếp nhận và khoa của phòng khám hiện được phân công. Chờ khám tính từ thời điểm tiếp nhận đến bắt đầu khám. Số mục CLS đếm từ phiếu đã gửi, ghi riêng số mục hủy và số mục có kết quả còn hiệu lực. Thời gian xử lý CLS tính từ lúc nhận đến xác nhận lần đầu và ghi theo ngày gửi phiếu, kể cả khi kết quả sau đó được chỉnh sửa. Tiền thực thu tính theo ngày giao dịch và khoa của lượt khám.

SQL tổng hợp dùng ngày và mã khoa làm grain. Số tiền theo VND. Mỗi thời lượng có tổng số giây và mẫu số, nhờ đó trung bình theo nhiều ngày hoặc nhiều khoa được tính từ tổng thành phần. View nguồn chỉ chứa ngày, danh mục khoa và số liệu tổng hợp.

## Đọc báo cáo lịch sử khi nhóm cần

Đặt `CLINIC_DW_READ_DSN` thành chuỗi kết nối PostgreSQL của một tài khoản đọc trong kho, ví dụ tài khoản `hospital_reporter`. Tài khoản cần `SELECT` trên `mart.outpatient_arrivals_daily` và có thể đọc `mart.pipeline_health` để lấy thời điểm batch thành công gần nhất. Lịch sử hiển thị theo khoảng ngày đang chọn. Chọn khoảng ngày nằm trong bộ dữ liệu của kho để có số liệu.

Khi chạy CNPM trong Docker, tên máy chủ trong DSN phải phân giải được từ container API. Một lựa chọn là mạng Docker chung với dịch vụ `postgres-dwh`. Khi chạy API trên máy Windows bên ngoài Docker, lấy địa chỉ và cổng từ cấu hình BTL_DW, mặc định cổng kho là `56433`. Giữ chuỗi kết nối chứa mật khẩu trong cấu hình local của từng nhóm.

## Đồng bộ bản tổng hợp sau khi có dữ liệu test

Chạy hai lệnh dưới từ thư mục `backend` với môi trường Python của CNPM. `CLINIC_DW_WRITE_DSN` trỏ tới kho đã chọn. `CLINIC_ETL_SOURCE_DSN` trỏ tới cơ sở dữ liệu giao dịch của CNPM bằng tài khoản chỉ đọc.

```powershell
# Đặt biến môi trường CLINIC_DW_WRITE_DSN và CLINIC_ETL_SOURCE_DSN cho phiên này.
python -m app.dw_sync init
python -m app.dw_sync sync
```

`init` chạy một lần bằng tài khoản có quyền tạo schema trong kho hoặc đã sở hữu schema `cnpm_analytics`. Các lần `sync` chỉ cần quyền `USAGE` trên schema này và `SELECT, INSERT, UPDATE, DELETE` trên các bảng tổng hợp. Phần cấp quyền bên nguồn có thể dùng mẫu dưới cho tài khoản `cnpm_etl_reader` đã được tạo. Cấp quyền kết nối vào đúng database trong môi trường test nếu cần.

```sql
GRANT USAGE ON SCHEMA public TO cnpm_etl_reader;
GRANT SELECT ON public.clinic_outpatient_daily, public.analytics_dataset,
    public.analytics_dirty_days TO cnpm_etl_reader;
```

Để trình đọc báo cáo xem được bản đã đồng bộ, cấp `USAGE` trên schema `cnpm_analytics` và `SELECT` trên ba bảng cho tài khoản đọc. Có thể dùng cùng quyền đó cho Metabase. Mã nguồn sinh một UUID riêng cho mỗi database CNPM, vì vậy nhiều cơ sở dữ liệu test có thể xuất đến cùng kho và truy vấn theo `source_id`.

Giao dịch CNPM tăng revision của từng ngày bị ảnh hưởng. Batch đọc một snapshot nhất quán, so revision với checkpoint của kho và thay lại các dòng tổng hợp cho ngày cần cập nhật. Checkpoint và số liệu commit cùng một giao dịch. Khi chạy lại với dữ liệu nguồn giống nhau, số dòng ghi lại bằng 0. Dùng `python -m app.dw_sync sync --full` để tính lại các ngày sau khi phục hồi một bản backup nguồn. Lệnh lỗi trả mã thoát khác 0, còn giao diện kiểm tra lần cập nhật gần nhất và đánh dấu bản đồng bộ cũ khi revision khác.

Có thể gọi `sync` định kỳ bằng Airflow sau khi nhóm cấu hình hai kết nối và thử trên database test. Bản hiện tại chạy theo lệnh thủ công. Các bước tiếp nhận, khám, CLS và thu phí chạy với PostgreSQL CNPM.
