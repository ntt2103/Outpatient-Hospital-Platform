import { Button, Form, Input, InputNumber, Select, Space, Table } from 'antd'
import { Banknote, CreditCard, FileWarning, Plus, Printer, ReceiptText, Wallet } from 'lucide-react'
import { useState } from 'react'
import { useResource } from './api'
import { ResourceOrSpin } from './encounters'
import {
  ActionDialog, dateTime, Identity, Metric, money, nameOf, NoRows, Panel, PrintDialog, RefreshButton, ResourceError, RowPair, Status,
} from './shared'
import type { PendingAction } from './shared'
import type { BillingDetail, Charge, Encounter, Payment, ReconciliationIssue } from './types'

const required = [{ required: true, message: 'Điền thông tin này.' }]
const methods = { CASH: 'Tiền mặt', TRANSFER: 'Chuyển khoản' }

export function BillingWorkspace({ id }: { id: number }) {
  const detail = useResource<BillingDetail>(`/encounters/${id}/billing`)
  const visit = useResource<Encounter>(`/encounters/${id}`)
  const [action, setAction] = useState<PendingAction | null>(null)
  const [print, setPrint] = useState<Payment | null>(null)
  const encounter = visit.data
  const billing = detail.data
  const refresh = () => { detail.reload(); visit.reload() }
  if (!encounter) return <ResourceOrSpin resource={visit} />
  if (!billing) return <><Identity encounter={encounter} back="#/billing" /><ResourceOrSpin resource={detail} /></>
  const { financial, charges, payments, reconciliation_issues: issues } = billing
  const mayCollect = !['CANCELLED', 'COMPLETED'].includes(encounter.status) &&
    financial.balance > 0 && !financial.reconciliation_required

  function chargeAction(charge: Charge, command: 'adjust' | 'cancel') {
    const adjust = command === 'adjust' && financial.paid === 0
    setAction({
      title: financial.paid > 0 ? 'Ghi yêu cầu đối chiếu' : adjust ? 'Điều chỉnh phí' : 'Hủy khoản phí',
      path: `/charges/${charge.id}/${command}`, version: charge.version, reason: true, danger: command === 'cancel' && financial.paid === 0,
      description: financial.paid > 0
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

  return <>
    <Identity encounter={{ ...encounter, financial }} back="#/billing" />
    <ResourceError error={detail.error ?? visit.error} retry={refresh} />
    <div className="metric-grid three">
      <Metric label="Tổng phí hiệu lực" icon={<ReceiptText size={20} />} value={money(financial.total)} tone="blue" />
      <Metric label="Đã thu" icon={<Banknote size={20} />} value={money(financial.paid)} tone="green" />
      <Metric label="Còn phải thu" icon={<Wallet size={20} />} value={money(financial.balance)} tone="amber" />
    </div>
    <Panel title="Khoản phí theo nguồn" extra={<Space wrap>
      <RefreshButton onClick={refresh} loading={detail.loading} />
      {mayCollect && <Button type="primary" icon={<CreditCard size={16} />} onClick={() => setAction({
        title: 'Ghi nhận thanh toán', path: `/encounters/${id}/payments`, version: encounter.version, idempotent: true,
        initial: { amount: financial.balance, method: 'CASH' }, okText: 'Ghi nhận thu',
        description: `Số dư còn phải thu: ${money(financial.balance)}`,
        fields: <>
          <div className="form-grid">
            <Form.Item name="amount" label="Số tiền (đồng)" rules={required}>
              <InputNumber min={1} max={Math.min(financial.balance, 1_000_000_000_000)} precision={0} className="full-width" /></Form.Item>
            <Form.Item name="method" label="Phương thức" rules={required}>
              <Select options={Object.entries(methods).map(([value, label]) => ({ value, label }))} /></Form.Item>
          </div>
          <Form.Item name="reference" label="Mã tham chiếu / Ghi chú"><Input maxLength={120} /></Form.Item>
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
            ? financial.paid > 0
              ? <Button type="link" onClick={() => chargeAction(charge, 'cancel')}>Đối chiếu</Button>
              : <Space size={0}>
                <Button type="link" onClick={() => chargeAction(charge, 'adjust')}>Sửa</Button>
                <Button type="link" danger onClick={() => chargeAction(charge, 'cancel')}>Hủy</Button>
              </Space> : '—' },
        ]} />
    </Panel>
    <Panel title="Giao dịch đã ghi nhận">
      <Table<Payment> rowKey="id" dataSource={payments} scroll={{ x: 665 }} pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có giao dịch" /> }}
        columns={[
          { title: 'Mã giao dịch', render: (_, row) => <RowPair primary={<span className="mono">{row.code}</span>} secondary={dateTime(row.paid_at)} /> },
          { title: 'Số tiền', dataIndex: 'amount', render: money },
          { title: 'Phương thức', render: (_, row) => <RowPair primary={methods[row.method]} secondary={row.reference ?? undefined} /> },
          { title: 'Thu ngân', render: (_, row) => nameOf(row.cashier) },
          { title: '', render: (_, row) => <Button icon={<Printer size={15} />} onClick={() => setPrint(row)}>In chứng từ</Button> },
        ]} />
    </Panel>
    <Panel title="Đối chiếu" extra={<Button icon={<Plus size={16} />} onClick={() => setAction({
      title: 'Mở vấn đề đối chiếu', path: `/encounters/${id}/reconciliation-issues`, reason: true,
      description: 'Ghi rõ khoản phí hoặc giao dịch cần kiểm tra.',
    })}>Mở vấn đề</Button>}>
      <Table<ReconciliationIssue> rowKey="id" dataSource={issues} scroll={{ x: 675 }} pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có vấn đề đối chiếu" /> }}
        columns={[
          { title: 'Vấn đề', render: (_, row) => <RowPair primary={row.reason} secondary={dateTime(row.created_at)} /> },
          { title: 'Trạng thái', dataIndex: 'status', render: value => <Status value={value} /> },
          { title: 'Kết luận', dataIndex: 'resolution_note', render: value => value || '—' },
          { title: '', render: (_, row) => row.status === 'OPEN' && <Button icon={<FileWarning size={15} />} onClick={() => setAction({
            title: 'Xác nhận kết quả đối chiếu', path: `/reconciliation-issues/${row.id}/resolve`, version: row.version,
            description: 'Ghi kết luận kiểm tra vào nhật ký đối chiếu.', reason: true, okText: 'Lưu kết luận',
          })}>Đối chiếu xong</Button> },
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
  </>
}
