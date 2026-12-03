import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import type { Encounter } from '../src/types'
import { acceptanceApi, setupAcceptance, signInStaff } from './acceptance-fixtures'

test('REQ-ENC-02 · cập nhật lượt đang chờ và ẩn lượt hủy trong hàng chờ', async ({ page, browser }, info) => {
  const { room, doctor, reception, encounter } = await setupAcceptance(page)
  const receptionContext = await browser.newContext({ baseURL: info.project.use.baseURL })
  try {
    const desk = await receptionContext.newPage()
    await signInStaff(desk, reception)
    const patient = await acceptanceApi<{ id: string }>(desk, '/patients', 'POST', {
      full_name: `Bệnh nhân hàng chờ ${randomUUID()}`, dob: '2000-02-15', gender: 'UNKNOWN',
    })
    await page.goto('/#/doctor')
    await expect(page.getByRole('heading', { name: 'Danh sách khám bệnh' })).toBeVisible()
    await expect(page.getByRole('row', { name: new RegExp(encounter.code) })).toBeVisible()
    const visit = await acceptanceApi<Encounter>(desk, '/encounters', 'POST', {
      patient_id: patient.id, room_id: room.id, doctor_id: doctor.id, reason: 'Đo cập nhật hàng chờ trên QA',
    })
    const waitingStart = performance.now()
    const row = page.getByRole('row', { name: new RegExp(visit.code) })
    await expect(row).toContainText('Chờ khám', { timeout: 5000 })
    const visibleMs = Math.round(performance.now() - waitingStart)

    await acceptanceApi(desk, `/encounters/${visit.id}/cancel`, 'POST', {
      expected_version: visit.version, reason: 'Hủy lượt mô phỏng sau khi đo hàng chờ',
    })
    const cancelledStart = performance.now()
    await expect(row).toHaveCount(0, { timeout: 5000 })
    const removedMs = Math.round(performance.now() - cancelledStart)

    const includeOverdueDisabled = page.waitForResponse(response => {
      const url = new URL(response.url())
      return url.pathname === '/api/v1/encounters' && url.searchParams.get('include_overdue') === 'false'
    })
    await page.getByRole('switch', { name: 'Hiện lượt tồn' }).click()
    expect((await includeOverdueDisabled).ok()).toBe(true)
    await page.getByRole('combobox', { name: 'Trạng thái lượt khám' }).click()
    await page.locator('.ant-select-dropdown:visible').getByText('Đã hủy', { exact: true }).click()
    await expect(row).toContainText('Đã hủy')
    await info.attach('queue-refresh.json', {
      contentType: 'application/json', body: JSON.stringify({ browser: browser.version(), visibleMs, removedMs }),
    })
  } finally {
    await receptionContext.close()
  }
})
