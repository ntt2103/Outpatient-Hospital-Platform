import { expect, test } from '@playwright/test'
import type { ServiceItem, ServiceOrder } from '../src/types'
import { acceptanceApi, confirmDialog, setupAcceptance, useRole } from './acceptance-fixtures'

test('REQ-LAB-08 · giao diện chặn tệp thứ sáu và cho tải lại sau khi bỏ một tệp', async ({ page }) => {
  const { encounter, service, extraStaff } = await setupAcceptance(page, ['CLS'])
  const order = await acceptanceApi<ServiceOrder>(page, `/encounters/${encounter.id}/service-orders`, 'POST', {
    items: [{ service_id: service.id }],
  })
  const sent = await acceptanceApi<ServiceOrder>(page, `/service-orders/${order.id}/submit`, 'POST', { expected_version: order.version })
  const item = sent.items[0]
  await useRole(page, extraStaff.get('CLS')!)
  const accepted = await acceptanceApi<ServiceItem>(page, `/lab/items/${item.id}/accept`, 'POST', { expected_version: item.version })
  expect(accepted.status).toBe('IN_PROGRESS')

  await page.goto(`/#/cls/${item.id}`)
  const dialog = page.getByRole('dialog')
  await page.getByRole('button', { name: 'Ghi kết quả', exact: true }).click()
  await dialog.getByLabel(/^Kết quả văn bản/).fill('Kết quả mô phỏng cho ca kiểm tra tệp đính kèm')
  await confirmDialog(page, 'Lưu bản nháp')
  const attach = page.getByRole('button', { name: 'Đính kèm tệp', exact: true })

  async function upload(number: number) {
    const name = `nghiem-thu-${number}.pdf`
    await attach.click()
    await dialog.locator('input[type=file]').setInputFiles({
      name, mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
    })
    await confirmDialog(page, 'Tải tệp lên')
    await expect(page.getByRole('link', { name, exact: true })).toBeVisible()
  }

  for (let number = 1; number <= 5; number++) await upload(number)
  const attachments = page.getByRole('link', { name: /^nghiem-thu-\d+\.pdf$/ })
  await expect(attachments).toHaveCount(5)
  await expect(attach).toBeDisabled()
  await page.reload()
  await expect(attachments).toHaveCount(5)
  await expect(attach).toBeDisabled()

  const first = page.getByRole('link', { name: 'nghiem-thu-1.pdf', exact: true })
  const oldDownload = await first.getAttribute('href')
  expect(oldDownload).toBeTruthy()
  await page.getByRole('button', { name: 'Bỏ tệp nghiem-thu-1.pdf', exact: true }).click()
  await dialog.getByLabel('Lý do', { exact: true }).fill('Thay tệp mô phỏng trong bản nháp')
  await confirmDialog(page)
  await expect(first).toHaveCount(0)
  expect((await page.request.get(oldDownload!)).status()).toBe(404)
  await expect(attach).toBeEnabled()
  await upload(6)
  await expect(attachments).toHaveCount(5)
  await expect(attach).toBeDisabled()
})
