import { Alert, App as AntApp, Button, Empty, Form, Input, Modal, Space, Tag } from 'antd'
import type { FormInstance } from 'antd'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiError, errorText, useMutation } from './api'
import type { Encounter, RoleCode } from './types'

export const roleLabels: Record<RoleCode, string> = {
  ADMIN: 'Quản trị viên',
  RECEPTION: 'Lễ tân',
  DOCTOR: 'Bác sĩ',
  CLS: 'Kỹ thuật viên CLS',
  CLS_CONFIRM: 'Xác nhận CLS',
  CASHIER: 'Thu ngân',
  MANAGER: 'Quản lý',
}

export const statusLabels: Record<string, string> = {
  RECEIVED: 'Đã tiếp nhận',
  WAITING: 'Chờ khám',
  IN_EXAM: 'Đang khám',
  WAITING_CLS: 'Chờ cận lâm sàng',
  CLINICAL_DONE: 'Xong chuyên môn',
  COMPLETED: 'Hoàn tất',
  CANCELLED: 'Đã hủy',
  NO_CHARGE: 'Chưa phát sinh',
  NO_CHARGES: 'Chưa phát sinh',
  NOT_DUE: 'Không phải thu',
  NO_PAYMENT_REQUIRED: 'Không phải thu',
  UNPAID: 'Chưa thu',
  PARTIAL: 'Thu một phần',
  PARTIALLY_PAID: 'Thu một phần',
  REFUND_DUE: 'Cần hoàn tiền',
  PAID: 'Đã thu đủ',
  DRAFT: 'Bản nháp',
  ACTIVE: 'Đang hiệu lực',
  PENDING: 'Chờ tiếp nhận',
  NEEDS_INFO: 'Cần bổ sung',
  IN_PROGRESS: 'Đang thực hiện',
  AMENDING: 'Đang điều chỉnh',
  RESULT_DRAFT: 'Đang nhập nháp',
  AWAITING_APPROVAL: 'Chờ duyệt',
  CONFIRMED: 'Đã xác nhận',
  SUPERSEDED: 'Đã thay thế',
  WITHDRAWN: 'Đã thu hồi',
  REVOKED: 'Đã thu hồi',
  HANDED_OVER: 'Đã bàn giao',
  REPLACED: 'Đã thay thế',
  DISCARDED: 'Đã bỏ nháp',
  OPEN: 'Cần đối chiếu',
  RESOLVED: 'Đã đối chiếu',
}

export const encounterStatuses = [
  'RECEIVED', 'WAITING', 'IN_EXAM', 'WAITING_CLS', 'CLINICAL_DONE', 'COMPLETED', 'CANCELLED',
]

const tones: Record<string, string> = {
  RECEIVED: 'blue', WAITING: 'amber', IN_EXAM: 'blue', WAITING_CLS: 'purple',
  CLINICAL_DONE: 'teal', COMPLETED: 'green', CANCELLED: 'gray',
  UNPAID: 'amber', PARTIAL: 'amber', PAID: 'green', NOT_DUE: 'green',
  PARTIALLY_PAID: 'amber', REFUND_DUE: 'red', NO_PAYMENT_REQUIRED: 'green',
  ACTIVE: 'teal', PENDING: 'blue', NEEDS_INFO: 'amber', IN_PROGRESS: 'purple', AMENDING: 'amber',
  RESULT_DRAFT: 'blue', AWAITING_APPROVAL: 'amber', CONFIRMED: 'green', WITHDRAWN: 'red', REVOKED: 'red', HANDED_OVER: 'green',
  OPEN: 'red', RESOLVED: 'green',
}

export const genders = [
  { value: 'FEMALE', label: 'Nữ' },
  { value: 'MALE', label: 'Nam' },
  { value: 'OTHER', label: 'Khác' },
  { value: 'UNKNOWN', label: 'Chưa xác định' },
]

export const money = (value: number) => new Intl.NumberFormat('vi-VN', {
  style: 'currency', currency: 'VND', maximumFractionDigits: 0,
}).format(value)

export const formatNumber = (value: number) => new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 1 }).format(value)

export function dateOnly(value?: string | null) {
  return value ? value.split('-').reverse().join('/') : '—'
}

export function dateTime(value?: string | null) {
  return value ? new Intl.DateTimeFormat('vi-VN', {
    hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit', year: 'numeric',
    timeZone: 'Asia/Ho_Chi_Minh',
  }).format(new Date(value)) : '—'
}

export function localDate() {
  return new Intl.DateTimeFormat('en-CA', {
    year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'Asia/Ho_Chi_Minh',
  }).format(new Date())
}

export function timeOnly(value?: string | null) {
  return value ? new Intl.DateTimeFormat('vi-VN', {
    hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Ho_Chi_Minh',
  }).format(new Date(value)) : '—'
}

export const nameOf = (value?: string | { display_name?: string } | null) =>
  typeof value === 'string' ? value : value?.display_name ?? '—'

export function Status({ value, label }: { value: string; label?: string }) {
  return <span className={`status tone-${tones[value] ?? 'gray'}`}><span />{label ?? statusLabels[value] ?? value}</span>
}

export function ResourceError({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null
  return <Alert type="error" showIcon title={errorText(error)} action={retry &&
    <Button size="small" onClick={retry}>Tải lại</Button>} />
}

export function NoRows({ text = 'Chưa có dữ liệu', children }: { text?: string; children?: ReactNode }) {
  return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={text}>{children}</Empty>
}

export function Title({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return <div className="page-title">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="title-actions">{actions}</div>}
  </div>
}

export function Panel({ title, subtitle, extra, children, className = '' }: {
  title: ReactNode; subtitle?: ReactNode; extra?: ReactNode; children: ReactNode; className?: string
}) {
  return <section className={`panel ${className}`}>
    <div className="panel-heading">
      <div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
      {extra && <div className="panel-actions">{extra}</div>}
    </div>
    {children}
  </section>
}

export function Metric({ icon, label, value, tone = 'teal', hint }: {
  icon: ReactNode; label: string; value: ReactNode; tone?: string; hint?: string
}) {
  return <div className="metric">
    <span className={`metric-icon tone-${tone}`}>{icon}</span>
    <div className="metric-label">{label}</div>
    <strong>{value}</strong>
    {hint && <div className="metric-hint">{hint}</div>}
  </div>
}

export function Identity({ encounter, back }: { encounter: Encounter; back: string }) {
  return <>
    <a className="back-link" href={back}><ArrowLeft size={16} /> Về danh sách lượt khám</a>
    <div className="identity-panel">
      <div className="identity-mark">{initials(encounter.patient.full_name)}</div>
      <div className="identity-name"><h1>{encounter.patient.full_name}</h1>
        <div><span className="mono">{encounter.code}</span><span className="identity-divider" />
          <span>{encounter.patient.code}</span><span className="identity-divider" />
          <span>Sinh {dateOnly(encounter.patient.dob)}</span><span className="identity-divider" />
          <span>{encounter.room.name} · STT {String(encounter.queue_no).padStart(2, '0')}</span>
          <span className="identity-divider" /><span>{encounter.doctor.display_name}</span></div>
      </div>
      <div className="identity-tags"><Status value={encounter.status} />
        {encounter.financial && <Status value={encounter.financial.status} />}
        {encounter.financial?.reconciliation_required && <Status value="OPEN" />}
      </div>
    </div>
  </>
}

export function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(-2).map(part => part[0]).join('').toUpperCase()
}

export function RefreshButton({ onClick, loading }: { onClick: () => void; loading?: boolean }) {
  return <Button aria-label="Tải lại danh sách" title="Tải lại danh sách" loading={loading}
    icon={<RefreshCw size={16} />} onClick={onClick} />
}

export type Values = Record<string, any>

const unsavedChangesMessage = 'Nội dung chưa được lưu. Bạn có muốn rời khỏi màn hình này?'
export const beforeRouteChangeEvent = 'clinic:before-route-change'

export function FormModal({ title, initial, submit, success, onClose, onSaved, fields, okText = 'Lưu',
  danger = false, reload, reviewConflict, warnUnsaved = false }: {
  title: string
  initial?: Values
  submit: (values: Values) => Promise<unknown>
  success?: string
  onClose: () => void
  onSaved: () => void
  fields?: ReactNode | ((form: FormInstance) => ReactNode)
  okText?: string
  danger?: boolean
  reload?: () => void
  reviewConflict?: () => Promise<{ preview: ReactNode; canSave: boolean }>
  warnUnsaved?: boolean
}) {
  const [form] = Form.useForm()
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const confirmedExit = useRef(false)
  const [comparison, setComparison] = useState<{ preview: ReactNode; canSave: boolean }>()
  const [comparisonError, setComparisonError] = useState<unknown>()
  const { message, modal } = AntApp.useApp()
  const versionConflict = error instanceof ApiError && error.code === 'VERSION_CONFLICT'
  const needsComparison = Boolean(versionConflict && reviewConflict && !comparison?.canSave)

  useEffect(() => {
    if (!warnUnsaved || !dirty) return
    function beforeUnload(event: BeforeUnloadEvent) {
      event.preventDefault()
      event.returnValue = true
    }
    function beforeRouteChange(event: Event) {
      if (confirmedExit.current) return
      event.preventDefault()
      modal.confirm({
        title: unsavedChangesMessage, okText: 'Rời trang', cancelText: 'Tiếp tục sửa',
        onOk: () => {
          confirmedExit.current = true
          const routeChange = event as CustomEvent<() => void>
          routeChange.detail()
        },
      })
    }
    window.addEventListener('beforeunload', beforeUnload)
    window.addEventListener(beforeRouteChangeEvent, beforeRouteChange)
    return () => {
      window.removeEventListener('beforeunload', beforeUnload)
      window.removeEventListener(beforeRouteChangeEvent, beforeRouteChange)
    }
  }, [dirty, modal, warnUnsaved])

  function describeDetails(value: unknown): ReactNode {
    if (!value || typeof value !== 'object') return null
    const detail = value as { blockers?: string[]; candidates?: { code: string; full_name: string }[] }
    if (detail.blockers?.length) return <ul className="error-list">{detail.blockers.map(item => <li key={item}>{item}</li>)}</ul>
    if (detail.candidates?.length) return <ul className="error-list">
      {detail.candidates.map(patient => <li key={patient.code}>{patient.full_name} · {patient.code}</li>)}
    </ul>
    return Array.isArray(value) && value.every(item => typeof item === 'string')
      ? <ul className="error-list">{value.map(item => <li key={item}>{item}</li>)}</ul>
      : null
  }

  async function save(values: Values) {
    if (busy || needsComparison) return
    setBusy(true)
    setError(undefined)
    setComparison(undefined)
    setComparisonError(undefined)
    try {
      await submit(values)
      message.success(success ?? 'Đã lưu thay đổi.')
      onSaved()
      onClose()
    } catch (failure) {
      setError(failure)
      if (failure instanceof ApiError) {
        form.setFields(Object.entries(failure.fields).map(([name, errors]) => ({
          name: name.split('.').filter(part => part !== 'body').map(part => /^\d+$/.test(part) ? Number(part) : part),
          errors: Array.isArray(errors) ? errors : [errors],
        })))
      }
    } finally {
      setBusy(false)
    }
  }

  async function loadComparison() {
    if (!reviewConflict) return
    setBusy(true)
    setComparisonError(undefined)
    try {
      setComparison(await reviewConflict())
    } catch (failure) {
      setComparisonError(failure)
    } finally {
      setBusy(false)
    }
  }

  function close() {
    if (!warnUnsaved || !dirty) {
      onClose()
      return
    }
    modal.confirm({ title: unsavedChangesMessage, okText: 'Rời trang', cancelText: 'Tiếp tục sửa', onOk: onClose })
  }

  return <Modal title={title} open centered onCancel={close} onOk={() => form.submit()}
    okText={okText} cancelText="Quay lại" confirmLoading={busy}
    okButtonProps={{ danger, disabled: needsComparison }}
    mask={{ closable: !busy }} keyboard={!busy} closable={!busy} cancelButtonProps={{ disabled: busy }} width={640}>
    <Form form={form} layout="vertical" initialValues={initial} onFinish={save} requiredMark="optional"
      onValuesChange={warnUnsaved ? () => setDirty(true) : undefined}>
      {Boolean(error) && <Alert className="form-alert" type="error" showIcon title={errorText(error)}
        description={error instanceof ApiError ? describeDetails(error.details) : undefined}
        action={versionConflict && (reviewConflict
          ? <Button size="small" disabled={busy} onClick={() => { void loadComparison() }}>Đối chiếu bản trên máy chủ</Button>
          : reload && <Button size="small" onClick={() => { reload(); close() }}>Tải lại</Button>)} />}
      <ResourceError error={comparisonError} />
      {comparison?.preview}
      {typeof fields === 'function' ? fields(form) : fields}
    </Form>
  </Modal>
}

export function ReasonField({ label = 'Lý do' }: { label?: string }) {
  return <Form.Item name="reason" label={label} rules={[
    { required: true, whitespace: true, message: 'Nhập lý do.' },
    { min: 3, message: 'Nhập ít nhất 3 ký tự.' },
  ]}><Input.TextArea rows={3} maxLength={500} /></Form.Item>
}

export function RowPair({ primary, secondary }: { primary: ReactNode; secondary?: ReactNode }) {
  return <div className="row-pair"><span>{primary}</span>{secondary && <small>{secondary}</small>}</div>
}

export function PrintDialog({ title, onClose, children, ready = true, clinicName = 'Phòng khám ngoại trú', pageUrl }: {
  title: string; onClose: () => void; children: ReactNode; ready?: boolean; clinicName?: string; pageUrl?: string
}) {
  useEffect(() => {
    document.body.classList.add('printing-document')
    return () => document.body.classList.remove('printing-document')
  }, [])

  return <Modal title="Xem trước bản in" centered open width={720} onCancel={onClose}
    footer={<Space><Button onClick={onClose}>Đóng</Button>{pageUrl && ready && <Button href={pageUrl}>Mở trang in</Button>}
      <Button disabled={!ready} type="primary" onClick={() => window.print()}>In chứng từ</Button></Space>}>
    <article className="print-document"><header><p>{clinicName.toLocaleUpperCase('vi-VN')}</p><h2>{title}</h2></header>{children}</article>
  </Modal>
}

export function CatalogEmpty({ text }: { text: string }) {
  return <Alert type="info" showIcon title={text} />
}

export function SmallIdentifier({ value }: { value: string }) {
  return <Tag className="identifier">{value}</Tag>
}

export interface PendingAction {
  title: string
  path: string
  version?: number
  description?: ReactNode
  fields?: ReactNode
  initial?: Values
  payload?: Values
  reason?: boolean
  danger?: boolean
  idempotent?: boolean
  submit?: (payload: Values) => Promise<unknown>
  success?: string
  okText?: string
}

export function ActionDialog({ action, onClose, refresh }: { action: PendingAction; onClose: () => void; refresh: () => void }) {
  const mutate = useMutation()
  return <FormModal title={action.title} initial={action.initial} onClose={onClose} onSaved={refresh} reload={refresh}
    okText={action.okText ?? 'Xác nhận'} danger={action.danger} success={action.success}
    submit={values => {
      const payload = { ...values, ...action.payload, ...(action.version !== undefined ? { expected_version: action.version } : {}) }
      return action.submit ? action.submit(payload) : mutate(action.path, 'POST', payload, action.idempotent)
    }}
    fields={<>{action.description && <p className="form-alert">{action.description}</p>}
      {action.reason && <ReasonField />}{action.fields}</>} />
}
