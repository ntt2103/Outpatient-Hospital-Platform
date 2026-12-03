export type RoleCode = 'ADMIN' | 'RECEPTION' | 'DOCTOR' | 'CLS' | 'CLS_CONFIRM' | 'CASHIER' | 'MANAGER'

export interface SessionUser {
  id: string
  username: string
  display_name: string
  department_id: string | null
  roles: RoleCode[]
  must_change_password: boolean
}

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface Entity {
  id: string
  code: string
  name: string
  active: boolean
  version: number
}

export type Department = Entity

export interface Room extends Entity {
  department_id: string
  consultation_price: number
}

export interface Doctor {
  id: string
  code: string
  display_name: string
  department_id: string
  available?: boolean
}

export interface Service extends Entity {
  department_id: string
  kind: 'LAB' | 'IMAGING' | 'OTHER'
  result_kind: 'ANY' | 'TEXT' | 'NUMERIC' | 'FILE'
  default_unit?: string | null
  current_price: number
}

export interface Medication extends Entity {
  strength: string
  dispensing_unit?: string | null
  form: string
}

export interface Catalog {
  departments: Department[]
  rooms: Room[]
  doctors: (Doctor & { room_ids: string[]; version: number })[]
  services: Service[]
  medications: Medication[]
}

export interface Patient {
  id: string
  code: string
  name?: string
  full_name: string
  dob?: string
  gender?: string
  phone?: string | null
  external_id?: string | null
  address?: string | null
  contact_name?: string | null
  contact_phone?: string | null
  contact_relationship?: string | null
  active?: boolean
  version?: number
}

export interface PatientAudit {
  id: string
  action: string
  actor: string
  created_at: string
  reason: string | null
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
}

export interface Financial {
  total: number
  paid: number
  balance: number
  gross_paid: number
  refunded_total: number
  correction_total: number
  amount_due: number
  refund_due: number
  financial_version: number
  status: string
  reconciliation_required: boolean
}

export interface Encounter {
  id: string
  code: string
  version: number
  status: string
  patient: Patient
  room: Room
  doctor: Doctor
  queue_date: string
  queue_no: number
  checked_in_at: string
  started_at: string | null
  clinical_completed_at?: string | null
  completed_at?: string | null
  needs_clinical_review?: boolean
  reason?: string
  financial?: Financial
}

export interface EncounterPage extends Page<Encounter> {
  counts?: Record<string, number>
}

export interface HistoryEvent {
  id: string
  from_status: string | null
  to_status: string
  actor?: string | { display_name: string }
  actor_name?: string
  actor_type: 'SYSTEM' | 'USER' | 'LEGACY'
  triggered_by: string | null
  reason?: string | null
  created_at: string
}

export interface StaffAccount {
  pending_visits?: number
  pending_cls?: number
  id: string
  username: string
  display_name: string
  department_id: string | null
  active: boolean
  version: number
  roles: RoleCode[]
}

export interface AuditEntry {
  id: string
  actor?: string | { display_name: string }
  actor_name?: string
  action: string
  target_type: string
  target_id: string
  before?: Record<string, unknown> | null
  after?: Record<string, unknown> | null
  correlation_id: string
  created_at: string
  reason?: string | null
}

export interface Charge {
  id: string
  version: number
  description: string
  source_kind: string
  unit_price: number
  quantity: number
  amount: number
  status: string
}

export interface Payment {
  id: string
  code: string
  amount: number
  contribution: number
  method: 'CASH' | 'TRANSFER'
  reference: string | null
  paid_at: string
  cashier?: string | { display_name: string }
}

export interface ReconciliationIssue {
  id: string
  version: number
  encounter_id: string
  encounter_code?: string
  kind: string
  charge_id: string | null
  payment_id: string | null
  reason: string
  status: string
  resolution_note?: string | null
  created_at: string
}

export interface ChargeAdjustment {
  id: string
  charge_id: string
  delta_amount: number
  reason: string
  approved_at: string
  reverses_adjustment_id: string | null
}

export interface Refund {
  id: string
  issue_id: string
  payment_id: string
  code: string
  payment_code: string
  amount: number
  method: 'CASH' | 'TRANSFER'
  reference: string | null
  reason: string
  recorded_at: string
  recorded_by: string
}

interface AccountingDocument {
  clinic_name: string
  code: string
  encounter_code: string
  patient_code: string
  patient_name: string
  patient_dob: string
  amount: number
  reason: string
  balance_before: number
  balance_after: number
}

export interface RefundDocument extends AccountingDocument {
  recorded_by: string
  recorded_at: string
  payment_code: string
  method: Refund['method']
  reference: string | null
}

export type CorrectionTarget = 'PAYMENT' | 'REFUND' | 'CORRECTION'

export interface PaymentDocument {
  clinic_name: string
  code: string
  encounter_code: string
  patient_name: string
  patient_code: string
  patient_dob: string | null
  cashier: string
  paid_at: string
  amount: number
  method: Payment['method']
  reference: string | null
  snapshot_status: 'RECORDED' | 'LEGACY'
  charges?: { description: string; source_kind: string; amount: number }[]
  billed_total?: number
  adjustment_total?: number
  balance_before?: number
  balance_after?: number
}

export interface PaymentCorrection {
  id: string
  code: string
  target_type: CorrectionTarget
  target_code: string
  root_payment_code: string
  delta_amount: number
  reason: string
  approved_by: string
  approved_at: string
}

export interface CorrectionDocument extends AccountingDocument {
  root_payment_code: string
  target_type: CorrectionTarget
  target_code: string
  delta_amount: number
  evidence_note: string
  approved_by: string
  approved_at: string
}

export interface BillingDetail {
  financial: Financial
  charges: Charge[]
  payments: Payment[]
  adjustments: ChargeAdjustment[]
  refunds: Refund[]
  payment_corrections: PaymentCorrection[]
  reconciliation_issues: ReconciliationIssue[]
}

export interface Diagnosis {
  code?: string | null
  description: string
  is_primary: boolean
}

export interface MedicalVersion {
  id: string
  version_no: number
  status: string
  symptoms: string
  exam_notes: string
  diagnoses: Diagnosis[]
  vitals: Record<string, number>
  allergy_status: string
  allergy_notes: string | null
  conclusion: string
  disposition: string | null
  follow_up: string | null
  no_diagnosis_reason: string | null
  review_note: string | null
  result_version_ids: string[]
  revision_reason: string | null
  discard_reason?: string | null
  author_id: string
  author_name?: string
  confirmed_by: string | null
  confirmer_name?: string
  confirmed_at: string | null
  updated_at: string
}

export interface MedicalRecord {
  id: string | null
  encounter_id: string
  version: number
  draft: MedicalVersion | null
  current: MedicalVersion | null
  history: MedicalVersion[]
  effective_results: { id: string; version_no: number; service_name: string }[]
  review_tasks: { id: string; item_id: string | null; target_result_id: string | null; cause_type: string; reason: string }[]
}

export interface RxLine {
  id?: string
  medication_id: string
  medication_name?: string
  strength?: string
  form?: string | null
  dispensing_unit?: string | null
  dose: string
  route: string
  frequency: string
  duration: string
  duration_days?: number | null
  quantity: number
  instructions?: string
  line_note?: string | null
}

export interface Prescription {
  id: string
  code: string
  status: string
  encounter_id: string
  version: number
  revision_no: number
  replaces_id: string | null
  reason: string | null
  terminal_reason: string | null
  confirmed_at: string | null
  handed_over_at: string | null
  items: RxLine[]
}

export interface PrescriptionDocument extends Prescription {
  clinic_name: string
  encounter_code: string
  patient_code: string
  patient_name: string
  patient_dob: string | null
  doctor_name: string
  document_date: string
  snapshot_status: 'RECORDED' | 'LEGACY' | 'UNSIGNED'
}

export interface Attachment {
  id: string
  file_name: string
  mime_type: string
  size_bytes: number
  download_url: string
}

export interface ServiceResult {
  id: string
  item_id: string
  version: number
  version_no: number
  status: string
  text_value: string
  interpretation?: string
  numeric_value: string | null
  unit: string | null
  revision_reason: string | null
  withdrawal_reason: string | null
  discard_reason?: string | null
  supersedes_id: string | null
  return_reason: string | null
  confirmed_at: string | null
  attachments: Attachment[]
}

export interface ServiceItem {
  id: string
  version: number
  order_id: string
  order_code: string
  encounter_id: string
  encounter_code: string
  patient: Patient
  service: Service
  status: string
  note: string
  supplement_reason: string | null
  repeat_reason: string | null
  assigned_to: string | null
  assignee_available?: boolean | null
  accepted_at: string | null
  first_confirmed_at: string | null
  effective_result: ServiceResult | null
  has_result_draft: boolean
}

export interface ServiceOrder {
  id: string
  code: string
  status: string
  encounter_id: string
  version: number
  notes: string
  sent_at: string | null
  items: ServiceItem[]
}

export interface ResultHistory extends Page<ServiceResult> {
  item: ServiceItem
  effective_result: ServiceResult | null
  draft: ServiceResult | null
  latest_confirmed_result_id: string | null
}
