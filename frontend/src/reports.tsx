import { Alert, Button, Checkbox, Form, Input, Select, Space, Table } from 'antd'
import { BarChart3, CalendarCheck2, Clock3, FlaskConical, Wallet } from 'lucide-react'
import { useState } from 'react'
import { query, useResource } from './api'
import { dateOnly, dateTime, formatNumber, localDate, Metric, money, NoRows, Panel, RefreshButton, ResourceError,
  Status, Title } from './shared'
import type { Catalog, Page } from './types'

interface Metrics {
  visits: number
  completed: number
  waiting: number
  average_wait_minutes: number | null
  cls_items: number
  cls_confirmed: number
  cls_cancelled: number
  average_turnaround_minutes: number | null
  revenue: number
}

interface Daily extends Metrics { report_date: string }
interface DepartmentMetric extends Metrics { department_code: string; department_name: string }

interface WarehouseReport {
  status: 'DISABLED' | 'AVAILABLE' | 'UNAVAILABLE'
  cnpm: { status: 'AVAILABLE' | 'UNAVAILABLE' | 'NOT_SYNCED' | 'STALE'; last_success_at: string | null; days?: Daily[] } | null
  historical: {
    status: 'AVAILABLE' | 'UNAVAILABLE'; last_success_at: string | null
    days: { report_date: string; arrival_count: number }[]
  } | null
}

interface Report {
  start: string
  end: string
  observed_at: string
  totals: Metrics
  days: Daily[]
  departments: DepartmentMetric[]
  dw: WarehouseReport
}

interface FinanceMetrics {
  gross_paid: number
  refunded_total: number
  corrections_up: number
  corrections_down: number
  correction_total: number
  net_recorded: number
}

interface FinanceReport {
  totals: FinanceMetrics
  days: (FinanceMetrics & { report_date: string })[]
  outstanding: { amount_due: number; refund_due: number }
}

interface OperationsReport {
  observed_at: string
  visits: number
  cancelled: number
  first_completed: number
  current_work: Record<string, number>
  lab: { department_id: number; department_name: string; pending: number; awaiting_approval: number }[]
  open_issues: number
}

interface OperationsIssue {
  id: number
  kind: string
  created_at: string
  encounter_id: number
  encounter_code: string
}

interface OperationsFilters {
  from: string
  to: string
  room_id?: number
  doctor_id?: number
  include_overdue: boolean
}

export function OperationsWorkspace({ catalog }: { catalog?: Catalog }) {
  const [filters, setFilters] = useState<OperationsFilters>({ from: localDate(), to: localDate(), include_overdue: true })
  const [issuePage, setIssuePage] = useState<number>()
  const params = { ...filters, include_overdue: filters.include_overdue ? 'true' : 'false' }
  const summary = useResource<OperationsReport>(query('/reports/operations', params))
  const issues = useResource<Page<OperationsIssue>>(issuePage ? query('/reports/operations', {
    ...params, detail: 'issues', page: issuePage, page_size: 20,
  }) : null)
  const report = summary.data
  const statuses = ['RECEIVED', 'WAITING', 'IN_EXAM', 'WAITING_CLS', 'CLINICAL_DONE']
  return <>
    <Title title="Vận hành ngoại trú" description={report && `Cập nhật ${dateTime(report.observed_at)}`}
      actions={<RefreshButton loading={summary.loading || issues.loading} onClick={() => { summary.reload(); issues.reload() }} />} />
    <Panel title="Bộ lọc vận hành">
      <Form layout="vertical" initialValues={filters} onFinish={values => { setFilters(values); setIssuePage(undefined) }}>
        <div className="form-grid">
          <Form.Item label="Từ ngày" name="from" rules={[{ required: true }]}><Input type="date" /></Form.Item>
          <Form.Item label="Đến ngày" name="to" rules={[{ required: true }]}><Input type="date" /></Form.Item>
          <Form.Item label="Phòng khám" name="room_id"><Select allowClear showSearch optionFilterProp="label"
            options={catalog?.rooms.map(room => ({ value: room.id, label: room.name }))} /></Form.Item>
          <Form.Item label="Bác sĩ" name="doctor_id"><Select allowClear showSearch optionFilterProp="label"
            options={catalog?.doctors.map(doctor => ({ value: doctor.id, label: doctor.display_name }))} /></Form.Item>
          <Form.Item name="include_overdue" valuePropName="checked"><Checkbox>Tính cả công việc còn tồn ngoài kỳ</Checkbox></Form.Item>
        </div>
        <Button type="primary" htmlType="submit" loading={summary.loading}>Áp dụng bộ lọc</Button>
      </Form>
    </Panel>
    <ResourceError error={summary.error} retry={summary.reload} />
    {report && <>
      <div className="metric-grid">
        <Metric label="Tiếp nhận trong kỳ" value={formatNumber(report.visits)} icon={<BarChart3 size={20} />} />
        <Metric label="Lượt đã hủy trong số tiếp nhận" value={formatNumber(report.cancelled)} icon={<CalendarCheck2 size={20} />} tone="amber" />
        <Metric label="Hoàn tất lần đầu trong kỳ" value={formatNumber(report.first_completed)} icon={<CalendarCheck2 size={20} />} tone="green" />
      </div>
      <Panel title="Công việc hiện tại">
        <dl className="definition-grid">
          {statuses.map(status => <div key={status}><dt><Status value={status} /></dt>
            <dd>{formatNumber(report.current_work[status] ?? 0)}</dd></div>)}
        </dl>
      </Panel>
      <Panel title="Cận lâm sàng đang xử lý">
        <Table rowKey="department_id" dataSource={report.lab} pagination={false} columns={[
          { title: 'Khoa', dataIndex: 'department_name' }, { title: 'Mục đang xử lý', dataIndex: 'pending' },
          { title: 'Chờ duyệt', dataIndex: 'awaiting_approval' },
        ]} locale={{ emptyText: <NoRows text="Không có mục CLS đang xử lý" /> }} />
      </Panel>
      <Panel title={`Vấn đề đối chiếu đang mở (${formatNumber(report.open_issues)})`}
        extra={<Button onClick={() => setIssuePage(issuePage ? undefined : 1)}>{issuePage ? 'Thu gọn' : 'Xem danh sách'}</Button>}>
        {issuePage && <>
          <ResourceError error={issues.error} retry={issues.reload} />
          <Table<OperationsIssue> rowKey="id" dataSource={issues.data?.items ?? []} loading={issues.loading}
            pagination={{ current: issuePage, pageSize: 20, total: issues.data?.total, onChange: setIssuePage, showSizeChanger: false }}
            columns={[
              { title: 'Lượt khám', render: (_, issue) => <a href={`#/reconciliation/${issue.encounter_id}`}>{issue.encounter_code}</a> },
              { title: 'Thời điểm mở', dataIndex: 'created_at', render: dateTime },
            ]} locale={{ emptyText: <NoRows text="Không có vấn đề đối chiếu đang mở" /> }} />
        </>}
      </Panel>
    </>}
  </>
}

const waitMinutes = (minutes: number | null) => minutes === null ? '—' : `${formatNumber(minutes)} phút`

function startOfWeek() {
  const date = new Date(`${localDate()}T00:00:00.000Z`)
  date.setUTCDate(date.getUTCDate() - 6)
  return date.toISOString().slice(0, 10)
}

export function ReportsWorkspace({ financeOnly = false }: { financeOnly?: boolean }) {
  const [range, setRange] = useState({ start: startOfWeek(), end: localDate() })
  const resource = useResource<Report>(financeOnly ? null : query('/reports/outpatient-summary', range))
  const report = resource.data
  const totals = report?.totals
  const days = report?.days ?? []
  const maxVisits = Math.max(1, ...days.map(day => day.visits))
  return <>
    <Title title={financeOnly ? 'Báo cáo tài chính' : 'Báo cáo ngoại trú'}
      description={financeOnly ? undefined : 'Theo dõi lượt khám, cận lâm sàng và tiền thực thu theo ngày.'}
      actions={financeOnly ? undefined : <RefreshButton onClick={resource.reload} loading={resource.loading} />} />
    <Panel title="Khoảng thời gian" subtitle={report && `Cập nhật từ hệ thống nghiệp vụ lúc ${dateTime(report.observed_at)}`}>
      <Form layout="inline" className="report-range" initialValues={range} onFinish={values => setRange(values)}>
        <Form.Item label="Từ ngày" name="start" rules={[{ required: true, message: 'Chọn ngày bắt đầu.' }]}><Input type="date" /></Form.Item>
        <Form.Item label="Đến ngày" name="end" dependencies={['start']} rules={[
          { required: true, message: 'Chọn ngày kết thúc.' },
          form => ({ async validator(_, value: string) {
            if (value && value < form.getFieldValue('start')) throw new Error('Ngày kết thúc phải từ ngày bắt đầu trở đi.')
          } }),
        ]}><Input type="date" /></Form.Item>
        <Button type="primary" htmlType="submit" loading={resource.loading}>Xem báo cáo</Button>
      </Form>
    </Panel>
    <ResourceError error={resource.error} retry={resource.reload} />
    {!financeOnly && <div className="metric-grid">
      <Metric label="Lượt ngoại trú" value={totals ? formatNumber(totals.visits) : '—'} icon={<BarChart3 size={20} />} tone="blue" />
      <Metric label="Đã hoàn tất" value={totals ? formatNumber(totals.completed) : '—'} icon={<CalendarCheck2 size={20} />} tone="green" />
      <Metric label="Chờ khám trung bình" value={totals ? waitMinutes(totals.average_wait_minutes) : '—'} icon={<Clock3 size={20} />} tone="amber"
        hint={totals ? `${totals.waiting} lượt đang chờ khám` : undefined} />
      <Metric label="Tiền thực thu" value={totals ? money(totals.revenue) : '—'} icon={<Wallet size={20} />} />
    </div>}
    {report && <Panel title="Lượt khám theo ngày" subtitle={`${dateOnly(report.start)} – ${dateOnly(report.end)}`}>
      {days.some(day => day.visits > 0) ? <div className="report-chart" role="list" aria-label="Lượt khám theo ngày">
        {days.slice(-31).map(day => <div className="report-bar" role="listitem" key={day.report_date}>
          <span>{dateOnly(day.report_date)}</span><div className="report-track" aria-hidden><div className="report-fill"
            style={{ width: `${day.visits * 100 / maxVisits}%` }} /></div><strong>{day.visits}</strong>
        </div>)}
        {days.length > 31 && <p className="help-text">Biểu đồ hiển thị 31 ngày cuối của kỳ báo cáo.</p>}
      </div> : <NoRows text="Chưa có lượt khám trong kỳ báo cáo" />}
    </Panel>}
    {report && <Panel title="Tổng hợp theo khoa / bộ phận" extra={<Space size={7}><FlaskConical size={16} />
      <span className="section-meta">CLS: {totals?.cls_confirmed ?? 0}/{totals?.cls_items ?? 0} mục đã xác nhận</span></Space>}>
      <Table<DepartmentMetric> rowKey="department_code" dataSource={report.departments} scroll={{ x: 820 }}
        pagination={{ hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <NoRows text="Chưa có hoạt động theo khoa" /> }}
        columns={[
          { title: 'Khoa / bộ phận', dataIndex: 'department_name' },
          { title: 'Lượt khám', dataIndex: 'visits' },
          { title: 'Hoàn tất', dataIndex: 'completed' },
          { title: 'Chờ trung bình', dataIndex: 'average_wait_minutes', render: waitMinutes },
          { title: 'Mục CLS', dataIndex: 'cls_items' },
          { title: 'CLS trung bình', dataIndex: 'average_turnaround_minutes', render: waitMinutes },
          { title: 'Tiền thực thu', dataIndex: 'revenue', render: money },
        ]} />
    </Panel>}
    <FinancePanel start={range.start} end={range.end} />
    {report && <Warehouse report={report.dw} />}
  </>
}

function FinancePanel({ start, end }: { start: string; end: string }) {
  const [method, setMethod] = useState<string>()
  const resource = useResource<FinanceReport>(query('/reports/finance', { from: start, to: end, method }))
  const finance = resource.data
  const fields = [
    ['Tổng ghi thu', 'gross_paid'], ['Ghi hoàn', 'refunded_total'], ['Sửa tăng', 'corrections_up'],
    ['Sửa giảm', 'corrections_down'], ['Sửa ghi nhận ròng', 'correction_total'], ['Ghi nhận thu ròng', 'net_recorded'],
  ] as const
  return <Panel title="Tài chính theo ngày" extra={<Space wrap>
    <Select aria-label="Phương thức tài chính" placeholder="Mọi phương thức" value={method} allowClear
      onChange={setMethod} options={[{ label: 'Tiền mặt', value: 'CASH' }, { label: 'Chuyển khoản', value: 'TRANSFER' }]} />
    <RefreshButton onClick={resource.reload} loading={resource.loading} />
  </Space>}>
    <ResourceError error={resource.error} retry={resource.reload} />
    {finance && <dl className="definition-grid section-line">
      <div><dt>Còn phải thu hiện tại</dt><dd>{money(finance.outstanding.amount_due)}</dd></div>
      <div><dt>Cần hoàn hiện tại</dt><dd>{money(finance.outstanding.refund_due)}</dd></div>
    </dl>}
    <Table rowKey="report_date" dataSource={finance?.days ?? []} loading={resource.loading} scroll={{ x: 940 }}
      pagination={{ pageSize: 10, hideOnSinglePage: true }}
      columns={[
        { title: 'Ngày', dataIndex: 'report_date', render: dateOnly },
        ...fields.map(([title, dataIndex]) => ({ title, dataIndex, render: money })),
      ]} summary={() => finance && <Table.Summary.Row>
        <Table.Summary.Cell index={0}><strong>Tổng kỳ</strong></Table.Summary.Cell>
        {fields.map(([, field], index) => <Table.Summary.Cell key={field} index={index + 1}>
          <strong>{money(finance.totals[field])}</strong>
        </Table.Summary.Cell>)}
      </Table.Summary.Row>} />
  </Panel>
}

function Warehouse({ report }: { report: WarehouseReport }) {
  if (report.status === 'DISABLED') return <Panel title="Kho dữ liệu">
    <Alert type="info" showIcon title="Kết nối kho dữ liệu đang tắt." />
  </Panel>
  const history = report.historical
  const cnpm = report.cnpm
  const labels = {
    AVAILABLE: 'Đã đồng bộ', UNAVAILABLE: 'Chưa đọc được dữ liệu', NOT_SYNCED: 'Chưa đồng bộ', STALE: 'Số liệu đang chờ cập nhật',
  }
  return <Panel title="Kho dữ liệu" subtitle="Dữ liệu tổng hợp từ lần cập nhật gần nhất.">
    {report.status === 'UNAVAILABLE' && <Alert type="warning" showIcon title="Chưa truy cập được kho dữ liệu." />}
    {cnpm && <div className="section-line">
      <h3>Số liệu CNPM</h3>
      <p className="section-meta">{labels[cnpm.status]}
        {cnpm.last_success_at && ` · ${dateTime(cnpm.last_success_at)}`}</p>
    </div>}
    {history?.status === 'AVAILABLE' && <div className="section-line">
      <h3>Lượt đến khám theo kho BTL_DW</h3>
      <p className="section-meta">Lần cập nhật gần nhất: {dateTime(history.last_success_at)}</p>
      <Table rowKey="report_date" dataSource={history.days} pagination={{ pageSize: 8, showSizeChanger: false, hideOnSinglePage: true }}
        locale={{ emptyText: <NoRows text="Không có số liệu trong kỳ báo cáo" /> }}
        columns={[
          { title: 'Ngày', dataIndex: 'report_date', render: dateOnly },
          { title: 'Lượt đến khám', dataIndex: 'arrival_count', render: formatNumber },
        ]} />
    </div>}
  </Panel>
}
