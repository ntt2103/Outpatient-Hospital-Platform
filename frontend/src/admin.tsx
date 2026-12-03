import { Alert, Button, Form, Input, InputNumber, Modal, Select, Space, Switch, Table, Tabs, Tag } from 'antd'
import { Boxes, Building2, FlaskConical, Pencil, Pill, Plus, ShieldCheck } from 'lucide-react'
import { useState } from 'react'
import { query, useMutation, useResource } from './api'
import { CatalogEmpty, dateTime, FormModal, Metric, money, nameOf, NoRows, Panel, ReasonField, RefreshButton,
  ResourceError, roleLabels, RowPair, Status, Title } from './shared'
import type { Values } from './shared'
import type { AuditEntry, Catalog, Entity, Medication, Page, RoleCode, Room, Service, StaffAccount } from './types'

type CatalogKind = 'departments' | 'rooms' | 'services' | 'medications'
type DirectoryEntry = Entity | Room | Service | Medication

const catalogNames: Record<CatalogKind, { singular: string; plural: string }> = {
  departments: { singular: 'khoa / bộ phận', plural: 'Khoa / bộ phận' },
  rooms: { singular: 'phòng khám', plural: 'Phòng khám' },
  services: { singular: 'dịch vụ CLS', plural: 'Dịch vụ CLS' },
  medications: { singular: 'thuốc', plural: 'Thuốc' },
}

const kinds = Object.keys(catalogNames) as CatalogKind[]
const serviceKinds = [{ label: 'Xét nghiệm', value: 'LAB' }, { label: 'Chẩn đoán hình ảnh', value: 'IMAGING' },
  { label: 'Khác', value: 'OTHER' }]
const resultKinds = [{ label: 'Văn bản, số hoặc tệp', value: 'ANY' }, { label: 'Văn bản', value: 'TEXT' },
  { label: 'Giá trị số', value: 'NUMERIC' }, { label: 'Tệp kết quả', value: 'FILE' }]
const required = [{ required: true, message: 'Điền thông tin này.' }]
const withActive = (active: boolean) => <Status value={active ? 'ACTIVE' : 'CANCELLED'}
  label={active ? 'Đang sử dụng' : 'Ngừng sử dụng'} />

export function CatalogWorkspace({ resource, manageRooms = false }: {
  resource: ReturnType<typeof useResource<Catalog>>; manageRooms?: boolean
}) {
  const { data, error, reload, loading } = resource
  const [kind, setKind] = useState<CatalogKind>('departments')
  const [editor, setEditor] = useState<DirectoryEntry | 'new' | null>(null)
  const [assignedDoctor, setAssignedDoctor] = useState<Catalog['doctors'][number]>()
  const [doctorQuery, setDoctorQuery] = useState('')
  const mutate = useMutation()
  const items = data?.[kind] ?? []
  const needsDepartment = kind === 'rooms' || kind === 'services'
  const named = catalogNames[kind]
  const activeDepartments = (data?.departments ?? []).filter(item => item.active)
  const existing = editor && editor !== 'new' ? editor : undefined
  const departmentOptions = (data?.departments ?? []).filter(department =>
    department.active || (existing && 'department_id' in existing && existing.department_id === department.id))
    .map(department => ({ label: department.name, value: department.id }))

  const summary = [
    { key: 'departments', icon: <Building2 size={20} />, label: 'Khoa / bộ phận', tone: 'teal' },
    { key: 'rooms', icon: <Boxes size={20} />, label: 'Phòng khám', tone: 'blue' },
    { key: 'services', icon: <FlaskConical size={20} />, label: 'Dịch vụ CLS', tone: 'purple' },
    { key: 'medications', icon: <Pill size={20} />, label: 'Thuốc', tone: 'amber' },
  ] as const

  return <>
    <Title title="Danh mục phòng khám" description="Cấu hình khoa, phòng khám, dịch vụ cận lâm sàng và thuốc."
      actions={<RefreshButton onClick={reload} loading={loading} />} />
    <ResourceError error={error} retry={reload} />
    <div className="metric-grid">{summary.map(item => <Metric key={item.key} label={item.label} icon={item.icon}
      tone={item.tone} value={data?.[item.key].filter(row => row.active).length ?? '—'} hint="Đang sử dụng" />)}</div>
    <Panel title="Danh mục nghiệp vụ" extra={<Button icon={<Plus size={17} />} type="primary"
      disabled={needsDepartment && activeDepartments.length === 0}
      onClick={() => setEditor('new')}>Thêm {named.singular}</Button>}>
      <Tabs activeKey={kind} onChange={key => setKind(key as CatalogKind)}
        items={kinds.map(key => ({ key, label: catalogNames[key].plural }))} />
      {data && data.departments.length === 0 && <CatalogEmpty
        text="Thêm khoa hoặc bộ phận trước khi tạo phòng khám, dịch vụ hoặc tài khoản chuyên môn." />}
      <Table<DirectoryEntry> rowKey="id" dataSource={items} loading={loading}
        pagination={{ showSizeChanger: false, pageSize: 12, hideOnSinglePage: true }} scroll={{ x: 540 }}
        locale={{ emptyText: <NoRows text={`Chưa có ${named.singular}`} /> }}
        columns={[
          { title: 'Mã danh mục', dataIndex: 'code', width: 145, render: value => <span className="mono">{value}</span> },
          { title: 'Tên', dataIndex: 'name', render: (value, row) => <RowPair primary={value} secondary={
            'department_id' in row ? data?.departments.find(department => department.id === row.department_id)?.name
              : 'strength' in row ? [row.strength, row.form].filter(Boolean).join(' · ') : undefined
          } /> },
          ...(needsDepartment ? [{
            title: 'Đơn giá', key: 'price', width: 145, render: (_: unknown, row: DirectoryEntry) =>
              money('consultation_price' in row ? row.consultation_price : 'current_price' in row ? row.current_price : 0),
          }] : []),
          { title: 'Trạng thái', dataIndex: 'active', width: 141, render: withActive },
          { title: 'Thao tác', key: 'action', width: 105,
            render: (_, row) => <Button type="link" icon={<Pencil size={15} />} onClick={() => setEditor(row)}>Sửa</Button> },
        ]} />
    </Panel>
    {manageRooms && <Panel title="Phân công bác sĩ theo phòng">
      <Input aria-label="Tìm bác sĩ để phân công" placeholder="Tìm tên hoặc mã bác sĩ" value={doctorQuery}
        onChange={event => setDoctorQuery(event.target.value)} allowClear />
      <Table<Catalog['doctors'][number]> rowKey="id" loading={loading} dataSource={(data?.doctors ?? []).filter(row =>
        `${row.display_name} ${row.code}`.toLocaleLowerCase('vi-VN').includes(doctorQuery.trim().toLocaleLowerCase('vi-VN')))}
        pagination={{ pageSize: 12, showSizeChanger: false, hideOnSinglePage: true }} columns={[
          { title: 'Bác sĩ', dataIndex: 'display_name' },
          { title: 'Phòng đang phân công', render: (_, doctor) => data?.rooms.filter(room => room.active
              && room.department_id === doctor.department_id && doctor.room_ids.includes(room.id)).map(room => room.name).join(', ') || 'Chưa phân công' },
          { title: 'Thao tác', render: (_, doctor) => <Button type="link" onClick={() => setAssignedDoctor(doctor)}>Phân công phòng</Button> },
        ]} />
    </Panel>}
    {assignedDoctor && <FormModal title={`Phân công phòng · ${assignedDoctor.display_name}`} onClose={() => setAssignedDoctor(undefined)}
      initial={{ room_ids: data?.rooms.filter(room => room.active && room.department_id === assignedDoctor.department_id
        && assignedDoctor.room_ids.includes(room.id)).map(room => room.id) ?? [] }}
      onSaved={reload} reload={reload} submit={values => mutate(`/doctors/${assignedDoctor.id}/rooms`, 'PUT', {
        room_ids: values.room_ids ?? [], expected_version: assignedDoctor.version,
      })} fields={<Form.Item label="Phòng được phân công" name="room_ids">
        <Select mode="multiple" allowClear optionFilterProp="label" options={data?.rooms
          .filter(room => room.active && room.department_id === assignedDoctor.department_id)
          .map(room => ({ value: room.id, label: room.name }))} />
      </Form.Item>} />}
    {editor && <FormModal title={`${existing ? 'Sửa' : 'Thêm'} ${named.singular}`}
      initial={existing ? { ...existing } : { active: true, consultation_price: 0, current_price: 0, kind: 'LAB', result_kind: 'ANY' }}
      onClose={() => setEditor(null)} onSaved={reload} reload={reload}
      submit={values => {
        const fieldsByKind: Record<CatalogKind, string[]> = {
          departments: [],
          rooms: ['department_id', 'consultation_price'],
          services: ['department_id', 'kind', 'result_kind', 'current_price', 'default_unit'],
          medications: ['strength', 'form', 'dispensing_unit'],
        }
        const payload = Object.fromEntries(['code', 'name', 'active', ...fieldsByKind[kind]].map(field => [field, values[field]]))
        return existing
          ? mutate(`/catalog/${kind}/${existing.id}`, 'PATCH', { ...payload, expected_version: existing.version })
          : mutate(`/catalog/${kind}`, 'POST', payload, true)
      }}
      fields={<div className="form-grid">
        <Form.Item label="Mã" name="code" rules={[...required, { pattern: /^[A-Za-z0-9_-]+$/, message: 'Dùng chữ, số, dấu gạch nối hoặc gạch dưới.' }]}>
          <Input maxLength={32} autoCapitalize="characters" />
        </Form.Item>
        <Form.Item label="Tên" name="name" rules={required}><Input maxLength={120} /></Form.Item>
        {needsDepartment && <Form.Item label="Khoa / bộ phận" name="department_id" rules={required}>
          <Select options={departmentOptions} showSearch optionFilterProp="label" />
        </Form.Item>}
        {kind === 'rooms' && <Form.Item label="Phí khám (đồng)" name="consultation_price" rules={required}>
          <InputNumber min={0} max={1_000_000_000_000} precision={0} className="full-width" />
        </Form.Item>}
        {kind === 'services' && <>
          <Form.Item label="Loại dịch vụ" name="kind" rules={required}><Select options={serviceKinds} /></Form.Item>
          <Form.Item label="Loại kết quả" name="result_kind" rules={required}><Select options={resultKinds} /></Form.Item>
          <Form.Item label="Đơn vị đo mặc định" name="default_unit"><Input maxLength={40} /></Form.Item>
          <Form.Item label="Đơn giá (đồng)" name="current_price" rules={required}>
            <InputNumber min={0} max={1_000_000_000_000} precision={0} className="full-width" />
          </Form.Item>
        </>}
        {kind === 'medications' && <>
          <Form.Item label="Hàm lượng" name="strength" rules={required}><Input maxLength={80} /></Form.Item>
          <Form.Item label="Dạng thuốc" name="form" rules={required}><Input maxLength={80} /></Form.Item>
          <Form.Item label="Đơn vị cấp phát" name="dispensing_unit"><Input maxLength={40} /></Form.Item>
        </>}
        <Form.Item label="Đang sử dụng" name="active" valuePropName="checked"><Switch /></Form.Item>
      </div>} />}
  </>
}

export function StaffWorkspace({ catalog }: { catalog?: Catalog }) {
  const [page, setPage] = useState(1)
  const [editor, setEditor] = useState<{ mode: 'new' } | { mode: 'edit' | 'roles'; user: StaffAccount } | null>(null)
  const [resetAccount, setResetAccount] = useState<StaffAccount | null>(null)
  const staff = useResource<Page<StaffAccount>>(query('/admin/users', { page, page_size: 15 }))
  const roles = useResource<{ code: RoleCode; label: string }[]>('/roles')
  const mutate = useMutation()
  const existing = editor && 'user' in editor ? editor.user : undefined
  const roleOptions = (roles.data ?? []).map(role => ({ value: role.code, label: roleLabels[role.code] ?? role.label }))
  const departmentOptions = (catalog?.departments ?? []).filter(row => row.active || row.id === existing?.department_id)
    .map(department => ({ value: department.id, label: department.name }))

  function submit(values: Values) {
    if (editor?.mode === 'roles' && existing) return mutate(`/admin/users/${existing.id}`, 'PATCH', {
      expected_version: existing.version, roles: values.roles,
    })
    if (editor?.mode === 'edit' && existing) return mutate(`/admin/users/${existing.id}`, 'PATCH', {
      expected_version: existing.version, display_name: values.display_name, active: values.active,
      department_id: values.department_id ?? null,
    })
    return mutate('/admin/users', 'POST', {
      username: values.username, display_name: values.display_name, temporary_password: values.temporary_password,
      department_id: values.department_id ?? null, roles: values.roles,
    }, true)
  }

  const roleField = <Form.Item label="Vai trò" name="roles" rules={required}>
    <Select mode="multiple" options={roleOptions} placeholder="Chọn vai trò" />
  </Form.Item>

  return <>
    <Title title="Tài khoản nhân viên" description="Cấp tài khoản, gán vai trò và khóa quyền truy cập."
      actions={<Button type="primary" icon={<Plus size={17} />} onClick={() => setEditor({ mode: 'new' })}>Thêm tài khoản</Button>} />
    <ResourceError error={staff.error ?? roles.error} retry={() => { staff.reload(); roles.reload() }} />
    <Panel title="Danh sách tài khoản" extra={<RefreshButton onClick={staff.reload} loading={staff.loading} />}>
      <Table<StaffAccount> rowKey="id" loading={staff.loading} dataSource={staff.data?.items ?? []} scroll={{ x: 780 }}
        locale={{ emptyText: <NoRows text="Chưa có tài khoản" /> }}
        pagination={{ current: page, pageSize: 15, total: staff.data?.total ?? 0, onChange: setPage, showSizeChanger: false }}
        columns={[
          { title: 'Nhân viên', width: 230, render: (_, row) => <RowPair primary={row.display_name} secondary={row.username} /> },
          { title: 'Khoa / bộ phận', render: (_, row) => catalog?.departments.find(department => department.id === row.department_id)?.name ?? '—' },
          { title: 'Vai trò', dataIndex: 'roles', render: (values: RoleCode[]) => <Space size={[0, 5]} wrap>
            {values.map(role => <Tag key={role}>{roleLabels[role]}</Tag>)}</Space> },
          { title: 'Trạng thái', dataIndex: 'active', render: (active: boolean) =>
            <Status value={active ? 'ACTIVE' : 'CANCELLED'} label={active ? 'Đang hoạt động' : 'Đã khóa'} /> },
          { title: 'Thao tác', width: 245, render: (_, account) => <Space size={1}>
            <Button type="link" onClick={() => setEditor({ mode: 'edit', user: account })}>Sửa</Button>
            <Button type="link" icon={<ShieldCheck size={14} />} onClick={() => setEditor({ mode: 'roles', user: account })}>Vai trò</Button>
            <Button type="link" onClick={() => setResetAccount(account)}>Đặt lại mật khẩu</Button>
          </Space> },
        ]} />
    </Panel>
    {editor && <FormModal title={editor.mode === 'roles' ? 'Gán vai trò' : editor.mode === 'new' ? 'Thêm tài khoản' : 'Sửa tài khoản'}
      initial={existing ? { ...existing, department_id: existing.department_id ?? undefined } : { active: true }}
      onSaved={staff.reload} onClose={() => setEditor(null)} submit={submit} reload={staff.reload}
      fields={<>
        {existing && (!!existing.pending_visits || !!existing.pending_cls) && <Alert type="warning" showIcon
          title="Nhân viên đang có công việc được phân công"
          description={`Còn ${existing.pending_visits ?? 0} lượt khám và ${existing.pending_cls ?? 0} mục CLS. Quản lý có thể bàn giao lượt sau khi khóa tài khoản.`} />}
        {editor.mode === 'roles' ? roleField : <div className="form-grid">
        {!existing && <Form.Item label="Tên đăng nhập" name="username" rules={[...required,
          { pattern: /^[A-Za-z0-9._-]+$/, message: 'Dùng chữ cái, số, dấu chấm, gạch nối hoặc gạch dưới.' }]}>
          <Input autoComplete="off" maxLength={64} />
        </Form.Item>}
        <Form.Item label="Tên hiển thị" name="display_name" rules={required}><Input maxLength={120} /></Form.Item>
        {!existing && <TemporaryPasswordField />}
        <Form.Item label="Khoa / bộ phận" name="department_id" extra="Bắt buộc với bác sĩ, kỹ thuật viên và người duyệt CLS.">
          <Select options={departmentOptions} allowClear showSearch optionFilterProp="label" />
        </Form.Item>
        {existing ? <Form.Item label="Tài khoản hoạt động" name="active" valuePropName="checked"><Switch /></Form.Item> : roleField}
        </div>}
      </>} />}
    {resetAccount && <FormModal title="Đặt lại mật khẩu" onClose={() => setResetAccount(null)}
      onSaved={staff.reload} reload={staff.reload} submit={values => mutate(`/admin/users/${resetAccount.id}/reset-password`, 'POST', {
        ...values, expected_version: resetAccount.version,
      }, true)} fields={<>
        <p>{resetAccount.display_name} sẽ phải đổi mật khẩu tạm khi đăng nhập lại.</p>
        <TemporaryPasswordField />
        <ReasonField />
      </>} />}
  </>
}

function TemporaryPasswordField() {
  return <Form.Item label="Mật khẩu tạm" name="temporary_password" rules={[
    { required: true, min: 12, message: 'Dùng ít nhất 12 ký tự.' },
  ]}><Input.Password autoComplete="new-password" maxLength={128} /></Form.Item>
}

const auditActions: Record<string, string> = {
  CREATE: 'Tạo mới', UPDATE: 'Cập nhật', LOGIN: 'Đăng nhập', LOGOUT: 'Đăng xuất',
  USER_CREATED: 'Tạo tài khoản', USER_UPDATED: 'Cập nhật tài khoản', USER_ROLES_UPDATED: 'Đổi vai trò',
  USER_UPDATE: 'Cập nhật tài khoản', USER_CREATE: 'Tạo tài khoản', ROLE_ASSIGN: 'Gán vai trò',
  CHANGE_PASSWORD: 'Đổi mật khẩu', RESET_PASSWORD: 'Đặt lại mật khẩu',
}

export function AuditWorkspace() {
  const [page, setPage] = useState(1)
  const [filters, setFilters] = useState<Values>({})
  const [form] = Form.useForm()
  const resource = useResource<Page<AuditEntry>>(query('/audit-logs', { ...filters, page, page_size: 20 }))
  const [visible, setVisible] = useState<AuditEntry | null>(null)
  return <>
    <Title title="Nhật ký quản trị" description="Tra cứu thao tác tài khoản và thay đổi quyền truy cập."
      actions={<RefreshButton onClick={resource.reload} loading={resource.loading} />} />
    <ResourceError error={resource.error} retry={resource.reload} />
    <Panel title="Hoạt động quản trị">
      <Form form={form} layout="vertical" onFinish={values => { setPage(1); setFilters(values) }}>
        <div className="form-grid">
          <Form.Item name="target_type" label="Loại đối tượng"><Select allowClear options={[
            { value: 'user', label: 'Tài khoản' }, { value: 'catalog', label: 'Danh mục' },
          ]} /></Form.Item>
          <Form.Item name="target_id" label="ID đối tượng" rules={[{ pattern: /^[1-9][0-9]*$/, message: 'Nhập ID hợp lệ.' }]}>
            <Input inputMode="numeric" maxLength={19} />
          </Form.Item>
          <Form.Item name="actor_id" label="ID người thực hiện" rules={[{ pattern: /^[1-9][0-9]*$/, message: 'Nhập ID hợp lệ.' }]}>
            <Input inputMode="numeric" maxLength={19} />
          </Form.Item>
          <Form.Item name="from" label="Từ ngày"><Input type="date" /></Form.Item>
          <Form.Item name="to" label="Đến ngày"><Input type="date" /></Form.Item>
        </div>
        <Space className="action-line">
          <Button type="primary" htmlType="submit">Lọc nhật ký</Button>
          <Button onClick={() => { form.resetFields(); setPage(1); setFilters({}) }}>Xóa bộ lọc</Button>
        </Space>
      </Form>
      <Table<AuditEntry> rowKey="id" loading={resource.loading} dataSource={resource.data?.items ?? []} scroll={{ x: 735 }}
        locale={{ emptyText: <NoRows text="Chưa có hoạt động được ghi nhận" /> }}
        pagination={{ current: page, pageSize: 20, total: resource.data?.total ?? 0, onChange: setPage, showSizeChanger: false }}
        columns={[
          { title: 'Thời điểm', dataIndex: 'created_at', render: dateTime },
          { title: 'Người thực hiện', render: (_, row) => row.actor_name ?? nameOf(row.actor) },
          { title: 'Thao tác', dataIndex: 'action', render: value => auditActions[value] ?? value },
          { title: 'Đối tượng', render: (_, row) => <span className="mono">{row.target_type} #{row.target_id}</span> },
          { title: 'Chi tiết', render: (_, row) => <Button type="link" onClick={() => setVisible(row)}>Xem</Button> },
        ]} />
    </Panel>
    {visible && <Modal title="Chi tiết thao tác" open centered onCancel={() => setVisible(null)} width={640}
      footer={<Button type="primary" onClick={() => setVisible(null)}>Đóng</Button>}>
      <dl className="definition-grid">
        <div><dt>Thao tác</dt><dd>{auditActions[visible.action] ?? visible.action}</dd></div>
        <div><dt>Thời điểm</dt><dd>{dateTime(visible.created_at)}</dd></div>
        <div><dt>Người thực hiện</dt><dd>{visible.actor_name ?? nameOf(visible.actor)}</dd></div>
        <div className="span-all"><dt>Mã truy vết</dt><dd className="mono">{visible.correlation_id}</dd></div>
        {visible.reason && <div className="span-all"><dt>Lý do</dt><dd>{visible.reason}</dd></div>}
        {visible.before && <div className="span-all"><dt>Thông tin cũ</dt><dd className="saved-text mono">{JSON.stringify(visible.before, null, 2)}</dd></div>}
        {visible.after && <div className="span-all"><dt>Thông tin mới</dt><dd className="saved-text mono">{JSON.stringify(visible.after, null, 2)}</dd></div>}
      </dl>
    </Modal>}
  </>
}
