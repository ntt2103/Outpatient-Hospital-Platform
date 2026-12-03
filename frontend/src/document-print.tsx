import { Alert } from 'antd'
import { useResource } from './api'
import { ResourceOrSpin } from './encounters'
import { dateOnly, dateTime, money, PrintDialog, Status } from './shared'
import type { CorrectionDocument, CorrectionTarget, PaymentDocument, PrescriptionDocument, RefundDocument } from './types'

const methods = { CASH: 'Tiền mặt', TRANSFER: 'Chuyển khoản' }
const correctionTargets: Record<CorrectionTarget, string> = {
  PAYMENT: 'Phiếu thu', REFUND: 'Phiếu hoàn', CORRECTION: 'Bút toán sửa ghi nhận',
}

export type DocumentKind = 'prescriptions' | 'payments' | 'refunds' | 'payment-corrections'
type PrintDocument = PrescriptionDocument | PaymentDocument | RefundDocument | CorrectionDocument

const headings: Record<DocumentKind, string> = {
  prescriptions: 'Đơn thuốc ngoại trú', payments: 'Chứng từ thu phí ngoại trú',
  refunds: 'Phiếu hoàn tiền ngoại trú', 'payment-corrections': 'Chứng từ sửa ghi nhận tiền',
}

export function isDocumentKind(kind: string): kind is DocumentKind {
  return Object.hasOwn(headings, kind)
}

export function DocumentPreview({ kind, id, onClose, standalone = false }: {
  kind: DocumentKind; id: number | string; onClose: () => void; standalone?: boolean
}) {
  const resource = useResource<PrintDocument>(`/${kind}/${id}/print`)
  const document = resource.data
  return <PrintDialog title={headings[kind]} onClose={onClose} ready={!!document} clinicName={document?.clinic_name}
    pageUrl={standalone ? undefined : `/print/${kind}/${id}`}>
    {!document ? <ResourceOrSpin resource={resource} /> :
      'items' in document ? <PrescriptionContent document={document} /> :
        'paid_at' in document ? <PaymentContent document={document} /> :
          'payment_code' in document ? <RefundContent document={document} /> : <CorrectionContent document={document} />}
  </PrintDialog>
}

function Subject({ document }: { document: PrintDocument }) {
  return <>
    <div><dt>Mã lượt khám</dt><dd className="mono">{document.encounter_code}</dd></div>
    <div><dt>Bệnh nhân</dt><dd>{document.patient_name} · {document.patient_code}</dd></div>
    <div><dt>Ngày sinh</dt><dd>{dateOnly(document.patient_dob)}</dd></div>
  </>
}

function PrescriptionContent({ document }: { document: PrescriptionDocument }) {
  return <>
    {document.status === 'DRAFT' && <p className="print-mark">BẢN NHÁP</p>}
    {!['DRAFT', 'CONFIRMED', 'HANDED_OVER'].includes(document.status) && <p className="print-mark">BẢN LỊCH SỬ · <Status value={document.status} /></p>}
    {document.snapshot_status === 'LEGACY' && <p>Đơn cũ · thông tin định danh lấy từ hồ sơ hiện tại</p>}
    <dl className="definition-grid section-line">
      <div><dt>Mã đơn</dt><dd className="mono">{document.code} · Lần {document.revision_no}</dd></div>
      <Subject document={document} />
      <div><dt>Bác sĩ</dt><dd>{document.doctor_name}</dd></div>
      <div><dt>Ngày lập</dt><dd>{dateTime(document.document_date)}</dd></div>
    </dl>
    <table className="print-lines">
      <thead><tr><th>Thuốc</th><th>Liều và đường dùng</th><th>Cách dùng</th><th>Số lượng</th></tr></thead>
      <tbody>{document.items.map(line => <tr key={line.id}>
        <td>{line.medication_name}<br />{[line.strength, line.form].filter(Boolean).join(' · ')}</td>
        <td>{line.dose}<br />{line.route}</td>
        <td>{[line.frequency, line.duration].filter(Boolean).join(' · ')}<br />{[line.instructions, line.line_note].filter(Boolean).join(' · ')}</td>
        <td>{line.quantity} {line.dispensing_unit}</td>
      </tr>)}</tbody>
    </table>
  </>
}

function PaymentContent({ document }: { document: PaymentDocument }) {
  return <>
    {document.snapshot_status === 'LEGACY' && <Alert type="warning" title="Phiếu cũ · thông tin định danh lấy từ hồ sơ hiện tại" />}
    <dl className="definition-grid">
      <div><dt>Mã giao dịch</dt><dd className="mono">{document.code}</dd></div>
      <Subject document={document} />
      <div><dt>Số tiền đã thu</dt><dd><strong>{money(document.amount)}</strong></dd></div>
      <div><dt>Ngày thu</dt><dd>{dateTime(document.paid_at)}</dd></div>
      <div><dt>Phương thức</dt><dd>{methods[document.method]}</dd></div>
      <div><dt>Thu ngân</dt><dd>{document.cashier}</dd></div>
      {document.reference && <div><dt>Tham chiếu</dt><dd>{document.reference}</dd></div>}
      {document.billed_total !== undefined && <div><dt>Tổng phí lúc thu</dt><dd>{money(document.billed_total)}</dd></div>}
      {document.balance_before !== undefined && <div><dt>Trước thu</dt><dd>{money(document.balance_before)}</dd></div>}
      {document.balance_after !== undefined && <div><dt>Sau thu</dt><dd>{money(document.balance_after)}</dd></div>}
    </dl>
    {!!document.charges?.length && <table className="print-lines">
      <thead><tr><th>Khoản phí</th><th>Thành tiền</th></tr></thead>
      <tbody>{document.charges.map((row, index) => <tr key={index}><td>{row.description}</td><td>{money(row.amount)}</td></tr>)}</tbody>
    </table>}
    {!!document.adjustment_total && <p>Điều chỉnh phí đã ghi {money(document.adjustment_total)}</p>}
  </>
}

function RefundContent({ document }: { document: RefundDocument }) {
  return <dl className="definition-grid">
    <div><dt>Mã phiếu hoàn</dt><dd>{document.code}</dd></div>
    <div><dt>Khoản thu gốc</dt><dd>{document.payment_code}</dd></div>
    <Subject document={document} />
    <div><dt>Số tiền đã trả</dt><dd><strong>{money(document.amount)}</strong></dd></div>
    <div><dt>Người ghi nhận</dt><dd>{document.recorded_by}</dd></div>
    <div><dt>Thời điểm</dt><dd>{dateTime(document.recorded_at)}</dd></div>
    <div><dt>Phương thức</dt><dd>{methods[document.method]} {document.reference}</dd></div>
    <div><dt>Lý do</dt><dd>{document.reason}</dd></div>
  </dl>
}

function CorrectionContent({ document }: { document: CorrectionDocument }) {
  return <dl className="definition-grid">
    <div><dt>Mã bút toán</dt><dd>{document.code}</dd></div>
    <Subject document={document} />
    <div><dt>Khoản thu gốc</dt><dd>{document.root_payment_code}</dd></div>
    <div><dt>Chứng từ được sửa</dt><dd>{correctionTargets[document.target_type]} · {document.target_code}</dd></div>
    <div><dt>Chênh lệch ghi sổ</dt><dd><strong>{money(document.delta_amount)}</strong></dd></div>
    <div><dt>Người duyệt</dt><dd>{document.approved_by}</dd></div>
    <div><dt>Thời điểm</dt><dd>{dateTime(document.approved_at)}</dd></div>
    <div><dt>Lý do</dt><dd>{document.reason}</dd></div>
    <div><dt>Bằng chứng đối chiếu</dt><dd>{document.evidence_note}</dd></div>
  </dl>
}
