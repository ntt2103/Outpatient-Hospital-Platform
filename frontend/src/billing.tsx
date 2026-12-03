import { Button, Form, Input, InputNumber, Select, Space, Table } from 'antd'
import { Banknote, CreditCard, FileWarning, Plus, Printer, ReceiptText, Wallet } from 'lucide-react'
import { useState } from 'react'
import { query, useResource } from './api'
import { ResourceOrSpin } from './encounters'
import {
  ActionDialog, dateOnly, dateTime, Identity, Metric, money, nameOf, NoRows, Panel, PrintDialog, RefreshButton, ResourceError, RowPair, Status, Title,
} from './shared'
import type { PendingAction } from './shared'
import type {
  BillingDetail, Charge, ChargeAdjustment, Encounter, Page, Payment, ReconciliationIssue, Refund, RefundDocument, SessionUser,
} from './types'

const required = [{ required: true, message: 'Điền thông tin này.' }]
const methods = { CASH: 'Tiền mặt', TRANSFER: 'Chuyển khoản' }
const issueKinds: Record<string, string> = {
  FEE_ERROR: 'Sai khoản phí', SERVICE_CANCEL: 'Hủy dịch vụ', RECEIPT_ERROR: 'Sai ghi nhận thu',
  REFUND_ERROR: 'Sai ghi nhận hoàn', CORRECTION_ERROR: 'Sai bút toán sửa', ENCOUNTER_CANCEL: 'Hủy lượt khám', OTHER: 'Khác',
}
const kindOptions = Object.entries(issueKinds).map(([value, label]) => ({ value, label }))

function TransferFields() {
  return <Form.Item noStyle shouldUpdate={(before, after) => before.method !== after.method}>
    {form => form.getFieldValue('method') === 'TRANSFER' ? <>
      <Form.Item name="reference" label="Mã tham chiếu chuyển khoản" rules={required} preserve={false}>
        <Input maxLength={120} />
      </Form.Item>
      <Form.Item name="override_reason" label="Lý do ghi nhận mã trùng" preserve={false}>
        <Input.TextArea maxLength={1000} rows={2} />
      </Form.Item>
    </> : <Form.Item name="reference" label="Ghi chú" preserve={false}><Input maxLength={120} /></Form.Item>}
  </Form.Item>
}

export function ReconciliationList() {
  const [page, setPage] = useState(1)
  const [status, setStatus] = useState<string | undefined>('OPEN')
  const [kind, setKind] = useState<string>()
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const issues = useResource<Page<ReconciliationIssue>>(query('/reconciliation-issues', { status, kind, from, to, page }))
  return <>
    <Title title="Đối chiếu tài chính" />
    <Panel title="Vấn đề đối chiếu" extra={<RefreshButton onClick={issues.reload} loading={issues.loading} />}>
      <div className="filters">
        <Select aria-label="Trạng thái đối chiếu" value={status} allowClear placeholder="Mọi trạng thái"
          onChange={value => { setStatus(value); setPage(1) }} options={[
            { value: 'OPEN', label: 'Đang mở' }, { value: 'RESOLVED', label: 'Đã xử lý' },
          ]} />
        <Select aria-label="Loại vấn đề" value={kind} allowClear placeholder="Mọi loại"
          onChange={value => { setKind(value); setPage(1) }} options={kindOptions} />
        <Input type="date" aria-label="Từ ngày tạo" value={from} onChange={event => { setFrom(event.target.value); setPage(1) }} />
        <Input type="date" aria-label="Đến ngày tạo" value={to} onChange={event => { setTo(event.target.value); setPage(1) }} />
      </div>
      <ResourceError error={issues.error} retry={issues.reload} />
      <Table<ReconciliationIssue> rowKey="id" dataSource={issues.data?.items ?? []} loading={issues.loading} scroll={{ x: 680 }}
        pagination={{ current: page, pageSize: 20, total: issues.data?.total ?? 0, onChange: setPage, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có vấn đề phù hợp" /> }} columns={[
          { title: 'Lượt khám', render: (_, row) => <a className="table-link" href={`#/reconciliation/${row.encounter_id}`}>{row.encounter_code}</a> },
          { title: 'Vấn đề', render: (_, row) => <RowPair primary={row.reason} secondary={issueKinds[row.kind]} /> },
          { title: 'Ngày mở', dataIndex: 'created_at', render: dateTime },
          { title: 'Trạng thái', dataIndex: 'status', render: value => <Status value={value} /> },
        ]} />
    </Panel>
  </>
}

export function BillingWorkspace({ id, user, fromReconciliation = false }: {
  id: number; user: SessionUser; fromReconciliation?: boolean
}) {
  const detail = useResource<BillingDetail>(`/encounters/${id}/billing`)
  const visit = useResource<Encounter>(`/encounters/${id}`)
  const [action, setAction] = useState<PendingAction | null>(null)
  const [print, setPrint] = useState<Payment | null>(null)
  const [refundId, setRefundId] = useState<number>()
  const refundDoc = useResource<RefundDocument>(refundId === undefined ? null : `/refunds/${refundId}/print`)
  const encounter = visit.data
  const billing = detail.data
  const refresh = () => { detail.reload(); visit.reload() }
  const back = fromReconciliation ? '#/reconciliation' : '#/billing'
  if (!encounter) return <ResourceOrSpin resource={visit} />
  if (!billing) return <><Identity encounter={encounter} back={back} /><ResourceOrSpin resource={detail} /></>
  const { financial, charges, payments, adjustments, refunds, reconciliation_issues: issues } = billing
  const canCollect = user.roles.includes('CASHIER')
  const canResolve = user.roles.includes('MANAGER')
  const mayCollect = !['CANCELLED', 'COMPLETED'].includes(encounter.status) &&
    financial.balance > 0 && canCollect

  function chargeAction(charge: Charge, command: 'adjust' | 'cancel') {
    const adjust = command === 'adjust' && financial.gross_paid === 0
    setAction({
      title: financial.gross_paid > 0 ? 'Ghi yêu cầu đối chiếu' : adjust ? 'Điều chỉnh phí' : 'Hủy khoản phí',
      path: `/charges/${charge.id}/${command}`, version: charge.version, reason: true, danger: command === 'cancel' && financial.gross_paid === 0,
      description: financial.gross_paid > 0
        ? `Khoản phí ${charge.description} sẽ được đưa vào danh sách đối chiếu.` : charge.description,
      initial: { unit_price: charge.unit_price, quantity: charge.quantity },
      fields: command === 'adjust' ? <div className="form-grid">
        <Form.Item label="Đơn giá (đồng)" name="unit_price" rules={required}>
          <InputNumber min={0} max={1_000_000_000_000} precision={0} className="full-width" /></Form.Item>
        <Form.Item label="Số lượng" name="quantity" rules={required}>
          <InputNumber min={1} max={999} precision={0} className="full-width" /></Form.Item>
      </div> : undefined,
    })
  }

  function adjustUnderIssue(issue: ReconciliationIssue) {
    setAction({
      title: 'Duyệt điều chỉnh phí', path: `/reconciliation-issues/${issue.id}/adjustments`,
      payload: { expected_financial_version: financial.financial_version },
      reason: true, idempotent: true, initial: { charge_id: issue.charge_id ?? undefined },
      fields: <>
        <Form.Item label="Khoản phí" name="charge_id" rules={required}>
          <Select disabled={issue.charge_id !== null} options={charges.filter(row => row.status === 'ACTIVE')
            .map(row => ({ value: row.id, label: row.description }))} />
        </Form.Item>
        <Form.Item label="Số tiền điều chỉnh (đồng)" name="delta_amount" rules={required} extra="Nhập số âm khi giảm phí.">
          <InputNumber min={-1_000_000_000_000} max={1_000_000_000_000} precision={0} className="full-width" />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(before, after) => before.charge_id !== after.charge_id}>
          {form => <Form.Item label="Bút toán cần bù trừ" name="reverses_adjustment_id">
            <Select allowClear options={adjustments.filter(row => row.charge_id === form.getFieldValue('charge_id'))
              .map(row => ({ value: row.id, label: `${money(row.delta_amount)} · ${row.reason}` }))} />
          </Form.Item>}
        </Form.Item>
      </>,
    })
  }

  function refundUnderIssue(issue: ReconciliationIssue) {
    const eligible = payments.filter(row => row.contribution > 0)
    setAction({
      title: 'Ghi nhận hoàn tiền', path: `/reconciliation-issues/${issue.id}/refunds`,
      payload: { expected_financial_version: financial.financial_version },
      reason: true, idempotent: true, initial: { method: 'CASH' }, okText: 'Ghi nhận hoàn',
      description: `Số tiền còn cần hoàn ${money(financial.refund_due)}. Ghi sau khi đã trả tiền cho bệnh nhân.`,
      fields: <>
        <Form.Item label="Khoản thu gốc" name="payment_id" rules={required}>
          <Select options={eligible.map(row => ({ value: row.id, label: `${row.code} · còn ${money(row.contribution)}` }))} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(before, after) => before.payment_id !== after.payment_id}>
          {form => {
            const payment = eligible.find(row => row.id === form.getFieldValue('payment_id'))
            return <Form.Item label="Số tiền đã trả (đồng)" name="amount" rules={required}>
              <InputNumber min={1} max={Math.min(financial.refund_due, payment?.contribution ?? financial.refund_due)}
                precision={0} className="full-width" />
            </Form.Item>
          }}
        </Form.Item>
        <Form.Item label="Phương thức" name="method" rules={required}>
          <Select options={Object.entries(methods).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
        <TransferFields />
      </>,
    })
  }

  return <>
    <Identity encounter={{ ...encounter, financial }} back={back} />
    <ResourceError error={detail.error ?? visit.error} retry={refresh} />
    <div className="metric-grid three">
      <Metric label="Tổng phí hiệu lực" icon={<ReceiptText size={20} />} value={money(financial.total)} tone="blue" />
      <Metric label="Thu ròng" icon={<Banknote size={20} />} value={money(financial.paid)} tone="green" />
      <Metric label={financial.refund_due > 0 ? 'Cần hoàn' : 'Còn phải thu'} icon={<Wallet size={20} />}
        value={money(financial.refund_due || financial.amount_due)} tone="amber" />
    </div>
    <Panel title="Khoản phí theo nguồn" extra={<Space wrap>
      <RefreshButton onClick={refresh} loading={detail.loading} />
      {mayCollect && <Button type="primary" icon={<CreditCard size={16} />} onClick={() => setAction({
        title: 'Ghi nhận thanh toán', path: `/encounters/${id}/payments`, version: encounter.version, idempotent: true,
        payload: { expected_financial_version: financial.financial_version },
        initial: { amount: financial.balance, method: 'CASH' }, okText: 'Ghi nhận thu',
        description: `Số dư còn phải thu: ${money(financial.balance)}`,
        fields: <>
          <div className="form-grid">
            <Form.Item name="amount" label="Số tiền (đồng)" rules={required}>
              <InputNumber min={1} max={Math.min(financial.balance, 1_000_000_000_000)} precision={0} className="full-width" /></Form.Item>
            <Form.Item name="method" label="Phương thức" rules={required}>
              <Select options={Object.entries(methods).map(([value, label]) => ({ value, label }))} /></Form.Item>
          </div>
          <TransferFields />
        </>,
      })}>Ghi nhận thu</Button>}
    </Space>}>
      <Table<Charge> rowKey="id" dataSource={charges} scroll={{ x: 725 }} pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có khoản phí" /> }}
        columns={[
          { title: 'Khoản phí', render: (_, charge) => <RowPair primary={charge.description}
            secondary={charge.source_kind === 'CONSULTATION' ? 'Phí khám' : 'Cận lâm sàng'} /> },
          { title: 'Đơn giá', dataIndex: 'unit_price', render: money },
          { title: 'SL', dataIndex: 'quantity', width: 60 },
          { title: 'Thành tiền', dataIndex: 'amount', render: money },
          { title: 'Trạng thái', dataIndex: 'status', render: value => <Status value={value} /> },
          { title: 'Thao tác', render: (_, charge) => charge.status === 'ACTIVE'
            ? financial.gross_paid > 0
              ? <Button type="link" onClick={() => chargeAction(charge, 'cancel')}>Đối chiếu</Button>
              : <Space size={0}>
                <Button type="link" onClick={() => chargeAction(charge, 'adjust')}>Sửa</Button>
                <Button type="link" danger onClick={() => chargeAction(charge, 'cancel')}>Hủy</Button>
              </Space> : '—' },
        ]} />
    </Panel>
    {adjustments.length > 0 && <Panel title="Bút toán điều chỉnh phí">
      <Table<ChargeAdjustment> rowKey="id" dataSource={adjustments} scroll={{ x: 650 }} pagination={{ hideOnSinglePage: true }}
        columns={[
          { title: 'Khoản phí', render: (_, row) => charges.find(charge => charge.id === row.charge_id)?.description },
          { title: 'Số tiền', dataIndex: 'delta_amount', render: money },
          { title: 'Lý do', dataIndex: 'reason' },
          { title: 'Bù trừ bút toán', dataIndex: 'reverses_adjustment_id', render: value => value ?? '—' },
          { title: 'Ngày ghi', dataIndex: 'approved_at', render: dateTime },
        ]} />
    </Panel>}
    <Panel title="Giao dịch đã ghi nhận">
      <Table<Payment> rowKey="id" dataSource={payments} scroll={{ x: 665 }} pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có giao dịch" /> }}
        columns={[
          { title: 'Mã giao dịch', render: (_, row) => <RowPair primary={<span className="mono">{row.code}</span>} secondary={dateTime(row.paid_at)} /> },
          { title: 'Số tiền', dataIndex: 'amount', render: money },
          { title: 'Còn ghi nhận', dataIndex: 'contribution', render: money },
          { title: 'Phương thức', render: (_, row) => <RowPair primary={methods[row.method]} secondary={row.reference ?? undefined} /> },
          { title: 'Thu ngân', render: (_, row) => nameOf(row.cashier) },
          { title: '', render: (_, row) => <Button icon={<Printer size={15} />} onClick={() => setPrint(row)}>In chứng từ</Button> },
        ]} />
    </Panel>
    {refunds.length > 0 && <Panel title="Các khoản hoàn đã ghi nhận">
      <Table<Refund> rowKey="id" dataSource={refunds} scroll={{ x: 735 }} pagination={{ hideOnSinglePage: true }}
        columns={[
          { title: 'Phiếu hoàn', render: (_, row) => <RowPair primary={row.code} secondary={dateTime(row.recorded_at)} /> },
          { title: 'Khoản thu gốc', dataIndex: 'payment_code' },
          { title: 'Đã trả', dataIndex: 'amount', render: money },
          { title: 'Thu ngân', dataIndex: 'recorded_by' },
          { title: 'Lý do', dataIndex: 'reason' },
          { title: '', render: (_, row) => <Button icon={<Printer size={15} />} onClick={() => setRefundId(row.id)}>In phiếu hoàn</Button> },
        ]} />
    </Panel>}
    <Panel title="Đối chiếu" extra={encounter.status !== 'CANCELLED' && <Button icon={<Plus size={16} />} onClick={() => setAction({
      title: 'Mở vấn đề đối chiếu', path: `/encounters/${id}/reconciliation-issues`, reason: true, idempotent: true,
      initial: { kind: 'OTHER' },
      fields: <>
        <Form.Item label="Loại vấn đề" name="kind" rules={required}><Select options={kindOptions} /></Form.Item>
        <Form.Item label="Khoản phí liên quan" name="charge_id"><Select allowClear options={charges.map(row => ({
          value: row.id, label: row.description,
        }))} /></Form.Item>
        <Form.Item label="Khoản thu liên quan" name="payment_id"><Select allowClear options={payments.map(row => ({
          value: row.id, label: row.code,
        }))} /></Form.Item>
      </>,
    })}>Mở vấn đề</Button>}>
      <Table<ReconciliationIssue> rowKey="id" dataSource={issues} scroll={{ x: 675 }} pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có vấn đề đối chiếu" /> }}
        columns={[
          { title: 'Vấn đề', render: (_, row) => <RowPair primary={row.reason} secondary={issueKinds[row.kind]} /> },
          { title: 'Ngày mở', dataIndex: 'created_at', render: dateTime },
          { title: 'Trạng thái', dataIndex: 'status', render: value => <Status value={value} /> },
          { title: 'Kết luận', dataIndex: 'resolution_note', render: value => value || '—' },
          { title: '', render: (_, row) => row.status === 'OPEN' && <Space wrap>
            {canCollect && financial.refund_due > 0 && <Button onClick={() => refundUnderIssue(row)}>Ghi nhận hoàn</Button>}
            {canResolve && financial.gross_paid > 0 && <Button onClick={() => adjustUnderIssue(row)}>Điều chỉnh phí</Button>}
            {canResolve && <Button icon={<FileWarning size={15} />}
            disabled={financial.balance !== 0} onClick={() => setAction({
            title: 'Xác nhận kết quả đối chiếu', path: `/reconciliation-issues/${row.id}/resolve`, version: row.version,
            payload: { expected_financial_version: financial.financial_version },
            idempotent: true, okText: 'Lưu kết luận',
            fields: <Form.Item label="Kết luận đối chiếu" name="resolution_note" rules={required}>
              <Input.TextArea rows={3} maxLength={500} />
            </Form.Item>,
          })}>Đối chiếu xong</Button>}</Space> },
        ]} />
    </Panel>
    {action && <ActionDialog action={action} onClose={() => setAction(null)} refresh={refresh} />}
    {print && <PrintDialog title="Chứng từ thu phí ngoại trú" onClose={() => setPrint(null)}>
      <dl className="definition-grid">
        <div><dt>Mã giao dịch</dt><dd className="mono">{print.code}</dd></div>
        <div><dt>Mã lượt khám</dt><dd className="mono">{encounter.code}</dd></div>
        <div><dt>Bệnh nhân</dt><dd>{encounter.patient.full_name}</dd></div>
        <div><dt>Số tiền đã thu</dt><dd><strong>{money(print.amount)}</strong></dd></div>
        <div><dt>Ngày thu</dt><dd>{dateTime(print.paid_at)}</dd></div>
        <div><dt>Phương thức</dt><dd>{methods[print.method]}</dd></div>
        <div><dt>Thu ngân</dt><dd>{nameOf(print.cashier)}</dd></div>
        {print.reference && <div><dt>Tham chiếu</dt><dd>{print.reference}</dd></div>}
      </dl>
    </PrintDialog>}
    {refundId !== undefined && <PrintDialog title="Phiếu hoàn tiền ngoại trú" onClose={() => setRefundId(undefined)}>
      {refundDoc.data ? <dl className="definition-grid">
        <div><dt>Mã phiếu hoàn</dt><dd>{refundDoc.data.code}</dd></div>
        <div><dt>Khoản thu gốc</dt><dd>{refundDoc.data.payment_code}</dd></div>
        <div><dt>Mã lượt</dt><dd>{refundDoc.data.encounter_code}</dd></div>
        <div><dt>Bệnh nhân</dt><dd>{refundDoc.data.patient_name} · {refundDoc.data.patient_code}</dd></div>
        <div><dt>Ngày sinh</dt><dd>{dateOnly(refundDoc.data.patient_dob)}</dd></div>
        <div><dt>Số tiền đã trả</dt><dd><strong>{money(refundDoc.data.amount)}</strong></dd></div>
        <div><dt>Người ghi nhận</dt><dd>{refundDoc.data.recorded_by}</dd></div>
        <div><dt>Thời điểm</dt><dd>{dateTime(refundDoc.data.recorded_at)}</dd></div>
        <div><dt>Phương thức</dt><dd>{methods[refundDoc.data.method]} {refundDoc.data.reference}</dd></div>
        <div><dt>Lý do</dt><dd>{refundDoc.data.reason}</dd></div>
      </dl> : <ResourceOrSpin resource={refundDoc} />}
    </PrintDialog>}
  </>
}
