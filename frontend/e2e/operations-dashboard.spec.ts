import { expect, test } from '@playwright/test'
import { acceptanceApi, setupAcceptance, useRole } from './acceptance-fixtures'

test('REQ-ADMIN-03 · lọc dashboard theo kỳ, phòng, bác sĩ và mở chi tiết đối chiếu', async ({ page }) => {
  const { encounter, room, doctor, manager } = await setupAcceptance(page)
  const reason = 'Đối chiếu nghiệp vụ theo kỳ kiểm thử'
  await useRole(page, manager)
  await acceptanceApi(page, `/encounters/${encounter.id}/reconciliation-issues`, 'POST', { kind: 'OTHER', reason })
  await page.goto('/#/operations')
  await expect(page.getByRole('heading', { name: 'Vận hành ngoại trú' })).toBeVisible()

  async function choose(label: string, value: string) {
    const field = page.getByRole('combobox', { name: label, exact: true })
    await field.fill(value)
    await page.locator('.ant-select-dropdown:visible').getByText(value, { exact: true }).click()
  }

  async function applyFilters() {
    const summary = page.waitForResponse(response => {
      const url = new URL(response.url())
      return url.pathname === '/api/v1/reports/operations' && !url.searchParams.has('detail')
    })
    await page.getByRole('button', { name: /Áp dụng bộ lọc/ }).click()
    expect((await summary).ok()).toBe(true)
  }

  const filterFrom = page.getByLabel('Từ ngày', { exact: true })
  const filterTo = page.getByLabel('Đến ngày', { exact: true })
  const includeOverdue = page.getByRole('checkbox', { name: 'Tính cả công việc còn tồn ngoài kỳ' })
  const admissions = page.locator('.metric').filter({ hasText: 'Tiếp nhận trong kỳ' }).locator('strong')
  const issueHeading = page.getByRole('heading', { name: /^Vấn đề đối chiếu đang mở/ })
  await choose('Phòng khám', room.name)
  await choose('Bác sĩ', doctor.display_name)
  await filterFrom.fill(encounter.queue_date)
  await filterTo.fill(encounter.queue_date)
  await includeOverdue.uncheck()
  await applyFilters()
  await expect(admissions).toHaveText('1')
  await expect(issueHeading).toHaveText('Vấn đề đối chiếu đang mở (1)')

  const previousDay = new Date(`${encounter.queue_date}T00:00:00Z`)
  previousDay.setUTCDate(previousDay.getUTCDate() - 1)
  const oldDate = previousDay.toISOString().slice(0, 10)
  await filterFrom.fill(oldDate)
  await filterTo.fill(oldDate)
  await applyFilters()
  await expect(admissions).toHaveText('0')
  await expect(issueHeading).toHaveText('Vấn đề đối chiếu đang mở (0)')

  await includeOverdue.check()
  await applyFilters()
  await expect(admissions).toHaveText('0')
  await expect(issueHeading).toHaveText('Vấn đề đối chiếu đang mở (1)')
  await page.getByRole('button', { name: 'Xem danh sách', exact: true }).click()
  const detail = page.getByRole('link', { name: encounter.code, exact: true })
  await expect(detail).toHaveAttribute('href', `#/reconciliation/${encounter.id}`)
  await detail.click()
  await expect(page).toHaveURL(new RegExp(`#\/reconciliation\/${encounter.id}$`))
  await expect(page.getByText(reason, { exact: true })).toBeVisible()
})
