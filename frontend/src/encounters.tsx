import { Button, Form, Input, Select, Space, Spin, Switch, Table } from 'antd'
import { ArrowLeft, ArrowRight, CalendarCheck, ClipboardList, Clock3, Plus, Search, Stethoscope, UserRound, Wallet } from 'lucide-react'
import { useEffect, useState } from 'react'
import { query, useMutation, useResource } from './api'
import { CatalogEmpty, dateOnly, dateTime, encounterStatuses, FormModal, genders, Identity, localDate,
  Metric, nameOf, NoRows, Panel, ReasonField, RefreshButton, ResourceError, RowPair, Status,
  statusLabels, timeOnly, Title } from './shared'
import type { Values } from './shared'
import type { AuditEntry, Catalog, Encounter, EncounterPage, HistoryEvent, Page, Patient, PatientAudit } from './types'

const required = [{ required: true, message: 'Điền thông tin này.' }]
const reasonRules = [{ required: true, whitespace: true, message: 'Nhập lý do đến khám.' }, { min: 2, message: 'Nhập ít nhất 2 ký tự.' }]

type Mode = 'reception' | 'doctor' | 'billing' | 'handoffs'

const headings: Record<Mode, { title: string; description: string; icon: typeof ClipboardList }> = {
  reception: { title: 'Tiếp nhận ngoại trú', description: 'Tạo lượt khám, phân phòng và theo dõi hàng chờ.', icon: ClipboardList },
  doctor: { title: 'Danh sách khám bệnh', description: 'Xử lý các lượt khám được phân công.', icon: Stethoscope },
  billing: { title: 'Thu phí ngoại trú', description: 'Tra cứu khoản phí, ghi nhận thanh toán và đối chiếu chứng từ.', icon: Wallet },
  handoffs: { title: 'Bàn giao lượt khám', description: 'Chuyển lượt đang xử lý sang bác sĩ khác trong cùng phòng.', icon: UserRound },
}

export function HandoffWorkspace({ id, catalog }: { id: string; catalog?: Catalog }) {
  const resource = useResource<Encounter>(`/encounters/${id}`)
  const [revision, setRevision] = useState(0)
  const audits = useResource<Page<AuditEntry>>(query('/audit-logs', { encounter_id: id, target_type: 'encounter' }), revision)
  const [editing, setEditing] = useState(false)
  const mutate = useMutation()
  const encounter = resource.data
  if (!encounter) return <ResourceOrSpin resource={resource} />
  const doctors = (catalog?.doctors ?? []).filter(doctor => doctor.id !== encounter.doctor.id
    && doctor.department_id === encounter.room.department_id && doctor.room_ids.includes(encounter.room.id))
  return <>
    <Identity encounter={encounter} back="#/handoffs" />
    <ResourceError error={resource.error} retry={resource.reload} />
    <Panel title="Bác sĩ phụ trách" extra={<RefreshButton onClick={resource.reload} loading={resource.loading} />}>
      <p>{encounter.doctor.display_name} · {encounter.room.name}</p>
      {encounter.doctor.available === false && <p>Tài khoản bác sĩ hiện không thể xử lý lượt khám này.</p>}
      {!['COMPLETED', 'CANCELLED'].includes(encounter.status) && <Button type="primary" onClick={() => setEditing(true)}>Bàn giao lượt</Button>}
    </Panel>
    <Panel title="Lịch sử bàn giao">
      <ResourceError error={audits.error} retry={audits.reload} />
      <Table<AuditEntry> rowKey="id" loading={audits.loading} dataSource={audits.data?.items.filter(row => row.action === 'HAND_OFF_DOCTOR') ?? []}
        pagination={false} columns={[
          { title: 'Thời điểm', dataIndex: 'created_at', render: dateTime },
          { title: 'Người thực hiện', render: (_, row) => nameOf(row.actor) },
          { title: 'Lý do bàn giao', dataIndex: 'reason' },
        ]} />
    </Panel>
    {editing && <FormModal title="Bàn giao cho bác sĩ khác" onClose={() => setEditing(false)}
      onSaved={() => { resource.reload(); setRevision(value => value + 1) }} reload={resource.reload}
      submit={values => mutate(`/encounters/${id}/reassign-doctor`, 'POST', { ...values, expected_version: encounter.version }, true)}
      fields={<>
        <Form.Item label="Bác sĩ nhận bàn giao" name="doctor_id" rules={required}>
          <Select options={doctors.map(doctor => ({ value: doctor.id, label: doctor.display_name }))} />
        </Form.Item>
        <ReasonField label="Lý do bàn giao" />
      </>} />}
  </>
}

export function EncounterList({ mode, catalog }: { mode: Mode; catalog?: Catalog }) {
  const [page, setPage] = useState(1)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState<string>()
  const [day, setDay] = useState(localDate())
  const [roomId, setRoomId] = useState<string>()
  const [doctorId, setDoctorId] = useState<string>()
  const [overdue, setOverdue] = useState(true)
  const [creating, setCreating] = useState(false)
  const showOverdue = day === localDate()
  const resource = useResource<EncounterPage>(query('/encounters', {
    q, status, on_date: day, page, page_size: 16, room_id: roomId, doctor_id: doctorId,
    include_overdue: showOverdue ? String(overdue) : undefined,
    sort: mode === 'doctor' ? 'queue' : undefined,
  }))
  const { reload } = resource
  useEffect(() => {
    if (mode === 'billing') return
    const refreshVisibleQueue = () => { if (!document.hidden && navigator.onLine) reload() }
    const refresh = window.setInterval(refreshVisibleQueue, 4000)
    window.addEventListener('online', refreshVisibleQueue)
    document.addEventListener('visibilitychange', refreshVisibleQueue)
    return () => {
      window.clearInterval(refresh)
      window.removeEventListener('online', refreshVisibleQueue)
      document.removeEventListener('visibilitychange', refreshVisibleQueue)
    }
  }, [mode, reload])
  const { title, description } = headings[mode]
  const totalFor = (keys: string[]) => resource.data && resource.data.counts
    ? keys.reduce((sum, key) => sum + Number(resource.data!.counts?.[key] ?? 0), 0) : '—'

  return <>
    <Title title={title} description={description} actions={mode === 'reception' &&
      <Button type="primary" icon={<Plus size={17} />} onClick={() => setCreating(true)}>Tạo lượt khám</Button>} />
    <div className="metric-grid">
      <Metric label="Đã tiếp nhận" tone="teal" icon={<ClipboardList size={20} />} value={totalFor(['RECEIVED'])} />
      <Metric label="Chờ khám" tone="amber" icon={<Clock3 size={20} />} value={totalFor(['WAITING'])} />
      <Metric label="Đang khám / CLS" tone="blue" icon={<Stethoscope size={20} />} value={totalFor(['IN_EXAM', 'WAITING_CLS'])} />
      <Metric label="Hoàn tất" tone="green" icon={<CalendarCheck size={20} />} value={totalFor(['COMPLETED'])} />
    </div>
    <Panel title="Lượt khám" extra={<RefreshButton loading={resource.loading} onClick={resource.reload} />}>
      <div className="filters">
        <Input.Search className="search" aria-label="Tìm lượt khám" placeholder="Tên bệnh nhân, mã lượt hoặc mã hồ sơ"
          allowClear onSearch={value => { setQ(value.trim()); setPage(1) }} enterButton={<Search size={16} />} />
        <Select aria-label="Trạng thái lượt khám" placeholder="Tất cả trạng thái" allowClear value={status}
          onChange={value => { setStatus(value); setPage(1) }}
          options={encounterStatuses.map(value => ({ value, label: statusLabels[value] }))} />
        <Input type="date" aria-label="Ngày tiếp nhận" value={day} onChange={event => { setDay(event.target.value); setPage(1) }} />
        {catalog && catalog.rooms.length > 0 && <Select aria-label="Phòng khám" value={roomId} allowClear placeholder="Tất cả phòng"
          onChange={value => { setRoomId(value); setPage(1) }} options={catalog.rooms.map(row => ({ value: row.id, label: row.name }))} />}
        {mode !== 'doctor' && catalog && catalog.doctors.length > 0 && <Select aria-label="Bác sĩ phụ trách" value={doctorId} allowClear
          placeholder="Tất cả bác sĩ" onChange={value => { setDoctorId(value); setPage(1) }}
          options={catalog.doctors.map(row => ({ value: row.id, label: row.display_name }))} />}
        {showOverdue && <Space><Switch aria-label="Hiện lượt tồn" checked={overdue}
          onChange={value => { setOverdue(value); setPage(1) }} /><span>Còn tồn từ ngày trước</span></Space>}
        {day && <Button type="text" size="small" onClick={() => { setDay(''); setPage(1) }}>Mọi ngày</Button>}
      </div>
      <ResourceError error={resource.error} retry={resource.reload} />
      <EncounterTable rows={resource.data?.items ?? []} mode={mode} loading={resource.loading}
        pagination={{ current: page, pageSize: 16, total: resource.data?.total ?? 0, onChange: setPage }} />
    </Panel>
    {creating && <EncounterEditor catalog={catalog} onClose={() => setCreating(false)} onSaved={resource.reload} />}
  </>
}

export function EncounterTable({ rows, mode, loading, pagination }: {
  rows: Encounter[]; mode: Mode; loading?: boolean
  pagination?: { current: number; pageSize: number; total: number; onChange: (page: number) => void }
}) {
  return <Table<Encounter> rowKey="id" dataSource={rows} loading={loading} scroll={{ x: 810 }}
    pagination={pagination ? { ...pagination, showSizeChanger: false } : false}
    locale={{ emptyText: <NoRows text="Chưa có lượt khám phù hợp" /> }}
    columns={[
      { title: 'STT', width: 62, dataIndex: 'queue_no', render: value => <span className="queue-number">{String(value).padStart(2, '0')}</span> },
      { title: 'Bệnh nhân', width: 180, render: (_, row) => <RowPair primary={row.patient.full_name} secondary={row.patient.code} /> },
      { title: 'Mã lượt / Tiếp nhận', width: 166, render: (_, row) => <RowPair primary={<span className="mono">{row.code}</span>}
        secondary={`${timeOnly(row.checked_in_at)} · ${dateOnly(row.queue_date)}${
          row.queue_date < localDate() && !['COMPLETED', 'CANCELLED'].includes(row.status) ? ' · Còn tồn' : ''}`} /> },
      { title: 'Phòng / Bác sĩ', render: (_, row) => <RowPair primary={row.room.name} secondary={row.doctor.display_name} /> },
      { title: 'Chuyên môn', width: 153, dataIndex: 'status', render: value => <Status value={value} /> },
      ...(mode !== 'reception' ? [{ title: 'Tài chính', width: 133, render: (_: unknown, row: Encounter) =>
        row.financial ? <Status value={row.financial.status} /> : '—' }] : []),
      { title: '', width: 67, render: (_, row) => <a className="table-link" href={`#/${mode}/${row.id}`}
        aria-label={`Mở lượt ${row.code}`}>Mở <ArrowRight size={14} /></a> },
    ]} />
}

function EncounterEditor({ catalog, patient, existing, onClose, onSaved }: {
  catalog?: Catalog; patient?: Patient; existing?: Encounter; onClose: () => void; onSaved: () => void
}) {
  const [q, setQ] = useState('')
  const patients = useResource<Page<Patient>>(patient || existing ? null : query('/patients', { q, page_size: 50 }))
  const mutate = useMutation()
  const rooms = (catalog?.rooms ?? []).filter(room => room.active || room.id === existing?.room.id)
  const doctors = catalog?.doctors ?? []
  const recovery = Boolean(existing && !['RECEIVED', 'WAITING'].includes(existing.status))
  const noDirectory = rooms.length === 0 || doctors.length === 0
  return <FormModal title={existing ? 'Đổi phòng hoặc bác sĩ' : 'Tạo lượt khám'}
    initial={existing ? { room_id: existing.room.id, doctor_id: recovery ? undefined : existing.doctor.id, visit_reason: existing.reason }
      : patient ? { patient_id: patient.id } : {}}
    onClose={onClose} onSaved={onSaved} reload={onSaved}
    okText={existing ? 'Lưu phân công' : 'Tạo lượt khám'}
    success={existing ? 'Đã cập nhật phân công.' : 'Đã tiếp nhận lượt khám.'}
    submit={async values => {
      if (existing && recovery) return mutate(`/encounters/${existing.id}/reassign`, 'POST', {
        room_id: existing.room.id, doctor_id: values.doctor_id, reason: values.reason, expected_version: existing.version,
      }, true)
      if (existing) return mutate(`/encounters/${existing.id}`, 'PATCH', {
        room_id: values.room_id, doctor_id: values.doctor_id, reason: values.visit_reason,
        change_reason: values.reason, expected_version: existing.version,
      })
      const created = await mutate<Encounter>('/encounters', 'POST', {
        patient_id: values.patient_id ?? patient?.id, room_id: values.room_id, doctor_id: values.doctor_id, reason: values.reason,
      }, true)
      if (created?.id) window.location.hash = `/reception/${created.id}`
      return created
    }}
    fields={form => <>
      {noDirectory && <CatalogEmpty text="Cần có phòng khám và bác sĩ đang hoạt động. Liên hệ quản trị viên để thiết lập." />}
      {patient && <p className="form-alert"><strong>{patient.full_name}</strong> · <span className="mono">{patient.code}</span></p>}
      {!existing && !patient && <Form.Item label="Bệnh nhân" name="patient_id" rules={required}
        extra={<a href="#/patients" onClick={onClose}>Mở danh sách bệnh nhân để tạo hồ sơ mới</a>}>
        <Select showSearch filterOption={false} loading={patients.loading} onSearch={setQ}
          placeholder="Tìm tên, số điện thoại hoặc mã bệnh nhân"
          options={patients.data?.items.filter(row => row.active !== false)
            .map(row => ({ value: row.id, label: `${row.full_name} · ${row.code}` })) ?? []} />
      </Form.Item>}
      <div className="form-grid">
        <Form.Item label="Phòng khám" name="room_id" rules={required}>
          <Select disabled={recovery} showSearch optionFilterProp="label" onChange={() => form.setFieldValue('doctor_id', undefined)}
            options={rooms.map(room => ({ value: room.id, label: room.name }))} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(before, after) => before.room_id !== after.room_id}>{() => {
          const room = rooms.find(entry => entry.id === form.getFieldValue('room_id'))
          return <Form.Item label="Bác sĩ" name="doctor_id" rules={required}>
            <Select showSearch optionFilterProp="label" options={doctors.filter(doctor => room && doctor.department_id === room.department_id && doctor.room_ids.includes(room.id))
              .map(doctor => ({ value: doctor.id, label: doctor.display_name }))}
            notFoundContent="Chưa có bác sĩ được phân công tại phòng" />
          </Form.Item>
        }}</Form.Item>
      </div>
      <Form.Item label="Lý do đến khám" name={existing ? 'visit_reason' : 'reason'} rules={reasonRules}>
        <Input.TextArea disabled={recovery} rows={3} maxLength={500} />
      </Form.Item>
      {existing && <ReasonField label="Lý do điều chỉnh" />}
    </>} />
}

function PatientEditor({ patient, onClose, onSaved }: { patient?: Patient; onClose: () => void; onSaved: () => void }) {
  const mutate = useMutation()
  return <FormModal title={patient ? 'Cập nhật hồ sơ bệnh nhân' : 'Thêm bệnh nhân'}
    initial={patient ? { ...patient } : { gender: 'UNKNOWN', active: true }} onClose={onClose} onSaved={onSaved} reload={onSaved}
    submit={async values => {
      const input = {
        full_name: values.full_name, dob: values.dob, gender: values.gender, phone: values.phone || null,
        address: values.address || null, external_id: values.external_id || null,
        contact_name: values.contact_name || null, contact_phone: values.contact_phone || null,
        contact_relationship: values.contact_relationship || null, duplicate_override_reason: values.duplicate_override_reason || null,
      }
      if (patient) return mutate(`/patients/${patient.id}`, 'PATCH', { ...input, expected_version: patient.version,
        reason: values.reason || null, active: values.active ?? true })
      const created = await mutate<Patient>('/patients', 'POST', input, true)
      if (created?.id) window.location.hash = `/patients/${created.id}`
      return created
    }}
    fields={<>
      <div className="form-grid">
        <Form.Item className="span-all" name="full_name" label="Họ tên" rules={required}><Input maxLength={120} /></Form.Item>
        <Form.Item name="dob" label="Ngày sinh" rules={required}><Input type="date" max={localDate()} /></Form.Item>
        <Form.Item name="gender" label="Giới tính" rules={required}><Select options={genders} /></Form.Item>
        <Form.Item name="phone" label="Số điện thoại"><Input type="tel" maxLength={28} /></Form.Item>
        <Form.Item name="external_id" label="Mã định danh"><Input maxLength={48} /></Form.Item>
        <Form.Item className="span-all" name="address" label="Địa chỉ"><Input maxLength={240} /></Form.Item>
        <Form.Item name="contact_name" label="Tên người liên hệ"><Input maxLength={120} /></Form.Item>
        <Form.Item name="contact_phone" label="Điện thoại liên hệ"><Input type="tel" maxLength={28} /></Form.Item>
        <Form.Item name="contact_relationship" label="Quan hệ với bệnh nhân"><Input maxLength={40} /></Form.Item>
      </div>
      <Form.Item name="duplicate_override_reason" label="Lý do tiếp tục khi nghi trùng"
        extra="Điền sau khi đối chiếu cảnh báo và xác định là hai người khác nhau.">
        <Input.TextArea rows={2} maxLength={500} />
      </Form.Item>
      {patient && <>
        <Form.Item name="active" label="Hồ sơ hoạt động" valuePropName="checked"><Switch /></Form.Item>
        <Form.Item name="reason" label="Lý do cập nhật" extra="Bắt buộc khi đổi họ tên, ngày sinh, giới tính hoặc mã định danh.">
          <Input.TextArea rows={2} maxLength={500} />
        </Form.Item>
      </>}
    </>} />
}

export function PatientWorkspace({ id, catalog }: { id?: string; catalog?: Catalog }) {
  return id ? <PatientDetail id={id} catalog={catalog} /> : <PatientList />
}

function PatientList() {
  const [q, setQ] = useState('')
  const [dob, setDob] = useState('')
  const [page, setPage] = useState(1)
  const [create, setCreate] = useState(false)
  const list = useResource<Page<Patient>>(query('/patients', { q, dob, page, page_size: 18 }))
  return <>
    <Title title="Hồ sơ bệnh nhân" description="Tra cứu mã hồ sơ, thông tin hành chính và lịch sử tiếp nhận."
      actions={<Button type="primary" icon={<Plus size={17} />} onClick={() => setCreate(true)}>Thêm bệnh nhân</Button>} />
    <Panel title="Danh sách bệnh nhân" extra={<RefreshButton onClick={list.reload} loading={list.loading} />}>
      <div className="filters">
        <Input.Search className="search" aria-label="Tìm bệnh nhân" placeholder="Tên, mã hồ sơ hoặc số điện thoại"
          allowClear onSearch={value => { setQ(value.trim()); setPage(1) }} enterButton={<Search size={16} />} />
        <Input type="date" aria-label="Lọc ngày sinh" value={dob} max={localDate()}
          onChange={event => { setDob(event.target.value); setPage(1) }} />
      </div>
      <ResourceError error={list.error} retry={list.reload} />
      <Table<Patient> rowKey="id" dataSource={list.data?.items ?? []} loading={list.loading} scroll={{ x: 670 }}
        pagination={{ current: page, pageSize: 18, total: list.data?.total ?? 0, showSizeChanger: false, onChange: setPage }}
        locale={{ emptyText: <NoRows text={q ? 'Không tìm thấy bệnh nhân' : 'Chưa có hồ sơ bệnh nhân'} /> }}
        columns={[
          { title: 'Bệnh nhân', render: (_, row) => <RowPair primary={row.full_name} secondary={row.code} /> },
          { title: 'Ngày sinh', dataIndex: 'dob', render: dateOnly },
          { title: 'Giới tính', dataIndex: 'gender', render: value => genders.find(gender => gender.value === value)?.label ?? '—' },
          { title: 'Số điện thoại', dataIndex: 'phone', render: value => value || '—' },
          { title: 'Trạng thái', dataIndex: 'active', render: value => <Status value={value ? 'ACTIVE' : 'CANCELLED'}
            label={value ? 'Đang sử dụng' : 'Ngừng sử dụng'} /> },
          { title: '', render: (_, patient) => <a className="table-link" href={`#/patients/${patient.id}`}>Mở <ArrowRight size={14} /></a> },
        ]} />
    </Panel>
    {create && <PatientEditor onClose={() => setCreate(false)} onSaved={list.reload} />}
  </>
}

function PatientDetail({ id, catalog }: { id: string; catalog?: Catalog }) {
  const [edit, setEdit] = useState(false)
  const [create, setCreate] = useState(false)
  const [page, setPage] = useState(1)
  const [historyPage, setHistoryPage] = useState(1)
  const profile = useResource<Patient>(`/patients/${id}`)
  const visits = useResource<Page<Encounter>>(query(`/patients/${id}/encounters`, { page, page_size: 12 }))
  const changes = useResource<Page<PatientAudit>>(query(`/patients/${id}/history`, { page: historyPage, page_size: 10 }))
  const patient = profile.data
  if (!patient) return <ResourceOrSpin resource={profile} />
  return <>
    <a className="back-link" href="#/patients"><ArrowLeft size={16} /> Về danh sách bệnh nhân</a>
    <Title title={patient.full_name} description={<span className="mono">{patient.code}</span>}
      actions={<Space wrap>
        <Button onClick={() => setEdit(true)}>Sửa hồ sơ</Button>
        <Button type="primary" icon={<Plus size={17} />} disabled={patient.active === false} onClick={() => setCreate(true)}>Tạo lượt khám</Button>
      </Space>} />
    <Panel title="Thông tin hành chính">
      <ResourceError error={profile.error} retry={profile.reload} />
      <dl className="definition-grid">
        <div><dt>Ngày sinh</dt><dd>{dateOnly(patient.dob)}</dd></div>
        <div><dt>Giới tính</dt><dd>{genders.find(item => item.value === patient.gender)?.label ?? '—'}</dd></div>
        <div><dt>Số điện thoại</dt><dd>{patient.phone ?? '—'}</dd></div>
        <div><dt>Mã định danh</dt><dd>{patient.external_id ?? '—'}</dd></div>
        <div><dt>Địa chỉ</dt><dd>{patient.address ?? '—'}</dd></div>
        <div><dt>Người liên hệ</dt><dd>{patient.contact_name ?? '—'} {patient.contact_relationship && `· ${patient.contact_relationship}`}</dd></div>
        <div><dt>Điện thoại liên hệ</dt><dd>{patient.contact_phone ?? '—'}</dd></div>
        <div><dt>Trạng thái</dt><dd>{patient.active === false ? 'Ngừng sử dụng' : 'Đang sử dụng'}</dd></div>
      </dl>
    </Panel>
    <Panel title="Lịch sử tiếp nhận">
      <ResourceError error={visits.error} retry={visits.reload} />
      <EncounterTable mode="reception" rows={visits.data?.items ?? []} loading={visits.loading}
        pagination={{ current: page, pageSize: 12, total: visits.data?.total ?? 0, onChange: setPage }} />
    </Panel>
    <Panel title="Lịch sử hồ sơ hành chính">
      <ResourceError error={changes.error} retry={changes.reload} />
      <Table<PatientAudit> rowKey="id" dataSource={changes.data?.items ?? []} loading={changes.loading} scroll={{ x: 700 }}
        pagination={{ current: historyPage, pageSize: 10, total: changes.data?.total ?? 0, onChange: setHistoryPage }} columns={[
          { title: 'Thời điểm', dataIndex: 'created_at', render: dateTime },
          { title: 'Người thực hiện', dataIndex: 'actor' },
          { title: 'Thay đổi', render: (_, row) => <PatientChanges row={row} /> },
          { title: 'Lý do', dataIndex: 'reason', render: value => value || '—' },
        ]} />
    </Panel>
    {edit && <PatientEditor patient={patient} onClose={() => setEdit(false)} onSaved={() => { profile.reload(); changes.reload() }} />}
    {create && <EncounterEditor patient={patient} catalog={catalog} onClose={() => setCreate(false)} onSaved={visits.reload} />}
  </>
}

function PatientChanges({ row }: { row: PatientAudit }) {
  const labels: Record<string, string> = {
    full_name: 'Họ tên', dob: 'Ngày sinh', gender: 'Giới tính', external_id: 'Mã định danh', phone: 'Điện thoại',
    address: 'Địa chỉ', contact_name: 'Người liên hệ', contact_phone: 'Điện thoại liên hệ',
    contact_relationship: 'Quan hệ', active: 'Hoạt động',
  }
  if (row.action === 'CREATE_PATIENT') return 'Tạo hồ sơ'
  const fields = Object.keys(row.before ?? {}).filter(field => field in labels)
  return fields.length ? <ul>{fields.map(field => <li key={field}>
    {labels[field]} · {String(row.before?.[field] ?? '—')} → {String(row.after?.[field] ?? '—')}
  </li>)}</ul> : 'Cập nhật hồ sơ'
}

export function ResourceOrSpin({ resource }: { resource: { loading: boolean; error: unknown; reload: () => void } }) {
  if (resource.error) return <ResourceError error={resource.error} retry={resource.reload} />
  return resource.loading ? <div className="full-width inline-empty"><Spin description="Đang tải…" /></div> : null
}

export function EncounterHistory({ id, revision }: { id: string; revision?: number }) {
  const [page, setPage] = useState(1)
  const resource = useResource<Page<HistoryEvent>>(query(`/encounters/${id}/timeline`, { page, page_size: 10 }), revision)
  return <Panel title="Lịch sử trạng thái">
    <ResourceError error={resource.error} retry={resource.reload} />
    <Table<HistoryEvent> rowKey="id" loading={resource.loading} dataSource={resource.data?.items ?? []} scroll={{ x: 620 }}
      pagination={{ current: page, total: resource.data?.total ?? 0, onChange: setPage,
        pageSize: 10, showSizeChanger: false, hideOnSinglePage: true }}
      locale={{ emptyText: <NoRows text="Chưa có chuyển trạng thái" /> }}
      columns={[
        { title: 'Thời điểm', dataIndex: 'created_at', render: dateTime },
        { title: 'Trạng thái trước', dataIndex: 'from_status', render: value => value ? <Status value={value} /> : '—' },
        { title: 'Trạng thái sau', dataIndex: 'to_status', render: value => <Status value={value} /> },
        { title: 'Thực hiện', render: (_, row) => row.actor_type === 'SYSTEM'
          ? <RowPair primary="Hệ thống" secondary={`Kích hoạt bởi ${nameOf(row.actor)}`} /> : row.actor_name ?? nameOf(row.actor) },
        { title: 'Lý do', dataIndex: 'reason', render: value => value || '—' },
      ]} />
  </Panel>
}

export function ReceptionWorkspace({ id, catalog }: { id: string; catalog?: Catalog }) {
  const resource = useResource<Encounter>(`/encounters/${id}`)
  const [action, setAction] = useState<'queue' | 'cancel' | 'reassign' | null>(null)
  const mutate = useMutation()
  const encounter = resource.data
  if (!encounter) return <ResourceOrSpin resource={resource} />
  const editable = ['RECEIVED', 'WAITING'].includes(encounter.status)
  const recovery = encounter.doctor.available === false && ['IN_EXAM', 'WAITING_CLS', 'CLINICAL_DONE'].includes(encounter.status)
  return <>
    <Identity encounter={encounter} back="#/reception" />
    <ResourceError error={resource.error} retry={resource.reload} />
    <Panel title="Thông tin tiếp nhận" extra={<RefreshButton loading={resource.loading} onClick={resource.reload} />}>
      <dl className="definition-grid">
        <div><dt>Thời điểm tiếp nhận</dt><dd>{dateTime(encounter.checked_in_at)}</dd></div>
        <div><dt>Phòng khám</dt><dd>{encounter.room.name}</dd></div>
        <div><dt>Bác sĩ</dt><dd>{encounter.doctor.display_name}</dd></div>
        <div className="span-all"><dt>Lý do đến khám</dt><dd className="saved-text">{encounter.reason ?? '—'}</dd></div>
      </dl>
      <div className="action-line">
        {encounter.status === 'RECEIVED' && <Button type="primary" icon={<ClipboardList size={17} />} onClick={() => setAction('queue')}>
          Chuyển vào hàng chờ</Button>}
        {editable && <><Button onClick={() => setAction('reassign')}>Điều chỉnh phân công</Button>
          <Button danger onClick={() => setAction('cancel')}>Hủy lượt khám</Button></>}
        {recovery && <Button onClick={() => setAction('reassign')}>Phân công bác sĩ thay thế</Button>}
        <Button type="link" href={`#/patients/${encounter.patient.id}`} icon={<UserRound size={16} />}>Hồ sơ bệnh nhân</Button>
      </div>
    </Panel>
    <EncounterHistory id={id} revision={encounter.version} />
    {action === 'reassign' && <EncounterEditor existing={encounter} catalog={catalog}
      onClose={() => setAction(null)} onSaved={resource.reload} />}
    {action && action !== 'reassign' && <FormModal
      title={action === 'queue' ? 'Chuyển vào hàng chờ' : 'Hủy lượt khám'} danger={action === 'cancel'}
      okText={action === 'queue' ? 'Chuyển hàng chờ' : 'Xác nhận hủy'}
      onClose={() => setAction(null)} onSaved={resource.reload} reload={resource.reload}
      fields={action === 'cancel' ? <ReasonField /> : <p>Lượt <strong>{encounter.code}</strong> sẽ vào danh sách của bác sĩ {encounter.doctor.display_name}.</p>}
      submit={values => mutate(`/encounters/${id}/${action}`, 'POST', { ...values, expected_version: encounter.version }, true)} />}
  </>
}
