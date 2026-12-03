import { Alert, Button, Checkbox, Form, Input, InputNumber, Pagination, Select, Table } from 'antd'
import { ArrowLeft, ArrowRight, CheckCircle2, FlaskConical, Search, Timer, Upload } from 'lucide-react'
import { useState } from 'react'
import { api, mutationKey, query, useMutation, useResource } from './api'
import { ResultValue } from './clinical'
import { ResourceOrSpin } from './encounters'
import {
  ActionDialog, dateTime, FormModal, Metric, NoRows, Panel, RefreshButton,
  ResourceError, RowPair, Status, statusLabels, Title,
} from './shared'
import type { PendingAction, Values } from './shared'
import type { Page, ResultHistory, ServiceItem, ServiceResult, SessionUser } from './types'

const itemStatuses = ['PENDING', 'NEEDS_INFO', 'IN_PROGRESS', 'AMENDING', 'AWAITING_APPROVAL', 'COMPLETED', 'CANCELLED']

export function ClsWorkspace({ user, id }: { user: SessionUser; id?: string }) {
  return id ? <ItemDetail key={id} id={id} user={user} /> : <ClsList user={user} />
}

function ClsList({ user }: { user: SessionUser }) {
  const [page, setPage] = useState(1)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState<string>()
  const [mine, setMine] = useState(false)
  const resource = useResource<Page<ServiceItem>>(query('/lab/items', { status, q, page, page_size: 16,
    assigned_to: mine ? user.id : undefined }))
  const pending = useResource<Page<ServiceItem>>(query('/lab/items', { status: 'PENDING', page_size: 1 }))
  const running = useResource<Page<ServiceItem>>(query('/lab/items', { status: 'IN_PROGRESS', page_size: 1 }))
  const awaiting = useResource<Page<ServiceItem>>(query('/lab/items', { status: 'AWAITING_APPROVAL', page_size: 1 }))
  const refresh = () => { resource.reload(); pending.reload(); running.reload(); awaiting.reload() }
  return <>
    <Title title="Cận lâm sàng" description="Tiếp nhận chỉ định và theo dõi kết quả trong bộ phận của bạn." />
    <div className="metric-grid three">
      <Metric label="Chờ tiếp nhận" icon={<FlaskConical size={20} />} value={pending.data?.total ?? '—'} tone="blue" />
      <Metric label="Đang thực hiện" icon={<Timer size={20} />} value={running.data?.total ?? '—'} tone="purple" />
      <Metric label="Chờ duyệt" icon={<CheckCircle2 size={20} />} value={awaiting.data?.total ?? '—'} tone="amber" />
    </div>
    <Panel title="Mục chỉ định" extra={<RefreshButton loading={resource.loading} onClick={refresh} />}>
      <div className="filters">
        <Input.Search className="search" aria-label="Tìm mục chỉ định" allowClear
          placeholder="Tên bệnh nhân, mã phiếu hoặc dịch vụ"
          onSearch={value => { setQ(value.trim()); setPage(1) }} enterButton={<Search size={16} />} />
        <Select aria-label="Trạng thái chỉ định" placeholder="Tất cả trạng thái" allowClear value={status}
          options={itemStatuses.map(value => ({ value, label: statusLabels[value] }))}
          onChange={value => { setStatus(value); setPage(1) }} />
        <Checkbox checked={mine} onChange={event => { setMine(event.target.checked); setPage(1) }}>Mục tôi phụ trách</Checkbox>
      </div>
      <ResourceError error={resource.error} retry={refresh} />
      <Table<ServiceItem> rowKey="id" dataSource={resource.data?.items ?? []} loading={resource.loading} scroll={{ x: 805 }}
        pagination={{ current: page, pageSize: 16, total: resource.data?.total ?? 0, showSizeChanger: false, onChange: setPage }}
        locale={{ emptyText: <NoRows text="Chưa có mục chỉ định phù hợp" /> }}
        columns={[
          { title: 'Dịch vụ', render: (_, row) => <RowPair primary={row.service.name} secondary={row.service.code} /> },
          { title: 'Bệnh nhân', render: (_, row) => <RowPair primary={row.patient.full_name} secondary={row.patient.code} /> },
          { title: 'Lượt / Phiếu', render: (_, row) => <RowPair primary={<span className="mono">{row.encounter_code}</span>} secondary={row.order_code} /> },
          { title: 'Trạng thái', dataIndex: 'status', width: 160, render: value => <Status value={value} /> },
          { title: '', width: 76, render: (_, row) => <a className="table-link" href={`#/cls/${row.id}`}>Mở <ArrowRight size={14} /></a> },
        ]} />
    </Panel>
  </>
}

function ItemDetail({ id, user }: { id: string; user: SessionUser }) {
  const [page, setPage] = useState(1)
  const resource = useResource<ResultHistory>(query(`/lab/items/${id}/results`, { page }))
  const [action, setAction] = useState<PendingAction | null>(null)
  const [editor, setEditor] = useState<ServiceResult | 'new' | null>(null)
  const [upload, setUpload] = useState<ServiceResult | null>(null)
  const [file, setFile] = useState<{ blob: File; key: string }>()
  const [assigning, setAssigning] = useState(false)
  const technicians = useResource<{ items: { id: string; display_name: string }[] }>(assigning ? `/lab/items/${id}/assignees` : null)
  const mutate = useMutation()
  const data = resource.data
  if (!data) return <ResourceOrSpin resource={resource} />
  const item = data.item
  const canEnter = user.roles.includes('CLS')
  const canConfirm = user.roles.includes('CLS_CONFIRM')
  const assigned = canEnter && item.assigned_to === user.id
  const draft = data.draft
  const current = data.effective_result
  const forReview = item.status === 'AWAITING_APPROVAL'
  const canReassign = canConfirm && ['IN_PROGRESS', 'AMENDING', 'AWAITING_APPROVAL'].includes(item.status)

  function itemAction(command: string, title: string, reason = false) {
    setAction({ path: `/service-order-items/${id}/${command}`, title, version: item.version,
      description: item.service.name, reason, idempotent: true })
  }

  function resultAction(entry: ServiceResult, command: 'submit' | 'return' | 'confirm' | 'revise' | 'withdraw' | 'discard', title: string) {
    const resultCommands = { return: 'return', confirm: 'confirm', revise: 'amendments', withdraw: 'revoke', discard: 'discard' }
    const path = command === 'submit' ? `/lab/items/${id}/result-submit` : `/lab/results/${entry.id}/${resultCommands[command]}`
    const payload = command === 'submit' ? { result_id: entry.id, expected_item_version: item.version }
      : command === 'return' || command === 'confirm' ? { expected_item_version: item.version } : undefined
    setAction({ path, title, version: entry.version,
      description: `${item.service.name} · v${entry.version_no}`,
      payload, idempotent: true,
      reason: ['return', 'revise', 'withdraw', 'discard'].includes(command), danger: command === 'withdraw' || command === 'discard' })
  }

  function saveResult(values: Values) {
    const payload = { text_value: values.text_value ?? '', interpretation: values.interpretation ?? '',
      numeric_value: values.numeric_value ?? null, unit: values.numeric_value == null ? null : values.unit || null }
    const version = editor === 'new' ? undefined : editor?.version
    return mutate(`/lab/items/${id}/result-draft`, 'PUT', { ...payload, expected_version: version })
  }

  async function uploadFile() {
    if (!file || !upload) throw new Error('Chọn tệp để đính kèm.')
    const form = new FormData()
    form.set('file', file.blob)
    form.set('expected_result_version', String(upload.version))
    return api(`/lab/results/${upload.id}/attachments`, { method: 'POST', body: form, key: file.key })
  }

  return <>
    <a className="back-link" href="#/cls"><ArrowLeft size={16} /> Về danh sách chỉ định</a>
    <Title title={item.service.name} description={<>
      <strong>{item.patient.full_name}</strong> · <span className="mono">{item.patient.code} · {item.encounter_code}</span>
    </>} actions={<Status value={item.status} />} />
    <ResourceError error={resource.error} retry={resource.reload} />
    <Panel title="Thông tin chỉ định" extra={<RefreshButton loading={resource.loading} onClick={resource.reload} />}>
      <dl className="definition-grid">
        <div><dt>Mã phiếu</dt><dd className="mono">{item.order_code}</dd></div>
        <div><dt>Mã dịch vụ</dt><dd className="mono">{item.service.code}</dd></div>
        <div><dt>Ngày nhận mục</dt><dd>{dateTime(item.accepted_at)}</dd></div>
        {item.note && <div className="span-all"><dt>Ghi chú</dt><dd className="saved-text">{item.note}</dd></div>}
        {item.repeat_reason && <div className="span-all"><dt>Lý do chỉ định lặp</dt><dd>{item.repeat_reason}</dd></div>}
        {item.supplement_reason && <div className="span-all"><dt>Yêu cầu bổ sung</dt><dd className="saved-text">{item.supplement_reason}</dd></div>}
      </dl>
      {canEnter && item.status === 'PENDING' && <div className="action-line">
        <Button type="primary" onClick={() => itemAction('accept', 'Nhận thực hiện')}>Nhận thực hiện</Button>
        <Button onClick={() => itemAction('request-info', 'Yêu cầu bác sĩ bổ sung', true)}>Yêu cầu bổ sung</Button>
      </div>}
      {canEnter && canConfirm && item.assignee_available === false &&
        ['IN_PROGRESS', 'AMENDING'].includes(item.status) &&
        <div className="action-line"><Button onClick={() => itemAction('takeover', 'Tiếp quản mục', true)}>Tiếp quản mục</Button></div>}
      {canReassign && <Button onClick={() => setAssigning(true)}>Phân lại kỹ thuật viên</Button>}
      {canReassign && !current && <Button danger onClick={() => setAction({
        path: `/lab/items/${id}/cancel`, title: 'Kết thúc mục không thực hiện được', version: item.version,
        payload: { mode: 'UNPERFORMABLE' }, reason: true, danger: true, idempotent: true,
      })}>Không thực hiện được</Button>}
    </Panel>
    <Panel title="Kết quả cận lâm sàng" extra={assigned && !draft && !current && item.status === 'IN_PROGRESS'
      && !item.first_confirmed_at && <Button type="primary" onClick={() => setEditor('new')}>Ghi kết quả</Button>}>
      {!data.items.length && <NoRows text="Chưa có kết quả" />}
      {current && <article className="section-line">
        <h3>Bản có hiệu lực · v{current.version_no} <Status value={current.status} /></h3>
        <p className="section-meta">{dateTime(current.confirmed_at)}</p>
        <ResultValue result={current} />
        {canConfirm && <div className="action-line">
          {!draft && <Button onClick={() => resultAction(current, 'revise', 'Tạo bản điều chỉnh')}>Tạo bản điều chỉnh</Button>}
          <Button danger onClick={() => resultAction(current, 'withdraw', 'Thu hồi kết quả')}>Thu hồi kết quả</Button>
        </div>}
      </article>}
      {draft && <article className="section-line">
        <h3>Bản nháp · v{draft.version_no} <Status value={forReview ? 'AWAITING_APPROVAL' : draft.status} /></h3>
        {draft.revision_reason && <p className="section-meta">Lý do điều chỉnh · {draft.revision_reason}</p>}
        {draft.return_reason && <Alert type="warning" showIcon title="Yêu cầu sửa kết quả" description={draft.return_reason} />}
        <ResultValue result={draft} onRemoveFile={assigned && !forReview ? entry => setAction({
          path: `/lab/attachments/${entry.id}/remove`, title: 'Bỏ tệp đính kèm', version: draft.version,
          description: entry.file_name, reason: true, danger: true, idempotent: true,
        }) : undefined} />
        <div className="action-line">
          {assigned && !forReview && <>
            <Button onClick={() => setEditor(draft)}>Sửa kết quả</Button>
            <Button disabled={draft.attachments.length >= 5} icon={<Upload size={15} />}
              onClick={() => { setUpload(draft); setFile(undefined) }}>Đính kèm tệp</Button>
            <Button type="primary" onClick={() => resultAction(draft, 'submit', 'Gửi kết quả duyệt')}>Gửi duyệt</Button>
          </>}
          {canConfirm && forReview && <>
            <Button onClick={() => resultAction(draft, 'return', 'Trả lại kết quả')}>Trả lại</Button>
            <Button type="primary" onClick={() => resultAction(draft, 'confirm', 'Xác nhận kết quả')}>Xác nhận kết quả</Button>
          </>}
          {((!draft.supersedes_id && assigned && !forReview) || (draft.supersedes_id && canConfirm)) &&
            <Button danger onClick={() => resultAction(draft, 'discard', 'Bỏ kết quả nháp')}>Bỏ bản nháp</Button>}
        </div>
      </article>}
      {!current && item.first_confirmed_at && <Alert type="warning" showIcon title="Kết quả hiện chưa có bản hiệu lực." />}
      {data.items.some(entry => !['DRAFT', 'CONFIRMED'].includes(entry.status)) &&
        <h3 className="section-line">Lịch sử kết quả</h3>}
      {data.items.filter(entry => !['DRAFT', 'CONFIRMED'].includes(entry.status)).map(entry => <article className="section-line" key={entry.id}>
        <h3>Phiên bản {entry.version_no} <Status value={entry.status} /></h3>
        {entry.revision_reason && <p className="section-meta">Điều chỉnh · {entry.revision_reason}</p>}
        {entry.withdrawal_reason && <p className="section-meta">Thu hồi · {entry.withdrawal_reason}</p>}
        {entry.discard_reason && <p className="section-meta">Bỏ nháp · {entry.discard_reason}</p>}
        <ResultValue result={entry} />
        {canConfirm && !current && !draft && ['WITHDRAWN', 'REVOKED'].includes(entry.status) && entry.confirmed_at &&
          entry.id === data.latest_confirmed_result_id &&
          <Button className="action-line" onClick={() => resultAction(entry, 'revise', 'Tạo bản điều chỉnh')}>Tạo bản điều chỉnh</Button>}
      </article>)}
      <Pagination current={page} pageSize={data.page_size} total={data.total} showSizeChanger={false} hideOnSinglePage onChange={setPage} />
    </Panel>
    {action && <ActionDialog action={action} onClose={() => setAction(null)} refresh={resource.reload} />}
    {assigning && <FormModal title="Phân lại kỹ thuật viên" onClose={() => setAssigning(false)}
      onSaved={resource.reload} reload={resource.reload}
      submit={values => mutate(`/lab/items/${id}/reassign`, 'POST', { ...values, expected_version: item.version }, true)}
      fields={<>
        <ResourceError error={technicians.error} retry={technicians.reload} />
        <Form.Item label="Kỹ thuật viên nhận mục" name="assigned_to" rules={[{ required: true }]}>
          <Select loading={technicians.loading} showSearch optionFilterProp="label" options={technicians.data?.items
            .filter(technician => technician.id !== item.assigned_to)
            .map(technician => ({ value: technician.id, label: technician.display_name }))} />
        </Form.Item>
        <Form.Item label="Lý do phân lại" name="reason" rules={[{ required: true, min: 3, whitespace: true }]}>
          <Input.TextArea rows={2} maxLength={500} />
        </Form.Item>
      </>} />}
    {editor && <FormModal title="Ghi kết quả cận lâm sàng"
      initial={editor === 'new' ? { unit: item.service.default_unit } : { text_value: editor.text_value,
        numeric_value: editor.numeric_value, unit: editor.unit ?? item.service.default_unit, interpretation: editor.interpretation }}
      onClose={() => setEditor(null)} onSaved={resource.reload} reload={resource.reload} submit={saveResult} okText="Lưu bản nháp"
      fields={<>
        {item.service.result_kind !== 'NUMERIC' && <Form.Item label="Kết quả văn bản" name="text_value">
          <Input.TextArea rows={5} maxLength={20000} /></Form.Item>}
        {['ANY', 'NUMERIC'].includes(item.service.result_kind) && <div className="form-grid">
          <Form.Item label="Giá trị đo" name="numeric_value">
            <InputNumber<string> stringMode min="-999999999999.999999" max="999999999999.999999" precision={6} className="full-width" />
          </Form.Item>
          <Form.Item label="Đơn vị" name="unit"><Input disabled={!!item.service.default_unit} maxLength={40} /></Form.Item>
        </div>}
        <Form.Item label="Diễn giải" name="interpretation"><Input.TextArea rows={3} maxLength={20000} /></Form.Item>
        <p className="help-text">Sau khi lưu nháp, bạn có thể đính kèm tệp PDF, PNG hoặc JPEG.</p>
      </>} />}
    {upload && <FormModal title="Đính kèm tệp kết quả" onClose={() => setUpload(null)} onSaved={resource.reload}
      reload={resource.reload} okText="Tải tệp lên" submit={uploadFile}
      fields={<Form.Item label="Tệp kết quả" name="attachment" extra="PDF, PNG hoặc JPEG. Tối đa 10 MiB mỗi tệp." rules={[
        { validator: async () => {
          if (!file) throw new Error('Chọn tệp cần đính kèm.')
          if (file.blob.size > 10 * 1024 * 1024) throw new Error('Dung lượng tối đa là 10 MiB.')
        } },
      ]}>
        <input type="file" accept="application/pdf,image/png,image/jpeg"
          onChange={event => {
            const blob = event.target.files?.[0]
            setFile(blob ? { blob, key: mutationKey() } : undefined)
          }} />
      </Form.Item>} />}
  </>
}
