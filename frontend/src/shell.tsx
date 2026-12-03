import { Alert, Button, Drawer, Dropdown, Form, Input, Result, Space, Spin } from 'antd'
import {
  Activity, ArrowRight, BarChart3, CalendarDays, ChevronDown, ClipboardList, FlaskConical,
  KeyRound, Layers3, LogOut, Menu, ShieldCheck, Stethoscope, Users, Wallet,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { AuditWorkspace, CatalogWorkspace, StaffWorkspace } from './admin'
import { api, ApiError, errorText, useResource } from './api'
import { BillingWorkspace, ReconciliationList } from './billing'
import { ClinicalWorkspace } from './clinical'
import { DocumentPreview, isDocumentKind } from './document-print'
import { EncounterList, HandoffWorkspace, PatientWorkspace, ReceptionWorkspace } from './encounters'
import { ClsWorkspace } from './cls'
import { OperationsWorkspace, ReportsWorkspace } from './reports'
import { beforeRouteChangeEvent, FormModal, initials, roleLabels } from './shared'
import type { Values } from './shared'
import type { Catalog, RoleCode, SessionUser } from './types'

export type Workspace = 'reception' | 'patients' | 'doctor' | 'cls' | 'billing' | 'catalog' | 'staff' | 'audit' | 'reports' | 'reconciliation' | 'operations' | 'handoffs'

const navigation: { id: Workspace; label: string; role: RoleCode; icon: typeof Activity }[] = [
  { id: 'reception', label: 'Tiếp nhận', role: 'RECEPTION', icon: ClipboardList },
  { id: 'patients', label: 'Bệnh nhân', role: 'RECEPTION', icon: Users },
  { id: 'doctor', label: 'Khám bệnh', role: 'DOCTOR', icon: Stethoscope },
  { id: 'cls', label: 'Cận lâm sàng', role: 'CLS', icon: FlaskConical },
  { id: 'billing', label: 'Thu ngân', role: 'CASHIER', icon: Wallet },
  { id: 'operations', label: 'Vận hành', role: 'MANAGER', icon: Activity },
  { id: 'handoffs', label: 'Bàn giao lượt', role: 'MANAGER', icon: Stethoscope },
  { id: 'reports', label: 'Báo cáo', role: 'MANAGER', icon: BarChart3 },
  { id: 'reconciliation', label: 'Đối chiếu', role: 'MANAGER', icon: Wallet },
  { id: 'catalog', label: 'Danh mục', role: 'ADMIN', icon: Layers3 },
  { id: 'staff', label: 'Tài khoản', role: 'ADMIN', icon: Users },
  { id: 'audit', label: 'Nhật ký', role: 'ADMIN', icon: ShieldCheck },
]

function useHash() {
  function readRoute() {
    return window.location.hash.slice(2) || (window.location.pathname.startsWith('/print/') ? window.location.pathname.slice(1) : '')
  }
  const [hash, setHash] = useState(readRoute)
  useEffect(() => {
    function change(event: HashChangeEvent) {
      const routeChange = new CustomEvent(beforeRouteChangeEvent, {
        cancelable: true, detail: () => { window.location.assign(event.newURL) },
      })
      if (window.dispatchEvent(routeChange)) setHash(readRoute())
      else window.history.replaceState(window.history.state, '', event.oldURL)
    }
    window.addEventListener('hashchange', change)
    return () => window.removeEventListener('hashchange', change)
  }, [])
  return hash
}

function Brand() {
  return <div className="brand">
    <span className="brand-icon"><Activity size={25} strokeWidth={2.5} /></span>
    <span><strong>Ngoại trú</strong><small>Quản lý phòng khám</small></span>
  </div>
}

function Login({ onSuccess, notice }: { onSuccess: (user: SessionUser) => void; notice?: string }) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>()
  async function login(values: { username: string; password: string }) {
    setLoading(true)
    setError(undefined)
    try {
      onSuccess(await api<SessionUser>('/auth/login', { method: 'POST', body: values }))
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setLoading(false)
    }
  }
  function preventWhitespace(event: FormEvent<HTMLInputElement>) {
    event.currentTarget.value = event.currentTarget.value.trimStart()
  }

  return <main className="login-page">
    <div className="login-overview">
      <Brand />
      <div className="login-lead">
        <div className="login-symbol"><Activity size={52} strokeWidth={1.45} /></div>
        <h1>Phòng khám <br />Ngoại trú</h1>
        <p>Tiếp nhận, khám bệnh, cận lâm sàng và thanh toán trên cùng một hồ sơ lượt khám.</p>
      </div>
      <div className="login-caption"><ShieldCheck size={17} /> Khu vực dành cho nhân viên</div>
    </div>
    <div className="login-form">
      <div className="login-fields">
        <h2>Đăng nhập</h2>
        <p>Dùng tài khoản được quản trị viên cấp.</p>
        {notice && <Alert className="form-alert" type="info" showIcon title={notice} />}
        {error && <Alert className="form-alert" type="error" showIcon title={error} />}
        <Form onFinish={login} layout="vertical" requiredMark={false} size="large">
          <Form.Item name="username" label="Tên đăng nhập" rules={[{ required: true, message: 'Nhập tên đăng nhập.' }]}>
            <Input autoComplete="username" autoCapitalize="none" maxLength={64} onInput={preventWhitespace} />
          </Form.Item>
          <Form.Item name="password" label="Mật khẩu" rules={[{ required: true, message: 'Nhập mật khẩu.' }]}>
            <Input.Password autoComplete="current-password" maxLength={128} />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={loading} block icon={<ArrowRight size={18} />} iconPosition="end">
            Đăng nhập
          </Button>
        </Form>
      </div>
    </div>
  </main>
}

export function ClinicApp() {
  const [user, setUser] = useState<SessionUser | null | undefined>(undefined)
  const [notice, setNotice] = useState<string>()
  function establish(session: SessionUser) {
    setUser(session)
    setNotice(undefined)
  }

  useEffect(() => {
    const controller = new AbortController()
    api<SessionUser>('/auth/me', { signal: controller.signal }).then(establish).catch(error => {
      if (!controller.signal.aborted) {
        if (!(error instanceof ApiError && error.status === 401)) setNotice(errorText(error))
        setUser(null)
      }
    })
    const expire = () => {
      setNotice('Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại.')
      setUser(null)
    }
    window.addEventListener('session-expired', expire)
    return () => {
      controller.abort()
      window.removeEventListener('session-expired', expire)
    }
  }, [])

  function clearSession(message?: string) {
    setUser(null)
    setNotice(message)
  }

  async function logout() {
    await api('/auth/logout', { method: 'POST' })
    clearSession()
  }

  function passwordChanged() {
    clearSession('Đã đổi mật khẩu. Hãy đăng nhập lại bằng mật khẩu mới.')
  }

  if (user === undefined) return <div className="full-loader"><Spin size="large" description="Đang kiểm tra phiên…" /></div>
  if (!user) return <Login onSuccess={establish} notice={notice} />
  if (user.must_change_password) return <RequiredPasswordChange onSaved={passwordChanged} onLogout={logout} />
  return <Shell user={user} onLogout={logout} onPasswordChanged={passwordChanged} />
}

const passwordFields = <>
  <Form.Item label="Mật khẩu hiện tại" name="current_password" rules={[{ required: true, message: 'Nhập mật khẩu hiện tại.' }]}>
    <Input.Password autoComplete="current-password" maxLength={128} />
  </Form.Item>
  <Form.Item label="Mật khẩu mới" name="new_password" rules={[{ required: true, min: 12, message: 'Nhập ít nhất 12 ký tự.' }]}>
    <Input.Password autoComplete="new-password" maxLength={128} />
  </Form.Item>
</>

function submitPassword(values: Values) {
  return api('/auth/change-password', { method: 'POST', body: values })
}

function RequiredPasswordChange({ onSaved, onLogout }: { onSaved: () => void; onLogout: () => Promise<void> }) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string>()

  async function save(values: Values) {
    setError(undefined)
    setSaving(true)
    try { await submitPassword(values); onSaved() } catch (failure) { setError(errorText(failure)) } finally { setSaving(false) }
  }

  return <main className="login-form">
    <div className="login-fields">
      <h2>Đổi mật khẩu tạm</h2>
      <p>Đặt mật khẩu mới trước khi sử dụng các chức năng của phòng khám.</p>
      {error && <Alert className="form-alert" type="error" showIcon title={error} />}
      <Form onFinish={save} layout="vertical" requiredMark={false}>
        {passwordFields}
        <Button type="primary" htmlType="submit" loading={saving} block>Lưu mật khẩu mới</Button>
        <Button block disabled={saving} onClick={() => { void onLogout().catch(failure => setError(errorText(failure))) }}>
          Đăng xuất
        </Button>
      </Form>
    </div>
  </main>
}

function Shell({ user, onLogout, onPasswordChanged }: {
  user: SessionUser; onLogout: () => Promise<void>; onPasswordChanged: () => void
}) {
  const hash = useHash()
  const [mobileOpen, setMobileOpen] = useState(false)
  const [logoutError, setLogoutError] = useState<string>()
  const [changingPassword, setChangingPassword] = useState(false)
  const catalog = useResource<Catalog>('/catalog')
  const manager = user.roles.includes('MANAGER')
  const links = navigation.filter(link => user.roles.includes(link.role) || (link.id === 'catalog' && manager)
    || (link.id === 'cls' && user.roles.includes('CLS_CONFIRM'))
    || (link.id === 'reports' && user.roles.includes('CASHIER')))
  const [requested, rawId, documentId] = hash.split('/')
  const selected = links.find(link => link.id === requested) ?? links[0]
  const id = rawId && /^\d+$/.test(rawId) ? rawId : undefined

  if (requested === 'print') {
    const close = () => window.location.assign('/#/')
    if (!rawId || !isDocumentKind(rawId) || !/^[1-9]\d*$/.test(documentId ?? '')) {
      return <Result status="404" title="Đường dẫn in không hợp lệ" extra={<Button onClick={close}>Về trang chính</Button>} />
    }
    return <DocumentPreview kind={rawId} id={documentId} onClose={close} standalone />
  }

  const menu = <>
    <Brand />
    <nav aria-label="Phân hệ">
      {links.map(({ id: key, icon: Icon, label }) =>
        <a key={key} href={`#/${key}`} className={selected?.id === key ? 'nav-link selected' : 'nav-link'}
          aria-current={selected?.id === key ? 'page' : undefined} onClick={() => setMobileOpen(false)}>
          <Icon size={19} /><span>{key === 'reports' && !manager ? 'Báo cáo tài chính' : label}</span>
        </a>,
      )}
    </nav>
  </>

  let workspace: ReactNode = <Result status="403" title="Tài khoản chưa có phân hệ"
    subTitle="Liên hệ quản trị viên để được cấp vai trò phù hợp." />
  if (selected?.id === 'reception') workspace = id
    ? <ReceptionWorkspace id={id} catalog={catalog.data} />
    : <EncounterList mode="reception" catalog={catalog.data} />
  if (selected?.id === 'patients') workspace = <PatientWorkspace id={id} catalog={catalog.data} />
  if (selected?.id === 'doctor') workspace = id
    ? <ClinicalWorkspace id={id} catalog={catalog.data} />
    : <EncounterList mode="doctor" catalog={catalog.data} />
  if (selected?.id === 'cls') workspace = <ClsWorkspace user={user} id={id} />
  if (selected?.id === 'billing') workspace = id
    ? <BillingWorkspace id={id} user={user} />
    : <EncounterList mode="billing" catalog={catalog.data} />
  if (selected?.id === 'reconciliation') workspace = id
    ? <BillingWorkspace id={id} user={user} fromReconciliation />
    : <ReconciliationList />
  if (selected?.id === 'catalog') workspace = <CatalogWorkspace resource={catalog} manageRooms={manager} />
  if (selected?.id === 'staff') workspace = <StaffWorkspace catalog={catalog.data} />
  if (selected?.id === 'audit') workspace = <AuditWorkspace />
  if (selected?.id === 'operations') workspace = <OperationsWorkspace catalog={catalog.data} />
  if (selected?.id === 'handoffs') workspace = id
    ? <HandoffWorkspace id={id} catalog={catalog.data} /> : <EncounterList mode="handoffs" catalog={catalog.data} />
  if (selected?.id === 'reports') workspace = <ReportsWorkspace financeOnly={!manager} />

  async function logout() {
    setLogoutError(undefined)
    try { await onLogout() } catch (error) { setLogoutError(errorText(error)) }
  }

  return <div className="app-shell">
    <aside className="sidebar">{menu}</aside>
    <Drawer rootClassName="mobile-drawer" styles={{ section: { background: 'var(--nav)' } }} placement="left" size={256} title={null} open={mobileOpen}
      onClose={() => setMobileOpen(false)} closable={false}>{menu}</Drawer>
    <div className="workspace">
      <header className="topbar">
        <div className="breadcrumb">
          <Button className="menu-toggle" type="text" aria-label="Mở thanh điều hướng" onClick={() => setMobileOpen(true)}
            icon={<Menu size={22} />} />
          {selected && <><selected.icon size={17} /><span>{selected.label}</span></>}
        </div>
        <div className="topbar-actions">
          <span className="today"><CalendarDays size={16} />{new Intl.DateTimeFormat('vi-VN', {
            year: 'numeric', month: 'short', day: 'numeric', timeZone: 'Asia/Ho_Chi_Minh',
          }).format(new Date())}</span>
          <Dropdown trigger={['click']} menu={{ items: [
            { key: 'roles', label: user.roles.map(role => roleLabels[role]).join(', '), disabled: true },
            { type: 'divider' },
            { key: 'password', label: 'Đổi mật khẩu', icon: <KeyRound size={16} />, onClick: () => setChangingPassword(true) },
            { key: 'logout', label: 'Đăng xuất', icon: <LogOut size={16} />, onClick: logout },
          ] }} placement="bottomRight">
            <button className="account-button" aria-label="Tài khoản và đăng xuất">
              <span className="avatar">{initials(user.display_name)}</span>
              <span className="account-name">{user.display_name}</span>
              <ChevronDown size={14} />
            </button>
          </Dropdown>
        </div>
      </header>
      <main className="workspace-content" key={`${selected?.id}/${id ?? ''}`}>
        {(Boolean(logoutError) || (Boolean(catalog.error) && selected?.id !== 'catalog')) && <Space orientation="vertical" className="full-width">
          {logoutError && <Alert type="error" showIcon title={logoutError} />}
          {Boolean(catalog.error) && selected?.id !== 'catalog' && <Alert type="warning" showIcon title="Chưa tải được danh mục."
            action={<Button size="small" onClick={catalog.reload}>Tải lại</Button>} />}
        </Space>}
        {workspace}
      </main>
    </div>
    {changingPassword && <FormModal title="Đổi mật khẩu" fields={passwordFields} submit={submitPassword}
      onClose={() => setChangingPassword(false)} onSaved={onPasswordChanged} okText="Lưu mật khẩu mới" />}
  </div>
}
