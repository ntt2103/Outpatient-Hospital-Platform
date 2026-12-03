import { expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import type { Catalog, Encounter, RoleCode } from '../src/types'

const adminPassword = process.env.CLINIC_E2E_ADMIN_PASSWORD!
const temporaryPassword = `Temp-${randomUUID()}`
const staffPassword = `Pass-${randomUUID()}`

interface Entry { id: string }
interface Session { csrf_token: string }
export interface Staff { username: string; name: string }

export async function acceptanceApi<T>(page: Page, path: string, method = 'GET', data?: object): Promise<T> {
  const headers: Record<string, string> = {}
  if (method !== 'GET' && path !== '/auth/login') {
    const session = await acceptanceApi<Session>(page, '/auth/me')
    headers['X-CSRF-Token'] = session.csrf_token
    headers['Idempotency-Key'] = randomUUID()
  }
  const response = await page.request.fetch(`/api/v1${path}`, { method, data, headers })
  expect(response.ok(), `${method} ${path}\n${await response.text()}`).toBe(true)
  return response.status() === 204 ? undefined as T : await response.json() as T
}

export async function useRole(page: Page, staff: Staff) {
  await acceptanceApi(page, '/auth/logout', 'POST')
  await signInStaff(page, staff)
}

export async function signInStaff(page: Page, staff: Staff) {
  await acceptanceApi(page, '/auth/login', 'POST', { username: staff.username, password: staffPassword })
}

export async function setupAcceptance(page: Page, extraRoles: RoleCode[] = []) {
  const code = randomUUID().slice(0, 12).replace('-', '').toUpperCase()
  await acceptanceApi(page, '/auth/login', 'POST', { username: 'admin', password: adminPassword })
  const department = await acceptanceApi<Entry>(page, '/catalog/departments', 'POST', { code: `BRS-${code}`, name: `Khoa QA ${code}` })

  const room = { name: `Phòng QA ${code}`, id: '' }
  room.id = (await acceptanceApi<Entry>(page, '/catalog/rooms', 'POST', {
    code: `ROOM-${code}`, name: room.name, department_id: department.id, consultation_price: 0, active: true,
  })).id

  async function createStaff(role: RoleCode) {
    const staff = { username: `${role.toLowerCase()}-${code.toLowerCase()}`, name: `${role} QA ${code}` }
    await acceptanceApi(page, '/admin/users', 'POST', {
      username: staff.username, display_name: staff.name, roles: [role], department_id: department.id,
      temporary_password: temporaryPassword,
    })
    return staff
  }

  const manager = await createStaff('MANAGER')
  const reception = await createStaff('RECEPTION')
  const doctorAccount = await createStaff('DOCTOR')
  const extraStaff = new Map<RoleCode, Staff>()
  for (const role of extraRoles) extraStaff.set(role, await createStaff(role))
  const service = await acceptanceApi<Entry>(page, '/catalog/services', 'POST', {
    code: `CLS-${code}`, name: `Xét nghiệm QA ${code}`, department_id: department.id,
    kind: 'LAB', result_kind: 'TEXT', current_price: 0, active: true,
  })
  const medicationName = `Thuốc QA ${code}`
  const medication = await acceptanceApi<Entry>(page, '/catalog/medications', 'POST', {
    code: `RX-${code}`, name: medicationName, strength: 'Mẫu QA', form: 'Mẫu QA', dispensing_unit: 'đơn vị',
  })
  await acceptanceApi(page, '/auth/logout', 'POST')
  for (const staff of [manager, reception, doctorAccount, ...extraStaff.values()]) {
    await acceptanceApi(page, '/auth/login', 'POST', { username: staff.username, password: temporaryPassword })
    await acceptanceApi(page, '/auth/change-password', 'POST', { current_password: temporaryPassword, new_password: staffPassword })
  }

  await acceptanceApi(page, '/auth/login', 'POST', { username: manager.username, password: staffPassword })
  const doctors = (await acceptanceApi<Catalog>(page, '/catalog')).doctors
  const doctor = doctors.find(row => row.display_name === doctorAccount.name)
  expect(doctor).toBeDefined()
  await acceptanceApi(page, `/doctors/${doctor!.id}/rooms`, 'PUT', { expected_version: doctor!.version, room_ids: [room.id] })

  await useRole(page, reception)
  const patient = await acceptanceApi<Entry>(page, '/patients', 'POST', {
    full_name: `Bệnh nhân mô phỏng ${code}`, dob: '2000-01-15', gender: 'UNKNOWN',
  })
  const encounter = await acceptanceApi<Encounter>(page, '/encounters', 'POST', {
    patient_id: patient.id, room_id: room.id, doctor_id: doctor!.id, reason: 'Nghiệm thu ngoại trú với dữ liệu mô phỏng',
  })
  await useRole(page, doctorAccount)
  await acceptanceApi(page, `/encounters/${encounter.id}/start`, 'POST', { expected_version: encounter.version })
  return { room, doctor: doctor!, doctorAccount, manager, reception, extraStaff, encounter, service, medication, medicationName }
}

export async function confirmDialog(page: Page, label = 'Xác nhận') {
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: label, exact: true }).click()
  await expect(dialog).toHaveCount(0)
}
