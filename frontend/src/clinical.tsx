import { Alert, Button, Checkbox, Collapse, Form, Input, InputNumber, Modal, Pagination, Select, Space, Table, Tabs } from 'antd'
import { ArrowRight, FileText, Plus, Printer, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { api, query, useMutation, useResource } from './api'
import { DocumentPreview } from './document-print'
import { EncounterHistory, EncounterTable, ResourceOrSpin } from './encounters'
import {
  ActionDialog, CatalogEmpty, dateOnly, dateTime, FormModal, genders, Identity, NoRows, Panel,
  PrintDialog, RefreshButton, ResourceError, RowPair, Status,
} from './shared'
import type { PendingAction, Values } from './shared'
import type {
  Attachment, Catalog, Diagnosis, Encounter, MedicalRecord, MedicalVersion, Page, Prescription, ResultHistory,
  RxLine, ServiceItem, ServiceOrder, ServiceResult,
} from './types'

const required = [{ required: true, message: 'Điền thông tin này.' }]
const vitalFields = [
  { name: 'temperature_c', label: 'Nhiệt độ (°C)', min: 0, max: 60 },
  { name: 'pulse_bpm', label: 'Mạch (nhịp/phút)' },
  { name: 'systolic_bp', label: 'Huyết áp tâm thu (mmHg)' },
  { name: 'diastolic_bp', label: 'Huyết áp tâm trương (mmHg)' },
  { name: 'spo2_percent', label: 'SpO₂ (%)', min: 0, max: 100 },
  { name: 'weight_kg', label: 'Cân nặng (kg)' },
  { name: 'height_cm', label: 'Chiều cao (cm)' },
]
const allergyLabels: Record<string, string> = {
  UNKNOWN: 'Chưa rõ', NONE_KNOWN: 'Chưa ghi nhận dị ứng', HAS_ALLERGIES: 'Có dị ứng đã biết',
}
const dispositionLabels: Record<string, string> = {
  COMPLETED: 'Đã khám xong', LEFT_EARLY: 'Rời trước khi khám xong', REFERRED: 'Chuyển tuyến',
}

function useActions() {
  const [action, setAction] = useState<PendingAction | null>(null)
  return { action, setAction, closeAction: () => setAction(null) }
}

export function ClinicalWorkspace({ id, catalog }: { id: string; catalog?: Catalog }) {
  const [revision, setRevision] = useState(0)
  const [tab, setTab] = useState('record')
  const { action, setAction, closeAction } = useActions()
  const resource = useResource<Encounter>(`/encounters/${id}`, revision)
  const recordResource = useResource<MedicalRecord>(`/encounters/${id}/medical-record`, revision)
  const encounter = resource.data
  const refresh = () => setRevision(value => value + 1)
  if (!encounter) return <ResourceOrSpin resource={resource} />

  function transition(command: string, title: string, description?: string) {
    setAction({
      title, description, path: `/encounters/${id}/${command}`, version: encounter!.version,
      idempotent: ['start', 'reopen', 'complete'].includes(command), reason: command === 'reopen',
    })
  }

  function finishClinical() {
    const record = recordResource.data
    if (!record || !encounter) return
    const results = record.effective_results
    const resultIds = results.map(row => row.id)
    const recorded = record.current?.result_version_ids ?? []
    const needsNote = !record.draft && (encounter.needs_clinical_review || resultIds.length !== recorded.length ||
      resultIds.some((result, index) => result !== recorded[index]))
    setAction({
      title: 'Hoàn thành chuyên môn', path: `/encounters/${id}/clinical-confirmation`,
      payload: { expected_encounter_version: encounter.version, result_version_ids: resultIds,
        draft_version_id: record.draft?.id, no_change_review: needsNote }, idempotent: true,
      description: results.length > 0 ? <>
        <strong>Phiên bản kết quả dùng để chốt khám</strong>
        <ul>{results.map(row => <li key={row.id}>{row.service_name} · v{row.version_no}</li>)}</ul>
      </> : undefined,
      fields: needsNote ? <Form.Item label="Ghi chú rà soát" name="review_note" rules={required}>
        <Input.TextArea rows={3} maxLength={1000} />
      </Form.Item> : undefined,
    })
  }

  return <>
    <Identity encounter={encounter} back="#/doctor" />
    <ResourceError error={resource.error} retry={refresh} />
    {encounter.needs_clinical_review && <Alert type="warning" showIcon title="Cần rà soát chuyên môn"
      description={recordResource.data?.review_tasks.map(task => <div key={task.id}>{task.reason}</div>)} />}
    <Panel title="Điều phối khám" extra={<RefreshButton loading={resource.loading} onClick={refresh} />}>
      <dl className="definition-grid">
        <div><dt>Ngày sinh</dt><dd>{dateOnly(encounter.patient.dob)}</dd></div>
        <div><dt>Giới tính</dt><dd>{genders.find(row => row.value === encounter.patient.gender)?.label ?? '—'}</dd></div>
        <div><dt>Giờ bắt đầu khám</dt><dd>{dateTime(encounter.started_at)}</dd></div>
        <div className="span-all"><dt>Lý do đến khám</dt><dd className="saved-text">{encounter.reason ?? '—'}</dd></div>
      </dl>
      <div className="action-line">
        {encounter.status === 'WAITING' && <Button type="primary" icon={<ArrowRight size={17} />}
          onClick={() => transition('start', 'Bắt đầu khám', 'Ghi nhận giờ bắt đầu và mở hồ sơ chuyên môn.')}>Bắt đầu khám</Button>}
        {encounter.status === 'IN_EXAM' && <Button type="primary" disabled={!recordResource.data}
          onClick={finishClinical}>
          Hoàn thành chuyên môn</Button>}
        {encounter.status === 'CLINICAL_DONE' && <Button type="primary" disabled={!encounter.financial ||
          encounter.financial.balance !== 0 || encounter.financial.reconciliation_required}
          onClick={() => transition('complete', 'Đóng lượt khám', 'Lượt đủ điều kiện khi chuyên môn hoàn tất, số dư bằng 0 và mọi vấn đề đối chiếu đã được xử lý.')}>
          Đóng lượt khám</Button>}
        {['CLINICAL_DONE', 'COMPLETED'].includes(encounter.status) && <Button
          onClick={() => transition('reopen', 'Mở lại để bổ sung chuyên môn')}>Mở lại chuyên môn</Button>}
      </div>
    </Panel>
    <Tabs activeKey={tab} onChange={setTab} items={[
      { key: 'record', label: 'Hồ sơ khám', children: <RecordSection encounter={encounter} resource={recordResource} refresh={refresh} /> },
      { key: 'orders', label: 'Chỉ định CLS', children: <OrdersSection encounter={encounter} catalog={catalog} revision={revision} refresh={refresh} /> },
      { key: 'rx', label: 'Đơn thuốc', children: <PrescriptionsSection encounter={encounter} catalog={catalog} revision={revision} refresh={refresh} /> },
      { key: 'history', label: 'Lịch sử', children: <ClinicalHistory encounter={encounter} revision={revision} /> },
    ]} />
    {action && <ActionDialog action={action} onClose={closeAction} refresh={refresh} />}
  </>
}

function ClinicalHistory({ encounter, revision }: { encounter: Encounter; revision: number }) {
  const [page, setPage] = useState(1)
  const [clinicalPage, setClinicalPage] = useState(1)
  const history = useResource<Page<Encounter>>(query(`/patients/${encounter.patient.id}/encounters`, { page, page_size: 12 }), revision)
  const clinicalHistory = useResource<Page<{
    id: string; code: string; visit_date: string; record: MedicalVersion | null
    results: (ServiceResult & { service_name: string })[]
  }>>(query(`/patients/${encounter.patient.id}/clinical-history`, { page: clinicalPage, page_size: 8 }), revision)
  return <div className="column-stack">
    <EncounterHistory id={encounter.id} revision={revision} />
    <Panel title="Các lượt khám liên quan">
      <ResourceError error={history.error} retry={history.reload} />
      <EncounterTable mode="doctor" rows={history.data?.items ?? []} loading={history.loading}
        pagination={{ current: page, pageSize: 12, total: history.data?.total ?? 0, onChange: setPage }} />
    </Panel>
    <Panel title="Lịch sử chuyên môn">
      <ResourceError error={clinicalHistory.error} retry={clinicalHistory.reload} />
      {clinicalHistory.loading && !clinicalHistory.data && <ResourceOrSpin resource={clinicalHistory} />}
      {!!clinicalHistory.data?.items.length && <Collapse items={clinicalHistory.data.items.map(row => ({
        key: row.id, label: `${row.code} · ${dateOnly(row.visit_date)}`, children: <>
          {row.record && <MedicalEntry record={row.record} title="Hồ sơ đã xác nhận" />}
          {row.results.map(result => <article className="section-line" key={result.id}>
            <h3>{result.service_name} · v{result.version_no} <Status value={result.status} /></h3>
            <ResultValue result={result} />
          </article>)}
          {!row.record && !row.results.length && <NoRows text="Chưa có nội dung đã xác nhận" />}
        </>,
      }))} />}
      {(clinicalHistory.data?.total ?? 0) > 8 && <Pagination current={clinicalPage} pageSize={8}
        total={clinicalHistory.data?.total} onChange={setClinicalPage} showSizeChanger={false} />}
    </Panel>
  </div>
}

function RecordSection({ encounter, resource, refresh }: {
  encounter: Encounter; resource: ReturnType<typeof useResource<MedicalRecord>>; refresh: () => void
}) {
  const [editor, setEditor] = useState<{ version: number; draft: MedicalVersion | null } | null>(null)
  const { action, setAction, closeAction } = useActions()
  const mutate = useMutation()
  const record = resource.data
  const editable = ['IN_EXAM', 'WAITING_CLS', 'CLINICAL_DONE'].includes(encounter.status)
  const draft = record?.draft
  const current = record?.current
  const prior = (record?.history ?? []).filter(row => row.id !== draft?.id && row.id !== current?.id)

  async function compareRecord() {
    const latest = await api<MedicalRecord>(`/encounters/${encounter.id}/medical-record`)
    const canSave = editor?.draft ? latest.draft?.id === editor.draft.id : Boolean(latest.draft || !latest.current)
    if (canSave) setEditor(open => open && { ...open, version: latest.version })
    const stored = latest.draft ?? latest.current
    return { canSave, preview: <div className="form-alert">
      <Alert type="info" showIcon title={canSave
        ? 'Đối chiếu bản trên máy chủ với nội dung đang nhập, sau đó chỉnh và lưu lại.'
        : 'Bản nháp đã được xử lý. Quay lại hồ sơ để mở đúng phiên bản trước khi sửa.'} />
      {stored && <MedicalEntry record={stored} title="Bản trên máy chủ" />}
    </div> }
  }

  return <div className="column-stack">
    <Panel title="Hồ sơ khám" extra={editable && record && (!current || draft) &&
      <Button type="primary" onClick={() => setEditor({ version: record.version, draft: draft ?? null })}>
        {draft ? 'Sửa bản nháp' : 'Ghi nội dung khám'}</Button>}>
      <ResourceError error={resource.error} retry={resource.reload} />
      {resource.loading && !record && <ResourceOrSpin resource={resource} />}
      {record && !draft && !current && <NoRows text="Chưa ghi nội dung khám" />}
      {current && <MedicalEntry record={current} title="Bản đã xác nhận" />}
      {draft && <MedicalEntry record={draft} title="Bản nháp" />}
      {(editable || encounter.status === 'COMPLETED') && record && <div className="action-line">
        {editable && draft && <Button onClick={() => setAction({
          title: 'Xác nhận hồ sơ khám', path: `/medical-records/${record.id}/confirm`, version: record.version,
          description: 'Bản được xác nhận sẽ dùng để hoàn thành chuyên môn.', idempotent: true,
        })}>Xác nhận hồ sơ</Button>}
        {editable && draft && <Button danger onClick={() => setAction({
          title: 'Bỏ bản nháp hồ sơ', path: `/medical-record-versions/${draft.id}/discard`, version: record.version,
          description: 'Bản nháp vẫn có trong lịch sử phiên bản.', reason: true, danger: true, idempotent: true,
        })}>Bỏ bản nháp</Button>}
        {current && !draft && <Button onClick={() => setAction({
          title: 'Tạo bản bổ sung hồ sơ khám', path: `/encounters/${encounter.id}/medical-record/amendments`, reason: true,
          payload: { expected_encounter_version: encounter.version },
          description: 'Bản hiện hành có hiệu lực cho đến khi xác nhận bản bổ sung.', idempotent: true,
        })}>Tạo bản bổ sung</Button>}
      </div>}
    </Panel>
    {prior.length > 0 && <Panel title="Các phiên bản hồ sơ trước">
      {prior.map(row => <MedicalEntry key={row.id} record={row} title={`Phiên bản ${row.version_no}`} />)}
    </Panel>}
    {editor && <FormModal title="Ghi nội dung khám" initial={editor.draft ?? { diagnoses: [], allergy_status: 'UNKNOWN' }}
      onClose={() => setEditor(null)} onSaved={refresh} reviewConflict={compareRecord} warnUnsaved okText="Lưu bản nháp"
      submit={values => mutate(`/encounters/${encounter.id}/medical-record/draft`, 'PUT', {
        expected_version: editor.version, symptoms: values.symptoms ?? '', exam_notes: values.exam_notes ?? '',
        vitals: values.vitals ?? {}, allergy_status: values.allergy_status ?? 'UNKNOWN', allergy_notes: values.allergy_notes || null,
        conclusion: values.conclusion ?? '', disposition: values.disposition || null, follow_up: values.follow_up || null,
        no_diagnosis_reason: values.no_diagnosis_reason || null,
        diagnoses: ((values.diagnoses ?? []) as Diagnosis[]).map(item => ({
          ...item, code: item.code || null, is_primary: item.is_primary ?? false,
        })),
      })}
      fields={<>
        <Form.Item name="symptoms" label="Triệu chứng"><Input.TextArea rows={3} maxLength={8000} /></Form.Item>
        <Form.Item name="exam_notes" label="Nội dung khám"><Input.TextArea rows={3} maxLength={8000} /></Form.Item>
        <div className="form-grid">
          <Form.Item name="allergy_status" label="Tình trạng dị ứng">
            <Select options={Object.entries(allergyLabels).map(([value, label]) => ({ value, label }))} />
          </Form.Item>
          <Form.Item name="allergy_notes" label="Thông tin dị ứng"><Input maxLength={1000} /></Form.Item>
          {vitalFields.map(({ name, label, min, max }) => <Form.Item key={name} name={['vitals', name]} label={label}>
            <InputNumber min={min ?? 0.01} max={max} className="full-width" />
          </Form.Item>)}
        </div>
        <Form.List name="diagnoses">{(fields, { add, remove }) => <>
          {fields.map(field => <div className="editable-row" key={field.key}>
            <div className="form-grid">
              <Form.Item name={[field.name, 'description']} label="Chẩn đoán" rules={required}><Input maxLength={255} /></Form.Item>
              <Form.Item name={[field.name, 'code']} label="Mã chẩn đoán"><Input maxLength={20} /></Form.Item>
            </div>
            <Space wrap>
              <Form.Item name={[field.name, 'is_primary']} valuePropName="checked" noStyle><Checkbox>Chẩn đoán chính</Checkbox></Form.Item>
              <Button type="text" danger icon={<Trash2 size={15} />} aria-label="Bỏ chẩn đoán" onClick={() => remove(field.name)}>Bỏ dòng</Button>
            </Space>
          </div>)}
          <Button type="dashed" icon={<Plus size={16} />} onClick={() => add({ is_primary: fields.length === 0 })}>Thêm chẩn đoán</Button>
        </>}</Form.List>
        <Form.Item name="conclusion" label="Kết luận"><Input.TextArea rows={3} maxLength={8000} /></Form.Item>
        <Form.Item name="disposition" label="Tình trạng kết thúc khám">
          <Select allowClear options={Object.entries(dispositionLabels).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(before, after) => before.disposition !== after.disposition}>
          {form => form.getFieldValue('disposition') === 'LEFT_EARLY' &&
            <Form.Item name="no_diagnosis_reason" label="Lý do chưa có chẩn đoán" preserve={false}>
              <Input.TextArea rows={2} maxLength={500} />
            </Form.Item>}
        </Form.Item>
        <Form.Item name="follow_up" label="Dặn dò và tái khám"><Input.TextArea rows={2} maxLength={1000} /></Form.Item>
      </>} />}
    {action && <ActionDialog action={action} onClose={closeAction} refresh={refresh} />}
  </div>
}

function MedicalEntry({ record, title }: { record: MedicalVersion; title: string }) {
  return <article className="section-line">
    <h3>{title} <Status value={record.status} /></h3>
    <p className="section-meta">v{record.version_no} · {dateTime(record.confirmed_at ?? record.updated_at)}
      {record.confirmer_name && ` · ${record.confirmer_name}`}</p>
    <dl className="definition-grid section-line">
      <div><dt>Triệu chứng</dt><dd className="saved-text">{record.symptoms || '—'}</dd></div>
      <div><dt>Nội dung khám</dt><dd className="saved-text">{record.exam_notes || '—'}</dd></div>
      <div><dt>Dị ứng</dt><dd>{allergyLabels[record.allergy_status]} {record.allergy_notes}</dd></div>
      {vitalFields.filter(({ name }) => record.vitals[name] !== undefined).map(({ name, label }) =>
        <div key={name}><dt>{label}</dt><dd>{record.vitals[name]}</dd></div>)}
      <div><dt>Chẩn đoán</dt><dd>{record.diagnoses.length ? record.diagnoses.map((item, index) => <div key={index}>
        {item.code && <span className="mono">{item.code} · </span>}{item.description}{item.is_primary && ' (chính)'}</div>)
        : record.no_diagnosis_reason || '—'}</dd></div>
      <div><dt>Tình trạng kết thúc khám</dt><dd>{record.disposition ? dispositionLabels[record.disposition] : '—'}</dd></div>
      <div className="span-all"><dt>Kết luận</dt><dd className="saved-text">{record.conclusion || '—'}</dd></div>
      {record.follow_up && <div className="span-all"><dt>Dặn dò và tái khám</dt><dd className="saved-text">{record.follow_up}</dd></div>}
      {record.result_version_ids.length > 0 && <div><dt>Mã phiên bản kết quả đã sử dụng</dt><dd>{record.result_version_ids.join(', ')}</dd></div>}
      {record.review_note && <div className="span-all"><dt>Ghi chú rà soát</dt><dd className="saved-text">{record.review_note}</dd></div>}
      {record.revision_reason && <div className="span-all"><dt>Lý do bổ sung</dt><dd>{record.revision_reason}</dd></div>}
      {record.discard_reason && <div className="span-all"><dt>Lý do bỏ nháp</dt><dd>{record.discard_reason}</dd></div>}
    </dl>
  </article>
}

export function ResultValue({ result, onRemoveFile }: { result: ServiceResult; onRemoveFile?: (file: Attachment) => void }) {
  return <div className="column-stack">
    {result.text_value && <p className="saved-text">{result.text_value}</p>}
    {result.interpretation && <p className="saved-text"><strong>Diễn giải</strong> · {result.interpretation}</p>}
    {result.numeric_value !== null && <p><strong>{result.numeric_value}</strong> {result.unit}</p>}
    {result.attachments.length > 0 && <Space wrap>
      {result.attachments.map(file => <Space key={file.id} size="small">
        <a className="table-link" href={file.download_url} download><FileText size={15} /> {file.file_name}</a>
        {onRemoveFile && <Button size="small" type="text" danger aria-label={`Bỏ tệp ${file.file_name}`}
          icon={<Trash2 size={14} />} onClick={() => onRemoveFile(file)} />}
      </Space>)}
    </Space>}
  </div>
}

function OrdersSection({ encounter, catalog, revision, refresh }: {
  encounter: Encounter; catalog?: Catalog; revision: number; refresh: () => void
}) {
  const [historyItem, setHistoryItem] = useState<ServiceItem | null>(null)
  const [historyPage, setHistoryPage] = useState(1)
  const history = useResource<ResultHistory>(historyItem ? query(`/lab/items/${historyItem.id}/results`, { page: historyPage }) : null, revision)
  const [page, setPage] = useState(1)
  const resource = useResource<Page<ServiceOrder>>(query(`/encounters/${encounter.id}/service-orders`, { page, page_size: 20 }), revision)
  const [editor, setEditor] = useState<ServiceOrder | 'new' | null>(null)
  const [print, setPrint] = useState<ServiceOrder | null>(null)
  const { action, setAction, closeAction } = useActions()
  const editable = ['IN_EXAM', 'WAITING_CLS'].includes(encounter.status)
  const rows = resource.data?.items ?? []
  const order = editor && editor !== 'new' ? editor : undefined
  const services = catalog?.services ?? []
  const mutate = useMutation()

  function itemAction(item: ServiceItem, variant: 'supplement' | 'cancel') {
    const normal = variant === 'cancel' && ['PENDING', 'NEEDS_INFO'].includes(item.status)
    setAction({
      title: variant === 'supplement' ? 'Bổ sung thông tin chỉ định' : 'Hủy mục chỉ định',
      path: normal ? `/lab/items/${item.id}/cancel` : `/service-order-items/${item.id}/${variant}`, version: item.version,
      idempotent: true,
      reason: variant === 'cancel', danger: variant === 'cancel',
      description: item.service.name,
      fields: variant === 'supplement' ? <Form.Item label="Thông tin bổ sung" name="note" rules={required}>
        <Input.TextArea rows={3} maxLength={1000} /></Form.Item> : undefined,
    })
  }

  return <Panel title="Phiếu chỉ định cận lâm sàng" extra={editable &&
    <Button type="primary" icon={<Plus size={16} />} onClick={() => setEditor('new')}>Lập phiếu CLS</Button>}>
    <ResourceError error={resource.error} retry={resource.reload} />
    {!rows.length && (!resource.loading ? <NoRows text="Chưa có phiếu chỉ định" /> : <ResourceOrSpin resource={resource} />)}
    {rows.map(entry => <article className="section-line" key={entry.id}>
      <div className="panel-heading">
        <div><h3><span className="mono">{entry.code}</span> <Status value={entry.status} /></h3>
          {entry.notes && <p className="saved-text">{entry.notes}</p>}
          {entry.sent_at && <p>Đã gửi {dateTime(entry.sent_at)}</p>}</div>
        {entry.sent_at && <Button icon={<Printer size={16} />} onClick={() => setPrint(entry)}>In phiếu</Button>}
      </div>
      {entry.items.map(item => <div className="editable-row" key={item.id}>
        <h3>{item.service.name} <Status value={item.status} /></h3>
        {item.note && <p className="section-meta saved-text">{item.note}</p>}
        {item.repeat_reason && <p className="section-meta">Lý do chỉ định lặp · {item.repeat_reason}</p>}
        {item.supplement_reason && <p className="section-meta">Yêu cầu bổ sung · {item.supplement_reason}</p>}
        {item.effective_result && <div className="section-line">
          <p className="section-meta">Kết quả v{item.effective_result.version_no} · {dateTime(item.effective_result.confirmed_at)}</p>
          <ResultValue result={item.effective_result} />
        </div>}
        {!item.effective_result && item.first_confirmed_at && item.status !== 'CANCELLED' &&
          <Alert type="warning" showIcon title="Kết quả hiện chưa có bản hiệu lực." />}
        {!!item.first_confirmed_at && <Button type="link" onClick={() => { setHistoryPage(1); setHistoryItem(item) }}>Lịch sử kết quả</Button>}
        {editable && entry.sent_at && <div className="action-line">
          {item.status === 'NEEDS_INFO' && <Button onClick={() => itemAction(item, 'supplement')}>Bổ sung</Button>}
          {['PENDING', 'NEEDS_INFO'].includes(item.status) && <Button danger onClick={() => itemAction(item, 'cancel')}>Hủy mục</Button>}
          {['IN_PROGRESS', 'RESULT_DRAFT', 'CONFIRMED'].includes(item.status) && !['COMPLETED', 'CANCELLED'].includes(encounter.status)
            && <Button type="text" onClick={() => itemAction(item, 'cancel')}>Yêu cầu đối chiếu hủy</Button>}
        </div>}
      </div>)}
      {entry.status === 'DRAFT' && editable && <div className="action-line">
        <Button onClick={() => setEditor(entry)}>Sửa phiếu</Button>
        <Button danger onClick={() => setAction({
          title: 'Hủy phiếu nháp', path: `/service-orders/${entry.id}/cancel`, version: entry.version, idempotent: true, reason: true, danger: true,
        })}>Hủy phiếu</Button>
        <Button type="primary" disabled={!entry.items.length} onClick={() => setAction({
          title: 'Gửi phiếu chỉ định', path: `/service-orders/${entry.id}/submit`, version: entry.version, idempotent: true,
          payload: { expected_encounter_version: encounter.version },
          description: `Chuyển ${entry.items.length} mục đến bộ phận cận lâm sàng và ghi phí theo đơn giá hiện hành.`,
        })}>Gửi phiếu</Button>
      </div>}
      {editable && entry.status === 'ACTIVE' && entry.items.every(item => ['PENDING', 'NEEDS_INFO', 'CANCELLED'].includes(item.status)) &&
        <Button danger onClick={() => setAction({
          title: 'Hủy toàn bộ phiếu chỉ định', path: `/service-orders/${entry.id}/cancel`, version: entry.version,
          idempotent: true, reason: true, danger: true,
        })}>Hủy toàn bộ phiếu</Button>}
    </article>)}
    {resource.data && resource.data.total > 20 && <Space className="action-line">
      <Button disabled={page === 1} onClick={() => setPage(page - 1)}>Trang trước</Button>
      <Button disabled={page * 20 >= resource.data.total} onClick={() => setPage(page + 1)}>Trang sau</Button>
    </Space>}
    {historyItem && <Modal open title={`Lịch sử kết quả · ${historyItem.service.name}`} onCancel={() => setHistoryItem(null)} footer={null}>
      <ResourceOrSpin resource={history} />
      {history.data?.item.id === historyItem.id && <>
        {history.data.items.map(entry => <article key={entry.id} className="section-line">
          <h3>Phiên bản {entry.version_no} <Status value={entry.status} /></h3>
          <p className="section-meta">{dateTime(entry.confirmed_at)}</p>
          <ResultValue result={entry} />
        </article>)}
        <Pagination current={historyPage} pageSize={history.data.page_size} total={history.data.total}
          showSizeChanger={false} hideOnSinglePage onChange={setHistoryPage} />
      </>}
    </Modal>}
    {editor && <FormModal title={order ? 'Sửa phiếu chỉ định' : 'Lập phiếu chỉ định'}
      initial={order ? { notes: order.notes, items: order.items.map(item => ({
        service_id: item.service.id, note: item.note, repeat_reason: item.repeat_reason,
      })) }
        : { items: [{}] }} onClose={() => setEditor(null)} onSaved={refresh} reload={refresh} okText="Lưu phiếu nháp"
      submit={values => {
        const items = (values.items ?? []) as { service_id: string; note?: string; repeat_reason?: string }[]
        const body = { notes: values.notes ?? '', items: items.map(item => ({ ...item, repeat_reason: item.repeat_reason || null })) }
        return order
          ? mutate(`/service-orders/${order.id}`, 'PATCH', { ...body, expected_version: order.version })
          : mutate(`/encounters/${encounter.id}/service-orders`, 'POST', body, true)
      }}
      fields={<>
        {services.length === 0 && <CatalogEmpty text="Liên hệ quản trị viên để thêm dịch vụ cận lâm sàng." />}
        <Form.Item name="notes" label="Ghi chú phiếu"><Input.TextArea rows={2} maxLength={1000} /></Form.Item>
        <Form.List name="items">{(fields, { add, remove }) => <>
          {fields.map(field => <div className="editable-row" key={field.key}>
            <Form.Item name={[field.name, 'service_id']} label="Dịch vụ" rules={required}>
              <Select options={services.filter(service => service.active || order?.items.some(item => item.service.id === service.id))
                .map(service => ({ label: service.name, value: service.id }))}
                showSearch optionFilterProp="label" />
            </Form.Item>
            <Form.Item name={[field.name, 'note']} label="Ghi chú của mục"><Input maxLength={1000} /></Form.Item>
            <Form.Item name={[field.name, 'repeat_reason']} label="Lý do chỉ định lặp"><Input maxLength={500} /></Form.Item>
            <Button danger type="text" icon={<Trash2 size={15} />} onClick={() => remove(field.name)}>Bỏ mục</Button>
          </div>)}
          <Button type="dashed" icon={<Plus size={16} />} onClick={() => add()}>Thêm mục</Button>
        </>}</Form.List>
      </>} />}
    {action && <ActionDialog action={action} onClose={closeAction} refresh={refresh} />}
    {print && <PrintDialog title="Phiếu chỉ định cận lâm sàng" onClose={() => setPrint(null)}>
      <VisitPrintHeading encounter={encounter} code={print.code} />
      <Table<ServiceItem> rowKey="id" dataSource={print.items} pagination={false} columns={[
        { title: 'Dịch vụ', render: (_, row) => row.service.name },
        { title: 'Ghi chú', dataIndex: 'note' },
        { title: 'Trạng thái', dataIndex: 'status', render: value => <Status value={value} /> },
      ]} />
    </PrintDialog>}
  </Panel>
}

function PrescriptionsSection({ encounter, catalog, revision, refresh }: {
  encounter: Encounter; catalog?: Catalog; revision: number; refresh: () => void
}) {
  const [page, setPage] = useState(1)
  const resource = useResource<Page<Prescription>>(query(`/encounters/${encounter.id}/prescriptions`, { page, page_size: 20 }), revision)
  const [editor, setEditor] = useState<Prescription | 'new' | null>(null)
  const [print, setPrint] = useState<Prescription | null>(null)
  const { action, setAction, closeAction } = useActions()
  const mutate = useMutation()
  const rows = resource.data?.items ?? []
  const editable = ['IN_EXAM', 'WAITING_CLS', 'CLINICAL_DONE'].includes(encounter.status)
  const prescription = editor && editor !== 'new' ? editor : undefined
  const medications = catalog?.medications ?? []

  const actionNames = {
    confirm: 'Xác nhận đơn', handover: 'Xác nhận bàn giao', amendments: 'Tạo đơn thay thế', cancel: 'Hủy đơn',
  }
  function rxAction(row: Prescription, op: keyof typeof actionNames) {
    setAction({ title: op === 'cancel' && row.status === 'DRAFT' ? 'Bỏ đơn nháp' : actionNames[op],
      path: `/prescriptions/${row.id}/${op}`, version: row.version, idempotent: true,
      description: `Đơn ${row.code}`,
      payload: op === 'confirm' || op === 'amendments' ? { expected_encounter_version: encounter.version } : undefined,
      reason: op === 'cancel' || op === 'amendments', danger: op === 'cancel' })
  }

  function submit(values: Values) {
    const lines = (values.items ?? []).map(({ medication_id, dose, route, frequency, duration_days, quantity, instructions, line_note }: RxLine) =>
      ({ medication_id, dose, route, frequency, duration_days, quantity, instructions, line_note }))
    return prescription
      ? mutate(`/prescriptions/${prescription.id}`, 'PATCH', { items: lines, expected_version: prescription.version })
      : mutate(`/encounters/${encounter.id}/prescriptions`, 'POST', { items: lines }, true)
  }

  const canCreate = ['IN_EXAM', 'WAITING_CLS'].includes(encounter.status) && resource.data
    && !rows.some(row => ['DRAFT', 'CONFIRMED', 'HANDED_OVER'].includes(row.status))
  return <Panel title="Đơn thuốc" extra={canCreate &&
    <Button type="primary" icon={<Plus size={16} />} onClick={() => setEditor('new')}>Lập đơn thuốc</Button>}>
    <ResourceError error={resource.error} retry={resource.reload} />
    {!rows.length && (!resource.loading ? <NoRows text="Chưa có đơn thuốc" /> : <ResourceOrSpin resource={resource} />)}
    {rows.map(row => <article className="section-line" key={row.id}>
      <div className="panel-heading">
        <div><h3><span className="mono">{row.code}</span> · Lần {row.revision_no} <Status value={row.status} /></h3>
          {row.confirmed_at && <p>Xác nhận {dateTime(row.confirmed_at)} {row.handed_over_at && `· Bàn giao ${dateTime(row.handed_over_at)}`}</p>}
          {row.reason && <p>Lý do thay thế · {row.reason}</p>}
          {row.terminal_reason && <p>Lý do kết thúc · {row.terminal_reason}</p>}</div>
        <Button icon={<Printer size={16} />} onClick={() => setPrint(row)}>In đơn</Button>
      </div>
      <RxLines lines={row.items} />
      {(editable || encounter.status === 'COMPLETED') && <div className="action-line">
        {editable && row.status === 'DRAFT' && <>
          <Button onClick={() => setEditor(row)}>Sửa đơn</Button>
          <Button type="primary" onClick={() => rxAction(row, 'confirm')}>{actionNames.confirm}</Button>
          <Button danger onClick={() => rxAction(row, 'cancel')}>Bỏ đơn nháp</Button>
        </>}
        {row.status === 'CONFIRMED' && <Button type="primary" onClick={() => rxAction(row, 'handover')}>{actionNames.handover}</Button>}
        {['CONFIRMED', 'HANDED_OVER'].includes(row.status)
          && !rows.some(draft => draft.replaces_id === row.id && draft.status === 'DRAFT') && <>
          <Button onClick={() => rxAction(row, 'amendments')}>{actionNames.amendments}</Button>
          <Button danger onClick={() => rxAction(row, 'cancel')}>{actionNames.cancel}</Button>
        </>}
      </div>}
    </article>)}
    {resource.data && resource.data.total > 20 && <Space className="action-line">
      <Button disabled={page === 1} onClick={() => setPage(page - 1)}>Trang trước</Button>
      <Button disabled={page * 20 >= resource.data.total} onClick={() => setPage(page + 1)}>Trang sau</Button>
    </Space>}
    {editor && <FormModal title={prescription ? 'Sửa đơn thuốc' : 'Lập đơn thuốc'} initial={prescription
      ? { items: prescription.items } : { items: [{ quantity: 1 }] }}
      onClose={() => setEditor(null)} onSaved={refresh} reload={refresh} submit={submit} okText="Lưu đơn nháp"
      fields={<>
        {medications.length === 0 && <CatalogEmpty text="Liên hệ quản trị viên để thêm danh mục thuốc." />}
        <Form.List name="items">{(fields, { add, remove }) => <>
          {fields.map(field => <div className="editable-row" key={field.key}>
            <Form.Item name={[field.name, 'medication_id']} label="Thuốc" rules={required}>
              <Select options={medications.filter(med => med.active || prescription?.items.some(item => item.medication_id === med.id))
                .map(med => ({ value: med.id, label: `${med.name} · ${med.strength}` }))}
                showSearch optionFilterProp="label" />
            </Form.Item>
            <div className="form-grid">
              {(['dose', 'route', 'frequency'] as const).map((key, index) => <Form.Item key={key}
                name={[field.name, key]} label={['Liều dùng', 'Đường dùng', 'Tần suất'][index]}>
                <Input maxLength={100} />
              </Form.Item>)}
              <Form.Item name={[field.name, 'duration_days']} label="Số ngày dùng">
                <InputNumber min={1} max={365} precision={0} className="full-width" />
              </Form.Item>
              <Form.Item name={[field.name, 'quantity']} label="Số lượng" rules={required}>
                <InputNumber min={1} max={100_000} precision={0} className="full-width" />
              </Form.Item>
              <Form.Item name={[field.name, 'instructions']} label="Hướng dẫn"><Input maxLength={500} /></Form.Item>
              <Form.Item name={[field.name, 'line_note']} label="Ghi chú nếu kê lặp"><Input maxLength={500} /></Form.Item>
            </div>
            <Button danger type="text" icon={<Trash2 size={15} />} onClick={() => remove(field.name)}>Bỏ dòng</Button>
          </div>)}
          <Button type="dashed" disabled={fields.length >= 50} icon={<Plus size={16} />} onClick={() => add({ quantity: 1 })}>Thêm dòng thuốc</Button>
        </>}</Form.List>
      </>} />}
    {action && <ActionDialog action={action} onClose={closeAction} refresh={refresh} />}
    {print && <DocumentPreview kind="prescriptions" id={print.id} onClose={() => setPrint(null)} />}
  </Panel>
}

function RxLines({ lines }: { lines: RxLine[] }) {
  return <Table<RxLine> rowKey={row => row.id ?? row.medication_id} dataSource={lines} pagination={false}
    scroll={{ x: 570 }} columns={[
      { title: 'Thuốc', render: (_, row) => <RowPair primary={row.medication_name ?? row.medication_id} secondary={[row.strength, row.form].filter(Boolean).join(' · ')} /> },
      { title: 'Liều / Đường dùng', render: (_, row) => <RowPair primary={row.dose} secondary={row.route} /> },
      { title: 'Cách dùng', render: (_, row) => <RowPair primary={[row.frequency, row.duration].filter(Boolean).join(' · ')} secondary={[row.instructions, row.line_note].filter(Boolean).join(' · ')} /> },
      { title: 'Số lượng', render: (_, row) => [row.quantity, row.dispensing_unit].filter(Boolean).join(' '), width: 100 },
    ]} />
}

export function VisitPrintHeading({ encounter, code }: { encounter: Encounter; code: string }) {
  return <dl className="definition-grid section-line">
    <div><dt>Mã chứng từ</dt><dd className="mono">{code}</dd></div>
    <div><dt>Bệnh nhân</dt><dd>{encounter.patient.full_name}</dd></div>
    <div><dt>Mã lượt khám</dt><dd className="mono">{encounter.code}</dd></div>
  </dl>
}
