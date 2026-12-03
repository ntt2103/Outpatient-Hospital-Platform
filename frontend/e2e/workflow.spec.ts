import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { randomBytes } from 'node:crypto'

const staffPassword = `Pass-${randomBytes(12).toString('hex')}`
const temporaryPassword = `Temp-${randomBytes(12).toString('hex')}`
const activatedUsers = new Set<string>()
const adminPassword = process.env.CLINIC_E2E_ADMIN_PASSWORD!

function dialog(page: Page) {
  return page.getByRole('dialog')
}

async function submitLogin(page: Page, username: string, password: string) {
  await page.getByLabel('Tên đăng nhập', { exact: true }).fill(username)
  await page.getByLabel('Mật khẩu', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click()
}

async function login(page: Page, username: string, password = staffPassword) {
  await submitLogin(page, username, password)
  await expect(page.getByRole('button', { name: 'Tài khoản và đăng xuất' })).toBeVisible()
}

async function switchUser(page: Page, username: string, path: string) {
  await page.getByRole('button', { name: 'Tài khoản và đăng xuất' }).click()
  await page.getByText('Đăng xuất', { exact: true }).click()
  if (!activatedUsers.has(username)) {
    await submitLogin(page, username, temporaryPassword)
    await expect(page.getByRole('heading', { name: 'Đổi mật khẩu tạm' })).toBeVisible()
    await page.getByLabel('Mật khẩu hiện tại', { exact: true }).fill(temporaryPassword)
    await page.getByLabel('Mật khẩu mới', { exact: true }).fill(staffPassword)
    await page.getByRole('button', { name: 'Lưu mật khẩu mới', exact: true }).click()
    await expect(page.getByText('Đã đổi mật khẩu. Hãy đăng nhập lại bằng mật khẩu mới.')).toBeVisible()
    activatedUsers.add(username)
  }
  await login(page, username)
  await page.goto(`/#/${path}`)
}

async function choose(page: Page, label: string | RegExp, option: string, pick = 0) {
  const control = dialog(page).getByLabel(label, { exact: true }).nth(pick)
  await control.click()
  if (await control.isEditable()) await control.fill(option)
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').getByText(option, { exact: true }).last().click()
}

async function chooseSearchResult(page: Page, label: string, option: string, pick = 0) {
  const control = dialog(page).getByRole('combobox', { name: label, exact: true }).nth(pick)
  await control.fill(option)
  await expect(page.locator('.ant-select-dropdown:visible').getByText(option, { exact: true })).toBeVisible()
  await control.press('Enter')
  await expect(dialog(page).getByTitle(option, { exact: true })).toBeVisible()
}

async function clickButton(page: Page, name: string) {
  await page.getByRole('button', { name, exact: true }).click()
}

async function confirm(page: Page, text = 'Xác nhận') {
  await dialog(page).getByRole('button', { name: text, exact: true }).click()
  await expect(dialog(page)).toHaveCount(0)
}

async function post(request: APIRequestContext, csrf: string, path: string, data: object) {
  const response = await request.post(`/api/v1${path}`, {
    data, headers: { 'X-CSRF-Token': csrf, 'Idempotency-Key': randomBytes(16).toString('hex') },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}

test('tiếp nhận, khám, chỉ định hai mục, ghi thu, đóng lượt và xem báo cáo', async ({ page }, info) => {
  const suffix = randomBytes(3).toString('hex')
  const code = suffix.toUpperCase()
  const departmentName = `Khoa mẫu ${code}`
  const roomName = `Phòng mẫu ${code}`
  const doctorName = `Bác sĩ mẫu ${code}`
  const patientName = `Bệnh nhân mô phỏng ${code}`
  const medicationName = `Thuốc mô phỏng ${code}`
  const serviceNames = [`Mục mẫu A ${code}`, `Mục mẫu B ${code}`]

  await page.goto('/')
  await login(page, 'admin', adminPassword)
  await expect(page.getByRole('heading', { name: 'Danh mục phòng khám' })).toBeVisible()
  await clickButton(page, 'Thêm khoa / bộ phận')
  await dialog(page).getByLabel('Mã', { exact: true }).fill(`TEST-${code}`)
  await dialog(page).getByLabel('Tên', { exact: true }).fill(departmentName)
  await confirm(page, 'Lưu')

  const session = await (await page.request.get('/api/v1/auth/me')).json()
  const csrf = session.csrf_token
  const catalog = await (await page.request.get('/api/v1/catalog')).json()
  const department = catalog.departments.find((row: { code: string }) => row.code === `TEST-${code}`)
  expect(department?.name).toBe(departmentName)
  await post(page.request, csrf, '/catalog/rooms', {
    code: `ROOM-${code}`, name: roomName, department_id: department.id, consultation_price: 50_000, active: true,
  })
  for (const [index, name] of serviceNames.entries()) {
    await post(page.request, csrf, '/catalog/services', {
      code: `CLS${index}-${code}`, name, department_id: department.id,
      kind: 'LAB', result_kind: 'TEXT', current_price: 20_000, active: true,
    })
  }
  await post(page.request, csrf, '/catalog/medications', {
    code: `RX-${code}`, name: medicationName, strength: 'Mẫu QA', form: 'Mẫu QA', dispensing_unit: 'đơn vị',
  })
  for (const account of [
    { username: `rec-${suffix}`, roles: ['RECEPTION'], display_name: `Lễ tân mẫu ${code}` },
    { username: `doc-${suffix}`, roles: ['DOCTOR'], display_name: doctorName, department_id: department.id },
    { username: `lab-${suffix}`, roles: ['CLS', 'CLS_CONFIRM'], display_name: `CLS mẫu ${code}`, department_id: department.id },
    { username: `cash-${suffix}`, roles: ['CASHIER'], display_name: `Thu ngân mẫu ${code}` },
    { username: `mgr-${suffix}`, roles: ['MANAGER'], display_name: `Quản lý mẫu ${code}` },
  ]) await post(page.request, csrf, '/admin/users', { ...account, temporary_password: temporaryPassword })

  await switchUser(page, `mgr-${suffix}`, 'catalog')
  await page.getByRole('textbox', { name: 'Tìm bác sĩ để phân công' }).fill(doctorName)
  await page.getByRole('row').filter({ hasText: doctorName }).getByRole('button', { name: 'Phân công phòng' }).click()
  await choose(page, /^Phòng được phân công/, roomName)
  await dialog(page).getByText(`Phân công phòng · ${doctorName}`, { exact: true }).click()
  await confirm(page, 'Lưu')

  await switchUser(page, `rec-${suffix}`, 'patients')
  await clickButton(page, 'Thêm bệnh nhân')
  const patientEditor = dialog(page)
  await patientEditor.getByRole('button', { name: 'Lưu', exact: true }).click()
  await expect(patientEditor.getByLabel('Họ tên', { exact: true })).toHaveAttribute('aria-invalid', 'true')
  await expect(patientEditor.getByText('Điền thông tin này.', { exact: true }).first()).toBeVisible()
  await dialog(page).getByLabel('Họ tên', { exact: true }).fill(patientName)
  await dialog(page).getByLabel('Ngày sinh', { exact: true }).fill('2000-01-15')
  const phone = patientEditor.getByLabel(/^Số điện thoại/)
  await phone.fill('123')
  const invalidPatient = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === '/api/v1/patients')
  await patientEditor.getByRole('button', { name: 'Lưu', exact: true }).click()
  expect((await invalidPatient).status()).toBe(422)
  await expect(phone).toHaveAttribute('aria-invalid', 'true')
  await expect(patientEditor.getByText('Số điện thoại phải có từ 8 đến 15 chữ số.', { exact: true })).toBeVisible()
  await expect(page.getByText('Đã lưu thay đổi.', { exact: true })).toHaveCount(0)
  await phone.clear()
  await patientEditor.getByRole('button', { name: /Lưu$/ }).click()
  await expect(patientEditor).toBeHidden()
  await expect(page.getByRole('heading', { name: patientName })).toBeVisible()

  await clickButton(page, 'Tạo lượt khám')
  await chooseSearchResult(page, 'Phòng khám', roomName)
  await chooseSearchResult(page, 'Bác sĩ', doctorName)
  await dialog(page).getByLabel('Lý do đến khám', { exact: true }).fill('Kịch bản kiểm thử ngoại trú')
  await confirm(page, 'Tạo lượt khám')
  await expect(page.locator('.identity-tags')).toContainText('Chờ khám')
  const encounterId = new URL(page.url()).hash.split('/')[2]

  await switchUser(page, `doc-${suffix}`, `doctor/${encounterId}`)
  await clickButton(page, 'Bắt đầu khám')
  await confirm(page)
  await clickButton(page, 'Ghi nội dung khám')
  await dialog(page).getByLabel(/^Triệu chứng/).fill('Mô tả thử')
  await dialog(page).getByLabel(/^Nội dung khám/).fill('Ghi chú mô phỏng')
  await dialog(page).getByRole('button', { name: 'Thêm chẩn đoán' }).click()
  await dialog(page).getByLabel('Chẩn đoán', { exact: true }).fill('Chẩn đoán mô phỏng')
  await dialog(page).getByLabel(/^Kết luận/).fill('Kết luận mô phỏng')
  await choose(page, /^Tình trạng kết thúc khám/, 'Đã khám xong')
  await confirm(page, 'Lưu bản nháp')
  await clickButton(page, 'Xác nhận hồ sơ')
  await confirm(page)
  await expect(page.getByText('Bản đã xác nhận', { exact: false })).toBeVisible()

  await page.getByRole('tab', { name: 'Đơn thuốc', exact: true }).click()
  await clickButton(page, 'Lập đơn thuốc')
  await choose(page, 'Thuốc', `${medicationName} · Mẫu QA`)
  for (const label of ['Liều dùng', 'Đường dùng', 'Tần suất']) {
    await dialog(page).getByRole('textbox', { name: new RegExp(`^${label}`) }).fill('Dữ liệu mô phỏng')
  }
  await dialog(page).getByRole('spinbutton', { name: /^Số ngày dùng/ }).fill('1')
  await confirm(page, 'Lưu đơn nháp')
  await clickButton(page, 'Xác nhận đơn')
  await confirm(page)
  await clickButton(page, 'In đơn')
  await dialog(page).getByRole('link', { name: 'Mở trang in' }).click()
  await expect(page).toHaveURL(/\/print\/prescriptions\/\d+$/)
  await expect(page.getByRole('heading', { name: 'Đơn thuốc ngoại trú' })).toBeVisible()
  await expect(page.getByRole('cell', { name: new RegExp(medicationName) })).toBeVisible()
  await page.goto(`/#/doctor/${encounterId}`)
  await page.getByRole('tab', { name: 'Đơn thuốc', exact: true }).click()
  await clickButton(page, 'Xác nhận bàn giao')
  await confirm(page)
  await expect(page.getByText('Đã bàn giao', { exact: true })).toBeVisible()

  await page.getByRole('tab', { name: 'Chỉ định CLS' }).click()
  await clickButton(page, 'Lập phiếu CLS')
  await chooseSearchResult(page, 'Dịch vụ', serviceNames[0])
  await dialog(page).getByRole('button', { name: 'Thêm mục', exact: true }).click()
  await chooseSearchResult(page, 'Dịch vụ', serviceNames[1], 1)
  await confirm(page, 'Lưu phiếu nháp')
  await clickButton(page, 'Gửi phiếu')
  await confirm(page)
  await expect(page.locator('.identity-tags')).toContainText('Chờ cận lâm sàng')

  await switchUser(page, `lab-${suffix}`, 'cls')
  for (const [index, name] of serviceNames.entries()) {
    await page.getByRole('row', { name: new RegExp(name) }).getByRole('link', { name: 'Mở' }).click()
    await clickButton(page, 'Nhận thực hiện')
    await confirm(page)
    await clickButton(page, 'Ghi kết quả')
    await dialog(page).getByLabel(/^Kết quả văn bản/).fill(`Kết quả mô phỏng ${index + 1}`)
    await confirm(page, 'Lưu bản nháp')
    if (index === 0) {
      await clickButton(page, 'Đính kèm tệp')
      await dialog(page).locator('input[type=file]').setInputFiles({
        name: 'kiem-thu.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
      })
      await confirm(page, 'Tải tệp lên')
      await expect(page.getByRole('link', { name: 'kiem-thu.pdf' })).toBeVisible()
    }
    await clickButton(page, 'Gửi duyệt')
    await confirm(page)
    await clickButton(page, 'Xác nhận kết quả')
    await confirm(page)
    await expect(page.getByText('Bản có hiệu lực', { exact: false })).toBeVisible()
    await page.getByRole('link', { name: 'Về danh sách chỉ định' }).click()
  }

  await switchUser(page, `doc-${suffix}`, `doctor/${encounterId}`)
  await page.getByRole('tab', { name: 'Chỉ định CLS' }).click()
  await page.getByRole('button', { name: 'Lịch sử kết quả', exact: true }).first().click()
  await expect(dialog(page).getByRole('heading', { name: /Phiên bản 1/ })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog(page)).toBeHidden()
  await clickButton(page, 'Hoàn thành chuyên môn')
  await dialog(page).getByLabel('Ghi chú rà soát', { exact: true }).fill('Đã rà soát hai kết quả mô phỏng')
  await confirm(page)
  await expect(page.locator('.identity-tags')).toContainText('Xong chuyên môn')
  await page.getByRole('tab', { name: 'Lịch sử', exact: true }).click()
  const identity = page.locator('.identity-panel')
  await expect(identity).toContainText(patientName)
  await expect(identity).toContainText('15/01/2000')
  await expect(identity).toContainText(roomName)
  await expect(identity).toContainText(doctorName)
  const clinicalHistory = page.getByRole('tabpanel')
  await clinicalHistory.getByRole('button', { name: /^LK-/ }).click()
  await expect(clinicalHistory.getByText('Kết luận mô phỏng', { exact: true })).toBeVisible()
  await expect(clinicalHistory.getByText('Kết quả mô phỏng 1', { exact: true })).toBeVisible()

  await switchUser(page, `cash-${suffix}`, `billing/${encounterId}`)
  await clickButton(page, 'Ghi nhận thu')
  await page.route(`**/api/v1/encounters/${encounterId}/payments`, async route => {
    const response = await route.fetch()
    expect(response.status()).toBe(201)
    await route.abort()
  }, { times: 1 })
  await dialog(page).getByRole('button', { name: 'Ghi nhận thu', exact: true }).click()
  await expect(dialog(page).getByText('Không thể kết nối. Hãy kiểm tra mạng và thử lại.')).toBeVisible()
  await page.reload()
  await clickButton(page, 'Tra cứu lệnh thu')
  await expect(page.getByText(/^Máy chủ đã lưu khoản thu số/)).toBeVisible()
  await expect(page.locator('.identity-tags')).toContainText('Đã thu đủ')
  await clickButton(page, 'In chứng từ')
  await expect(dialog(page).getByRole('heading', { name: 'Chứng từ thu phí ngoại trú' })).toBeVisible()
  await dialog(page).getByRole('link', { name: 'Mở trang in' }).click()
  await expect(page).toHaveURL(/\/print\/payments\/\d+$/)
  await expect(dialog(page).getByText(/Tổng phí lúc thu/)).toBeVisible()
  await dialog(page).getByRole('button', { name: 'Đóng', exact: true }).last().click()

  await switchUser(page, `doc-${suffix}`, `doctor/${encounterId}`)
  await expect(page.locator('.identity-tags')).toContainText('Hoàn tất')
  await page.screenshot({ path: info.outputPath('luot-hoan-tat-desktop.png'), animations: 'disabled' })

  await switchUser(page, `mgr-${suffix}`, 'reports')
  await expect(page.getByRole('heading', { name: 'Báo cáo ngoại trú' })).toBeVisible()
  const report = await (await page.request.get('/api/v1/reports/outpatient-summary')).json()
  expect(report.departments.find((row: { department_name: string }) => row.department_name === departmentName)?.completed).toBe(1)
  await expect(page.getByText('Kết nối kho dữ liệu đang tắt.')).toBeVisible()
})

test('giao diện quản trị điều hướng trên điện thoại và máy tính bảng', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/#/catalog')
  await expect(page.getByRole('heading', { name: 'Đăng nhập' })).toBeVisible()
  await page.screenshot({ path: info.outputPath('dang-nhap-mobile.png') })
  await login(page, 'admin', adminPassword)
  await expect(page.getByRole('heading', { name: 'Danh mục phòng khám' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await clickButton(page, 'Mở thanh điều hướng')
  const navigation = page.getByRole('navigation', { name: 'Phân hệ' })
  await expect(navigation).toBeVisible()
  await page.screenshot({ path: info.outputPath('dieu-huong-mobile.png'), animations: 'disabled' })
  await navigation.getByRole('link', { name: 'Tài khoản' }).click()
  await expect(page.getByRole('heading', { name: 'Tài khoản nhân viên' })).toBeVisible()
  await expect(navigation).toBeHidden()
  await page.screenshot({ path: info.outputPath('quan-tri-mobile.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 768, height: 1024 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(768)
  await expect(page.getByRole('heading', { name: 'Tài khoản nhân viên' })).toBeVisible()
  await page.screenshot({ path: info.outputPath('quan-tri-tablet.png'), animations: 'disabled' })
})
