# Quản lý khám ngoại trú

Bản nền v0.1 cho đồ án Công nghệ phần mềm. Ứng dụng theo dõi một lượt từ tiếp nhận, khám, chỉ định và trả kết quả cận lâm sàng, kê đơn, thu phí đến đóng lượt.

## Chạy trên Windows

Cần Docker Desktop với Docker Compose. Từ PowerShell tại thư mục `CNPM`:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d --wait
```

Mở [ứng dụng](http://localhost:8088). Tài khoản đầu tiên là `admin`, dùng mật khẩu `CLINIC_ADMIN_PASSWORD` trong `.env`. Đặt giá trị đó trước lần khởi tạo đầu tiên. Mật khẩu tài khoản đã tồn tại được quản lý trong ứng dụng. Người dùng đổi mật khẩu từ menu tài khoản. Quản trị viên dùng **Đặt lại mật khẩu** trong danh sách tài khoản để cấp mật khẩu tạm. Tài khoản nhân viên mới hoặc vừa được đặt lại phải đổi mật khẩu trước khi sử dụng các chức năng nghiệp vụ.

Lần chạy đầu chỉ tạo các bảng, vai trò hệ thống và quản trị viên. Hồ sơ bệnh nhân, lượt khám, danh mục, kết quả và giao dịch đều trống. Để chạy thử một lượt, tạo khoa, phòng, giá và các tài khoản cần thiết. Dùng tài khoản **Quản lý** để phân công bác sĩ tại từng phòng. Luồng CLS cần thêm dịch vụ và nhân viên cùng khoa thực hiện. Gán quyền **Xác nhận kết quả CLS** cho người duyệt. Luồng kê đơn cần danh mục thuốc của nhóm.

| Vai trò | Công việc |
|---|---|
| Lễ tân | Tìm hoặc tạo hồ sơ, xử lý nghi trùng, đưa lượt mới vào hàng chờ, đổi phân công và hủy trước khi khám |
| Bác sĩ | Xử lý lượt được giao, lưu và xác nhận hồ sơ khám, chỉ định CLS, kê đơn, kiểm tra điều kiện đóng lượt |
| Nhân viên CLS | Nhận mục, yêu cầu bổ sung, nhập kết quả và tệp. Xác nhận và thu hồi theo quyền được gán |
| Thu ngân | Kiểm tra giá theo nguồn, ghi nhận nhiều lần thu, in chứng từ và xử lý vấn đề đối chiếu |
| Quản trị viên | Tạo, khóa, gán vai trò tài khoản, cấu hình danh mục và tra nhật ký quản trị |
| Quản lý | Theo dõi tiến độ và xem báo cáo tổng hợp theo ngày, khoa |

[OpenAPI](http://localhost:8088/api/docs) · [Thiết kế bản nền](docs/thiet-ke-base.md) · [Tích hợp BTL_DW](docs/integration-dw.md) · [Truy vết yêu cầu và kiểm thử](docs/requirements_matrix.csv)

```powershell
docker compose ps --all
docker compose logs api migrate web
docker compose down
```

`down` giữ volume dữ liệu. Dịch vụ `migrate` áp dụng Alembic và khởi tạo hệ thống khi triển khai. Thông tin kết nối, cổng và cấu hình HTTPS được đặt trong `.env`. Mặc định ứng dụng chỉ lắng nghe trên máy cục bộ. Khi dùng HTTPS đặt `CLINIC_SECURE_COOKIE=true` và `CLINIC_PUBLIC_ORIGIN` bằng URL gốc.

## Phát triển và kiểm thử

Backend dùng Python 3.14, FastAPI, SQLAlchemy, Alembic và PostgreSQL 16. Frontend dùng Node.js 24, React, TypeScript, Vite và Ant Design.

```powershell
docker compose up -d db --wait
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Get-Content .env | Where-Object { $_ -match '^CLINIC_[A-Z_]+=' } | ForEach-Object {
    $key, $value = $_.Split('=', 2)
    [Environment]::SetEnvironmentVariable($key, $value, 'Process')
}
Set-Location backend
..\.venv\Scripts\python.exe -m alembic upgrade head
..\.venv\Scripts\python.exe -m app.seed
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000 --no-access-log
```

Trong một cửa sổ PowerShell khác ở `frontend`, chạy `npm ci` và `npm run dev`. Vite chuyển tiếp API sang cổng 8000.

Chạy `python -m ruff check .` và `python -m pytest -q` trong `backend`. Đặt `CLINIC_TEST_ADMIN_DSN` thành URI `postgresql://` của PostgreSQL kiểm thử với quyền tạo database. Pytest tạo database tạm riêng và xóa sau mỗi kịch bản. Lệnh `npm run build` kiểm tra kiểu và build frontend.

Để kiểm thử qua trình duyệt, chạy một bản Compose riêng với tên dự án, cổng web, cổng DB và mật khẩu dành cho kiểm thử. Trong `frontend`, đặt `CLINIC_E2E_URL` đến bản đó, `CLINIC_E2E_ADMIN_PASSWORD` theo mật khẩu quản trị và chạy `npm run test:e2e`. Playwright dùng Chromium đã cài bằng `npx playwright install chromium`, hoặc dùng Chrome có sẵn nếu đặt `CLINIC_E2E_CHROMIUM` thành đường dẫn trình duyệt. Bài kiểm thử tự tạo hồ sơ và giao dịch trong bản kiểm thử.

## Dữ liệu mô phỏng

Dùng project Compose và cổng riêng cho demo. Đặt `CLINIC_ADMIN_PASSWORD` theo mật khẩu quản trị của project đó và `CLINIC_DEMO_PASSWORD` dài 12–120 ký tự. Script kết nối qua API cục bộ và tạo dữ liệu giả theo các luồng nghiệp vụ.

```powershell
python scripts/clinic_demo.py --url http://127.0.0.1:18090
```

Tài khoản demo gồm `demo-reception`, `demo-doctor-a`, `demo-tech-b`, `demo-approver-b`, `demo-cash-a` và `demo-manager`. Tài khoản `demo-locked` đã khóa. Bác sĩ `demo-doctor-c` chưa được phân công phòng. Chạy lại script với cùng mật khẩu để tiếp tục bộ kịch bản hiện có. Để tạo bộ 1.000 bệnh nhân benchmark, dùng `--benchmark` với URL của một project cục bộ riêng.

Trong project benchmark riêng, nạp tiếp 3.000 lượt, 6.000 khoản phí và 3.000 bản kết quả. Bộ đo chạy 20 phiên nền, làm nóng 5 request mỗi nhóm và lưu từng mẫu HTTP vào JSON. Thay tên project và cổng theo bản Compose đã dựng.

```powershell
python scripts/clinic_demo.py --url http://127.0.0.1:18091 --benchmark
Get-Content -Raw -Encoding UTF8 scripts/clinic_benchmark.sql | docker compose -p cnpm-benchmark exec -T db psql -X -U clinic -d clinic -v ON_ERROR_STOP=1
python scripts/clinic_benchmark.py --url http://127.0.0.1:18091 --output .local/benchmark.json
```

## Tra cứu thao tác đã lưu

Với thao tác có `Idempotency-Key`, gửi lại cùng khóa và dữ liệu để nhận kết quả đã commit. Server trả `Idempotency-Replayed: true` khi dùng lại kết quả cũ. Header `Idempotency-Operation` cung cấp tên thao tác chuẩn, ví dụ `payments.create:125`.

Sau mất kết nối, tài khoản đã gửi request có thể tra `GET /api/v1/operations/{operation}/requests/{key}`. Kết quả gồm trạng thái, HTTP status ban đầu, thời điểm hoàn thành và ID tài nguyên. Nếu trả `404`, hãy tiếp tục đối chiếu hoặc thử lại đúng khóa và dữ liệu đã gửi.

API trả ID dưới dạng chuỗi thập phân để giữ chính xác khóa PostgreSQL 64 bit. Tiền, số thứ tự và phiên bản vẫn là số JSON. Client tích hợp cũ cần chuyển tiếp có thể gửi `X-Clinic-ID-Format: number`.

## Kho dữ liệu

BTL_DW có danh mục khoa và xét nghiệm có thể đối chiếu bằng mã, mart lượt đến ngoại trú để đọc lịch sử và PostgreSQL/Metabase làm đích phân tích. CNPM dùng PostgreSQL riêng cho nghiệp vụ. Kết nối và batch DW chờ cấu hình chủ động, dữ liệu mặc định lấy từ CNPM. [Kiểm kê, công thức và cách kết nối](docs/integration-dw.md)

## Sao lưu và khôi phục

Chạy từ thư mục dự án với `.env` của Compose và Python 3.12 trở lên. Trong cửa sổ sao lưu, script dừng API của project được chọn, lấy bản PostgreSQL và volume tệp, rồi khởi động lại API. Đợi kết thúc cửa sổ này trước khi chạy migration hoặc thao tác ghi trực tiếp. Dùng thư mục lưu trữ chỉ tài khoản vận hành truy cập được.

```powershell
python scripts/clinic_backup.py backup --project cnpm-outpatient --directory D:\CNPM-backups
```

Khôi phục vào một project mới và chọn hai cổng trống. Thay `clinic-YYYYMMDDTHHMMSSZ` bằng tên thư mục bản sao. Script kiểm tra SHA-256, phiên bản và số hồ sơ, xác minh tệp trên volume mới, thu hồi các phiên đăng nhập đã lưu, chờ health check của Compose và đối chiếu liên kết nghiệp vụ trước khi báo thành công.

```powershell
python scripts/clinic_backup.py restore --project cnpm-restore --directory D:\CNPM-backups\clinic-YYYYMMDDTHHMMSSZ --db-port 55443 --web-port 8089
```

Để chạy hằng ngày, giữ tiến trình sau chạy trên máy vận hành với môi trường Python có `tzdata`. Lịch chạy lúc 02:00 giờ Việt Nam và giữ tối đa bảy bản ngày cùng bốn bản tuần cũ hơn. Lưu thêm bản mã hóa trên thiết bị hoặc nơi lưu trữ riêng để phục hồi khi mất máy.

Sau mỗi bản sao theo lịch, chương trình dọn tệp tạm và các tệp tải lên đã quá 24 giờ mà PostgreSQL chưa tham chiếu. Tệp gắn với hồ sơ lịch sử vẫn được giữ.

```powershell
.\.venv\Scripts\python.exe scripts/clinic_backup.py schedule --project cnpm-outpatient --directory D:\CNPM-backups
```

Nếu máy triển khai có Task Scheduler, cron hoặc systemd timer, đặt lịch hằng ngày lúc 02:00 theo giờ Việt Nam và dùng lệnh `daily` để chương trình kết thúc sau mỗi lần chạy. Dùng cùng tên project và thư mục lưu khi kiểm tra `check-rpo`. Phép kiểm xác minh SHA-256 của hai tệp trong bản sao mới nhất và trả mã lỗi nếu chưa có bản sao, checksum sai hoặc tuổi bản sao vượt 24 giờ.

```powershell
python scripts/clinic_backup.py daily --project cnpm-outpatient --directory D:\CNPM-backups
python scripts/clinic_backup.py check-rpo --project cnpm-outpatient --directory D:\CNPM-backups
```

Ghi lại kết quả kiểm tra trên máy triển khai và định kỳ chạy khôi phục thử để nghiệm thu RPO và RTO.

Để đối chiếu mã trùng và liên kết sai lượt trên cơ sở dữ liệu đã khôi phục, chạy lệnh sau với tên project khôi phục. Lệnh chỉ đọc và xuất số lượng sai lệch theo từng quy tắc. Mã thoát khác 0 khi phát hiện sai lệch.

```powershell
docker compose -p cnpm-restore exec -T api python -m app.integrity
```
