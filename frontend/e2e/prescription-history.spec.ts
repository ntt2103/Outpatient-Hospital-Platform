import { expect, test } from '@playwright/test'
import type { Encounter, MedicalRecord, Prescription } from '../src/types'
import { acceptanceApi, confirmDialog, setupAcceptance } from './acceptance-fixtures'

test('REQ-RX-05 · bỏ nháp, thay thế, hủy đơn sau chốt và in bản lịch sử', async ({ page }) => {
  const { encounter, medication, medicationName } = await setupAcceptance(page)
  const visit = `/encounters/${encounter.id}`
  const original = await acceptanceApi<Prescription>(page, `${visit}/prescriptions`, 'POST', { items: [{
    medication_id: medication.id, dose: 'Liều bản gốc', route: 'Đường uống', frequency: 'Mỗi ngày', duration_days: 3, quantity: 3,
  }] })
  await acceptanceApi(page, `/prescriptions/${original.id}/confirm`, 'POST', { expected_version: original.version })

  async function openPrescriptions() {
    await page.goto(`/#/doctor/${encounter.id}`)
    await page.getByRole('tab', { name: 'Đơn thuốc', exact: true }).click()
  }

  const dialog = page.getByRole('dialog')
  const row = (revision: number) => page.locator('article').filter({ has: page.getByRole('heading', { name: new RegExp(`Lần ${revision}\\b`) }) })
  await openPrescriptions()
  await row(1).getByRole('button', { name: 'Tạo đơn thay thế', exact: true }).click()
  await dialog.getByLabel('Lý do', { exact: true }).fill('Kiểm thử bỏ nháp thay thế')
  await confirmDialog(page)
  await expect(row(2).getByText('Bản nháp', { exact: true })).toBeVisible()
  await expect(row(1).getByText('Đã xác nhận', { exact: true })).toBeVisible()

  await row(2).getByRole('button', { name: 'Bỏ đơn nháp', exact: true }).click()
  await dialog.getByLabel('Lý do', { exact: true }).fill('Giữ nguyên đơn đang hiệu lực')
  await confirmDialog(page)
  await expect(row(2).getByText('Đã bỏ nháp', { exact: true })).toBeVisible()
  await expect(row(1).getByText('Đã xác nhận', { exact: true })).toBeVisible()

  await row(1).getByRole('button', { name: 'Tạo đơn thay thế', exact: true }).click()
  await dialog.getByLabel('Lý do', { exact: true }).fill('Kiểm thử điều chỉnh liều')
  await confirmDialog(page)
  await row(3).getByRole('button', { name: 'Sửa đơn', exact: true }).click()
  await dialog.getByRole('textbox', { name: /^Liều dùng/ }).fill('Liều bản thay thế')
  await confirmDialog(page, 'Lưu đơn nháp')
  await expect(row(1).getByText('Đã xác nhận', { exact: true })).toBeVisible()
  await row(3).getByRole('button', { name: 'Xác nhận đơn', exact: true }).click()
  await confirmDialog(page)
  await expect(row(1).getByText('Đã thay thế', { exact: true })).toBeVisible()
  await expect(row(3).getByText('Đã xác nhận', { exact: true })).toBeVisible()

  await row(1).getByRole('button', { name: 'In đơn', exact: true }).click()
  await dialog.getByRole('link', { name: 'Mở trang in' }).click()
  await expect(page).toHaveURL(new RegExp(`/print/prescriptions/${original.id}$`))
  await expect(dialog.getByText(/BẢN LỊCH SỬ/)).toBeVisible()
  await expect(dialog.getByText('Đã thay thế', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('cell', { name: new RegExp(medicationName) })).toBeVisible()
  await expect(dialog.getByRole('cell', { name: /Liều bản gốc/ })).toBeVisible()
  await expect(dialog.getByRole('cell', { name: /Liều bản thay thế/ })).toHaveCount(0)

  const record = await acceptanceApi<MedicalRecord>(page, `${visit}/medical-record/draft`, 'PUT', {
    symptoms: 'Triệu chứng mô phỏng', exam_notes: 'Nội dung khám QA',
    diagnoses: [{ description: 'Chẩn đoán kiểm thử', is_primary: true }], conclusion: 'Kết luận kiểm thử', disposition: 'COMPLETED',
  })
  const latest = await acceptanceApi<Encounter>(page, visit)
  const closed = await acceptanceApi<Encounter>(page, `${visit}/clinical-confirmation`, 'POST', {
    draft_version_id: record.draft!.id, expected_encounter_version: latest.version, result_version_ids: [],
  })
  expect(closed.status).toBe('COMPLETED')

  await openPrescriptions()
  await row(3).getByRole('button', { name: 'Hủy đơn', exact: true }).click()
  await dialog.getByLabel('Lý do', { exact: true }).fill('Hủy sau khi đã chốt để rà soát')
  await confirmDialog(page)
  await expect(row(3).getByText('Đã hủy', { exact: true })).toBeVisible()
  await expect(row(3).getByText(/Hủy sau khi đã chốt để rà soát/)).toBeVisible()
  await expect(page.locator('.identity-tags')).toContainText('Đang khám')
  const reopened = await acceptanceApi<Encounter>(page, visit)
  expect(reopened.needs_clinical_review).toBe(true)
})
