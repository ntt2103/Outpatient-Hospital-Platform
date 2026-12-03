import { expect, test } from '@playwright/test'
import type { MedicalRecord } from '../src/types'
import { acceptanceApi, setupAcceptance } from './acceptance-fixtures'

test('REQ-CLIN-02 · giữ nội dung nháp, đối chiếu hai tab và cảnh báo rời trang', async ({ page, context }) => {
  const { encounter } = await setupAcceptance(page)
  const recordPath = `/encounters/${encounter.id}/medical-record`
  await page.goto(`/#/doctor/${encounter.id}`)
  await page.getByRole('button', { name: 'Ghi nội dung khám' }).click()
  const editor = page.getByRole('dialog', { name: 'Ghi nội dung khám' })
  const symptoms = editor.getByLabel('Triệu chứng')
  await symptoms.fill('Bản đang gõ ở tab thứ nhất')

  const otherTab = await context.newPage()
  const initial = await acceptanceApi<MedicalRecord>(otherTab, recordPath)
  await acceptanceApi(otherTab, `${recordPath}/draft`, 'PUT', {
    expected_version: initial.version, symptoms: 'Bản đã lưu ở tab thứ hai',
  })
  await otherTab.close()

  const save = editor.getByRole('button', { name: /Lưu bản nháp/ })
  const conflict = page.waitForResponse(response => response.request().method() === 'PUT' &&
    response.url().endsWith(`${recordPath}/draft`))
  await save.click()
  expect((await conflict).status()).toBe(409)
  await expect(save).toBeDisabled()
  await expect(symptoms).toHaveValue('Bản đang gõ ở tab thứ nhất')
  await expect(page.getByText('Đã lưu thay đổi.', { exact: true })).toHaveCount(0)

  const warning = page.getByRole('dialog').filter({ hasText: 'Nội dung chưa được lưu' })
  await editor.getByRole('button', { name: 'Quay lại' }).click()
  await warning.getByRole('button', { name: 'Tiếp tục sửa' }).click()
  await expect(warning).toBeHidden()
  await expect(editor).toBeVisible()
  await page.evaluate(() => { window.location.hash = '#/doctor' })
  await warning.getByRole('button', { name: 'Tiếp tục sửa' }).click()
  await expect(warning).toBeHidden()
  await expect(page).toHaveURL(new RegExp(`/#/doctor/${encounter.id}$`))
  await expect(symptoms).toHaveValue('Bản đang gõ ở tab thứ nhất')

  await editor.getByRole('button', { name: 'Đối chiếu bản trên máy chủ' }).click()
  await expect(editor.getByText('Bản đã lưu ở tab thứ hai', { exact: true })).toBeVisible()
  await expect(symptoms).toHaveValue('Bản đang gõ ở tab thứ nhất')
  await symptoms.fill('Nội dung đã đối chiếu ở tab thứ nhất')
  await save.click()
  await expect(editor).toBeHidden()
  const stored = await acceptanceApi<MedicalRecord>(page, recordPath)
  expect(stored.draft?.symptoms).toBe('Nội dung đã đối chiếu ở tab thứ nhất')
})
