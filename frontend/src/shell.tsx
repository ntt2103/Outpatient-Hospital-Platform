import { Alert, Button, Drawer, Dropdown, Form, Input, Result, Space, Spin } from 'antd'
import {
  Activity, ArrowRight, BarChart3, CalendarDays, ChevronDown, ClipboardList, FlaskConical,
  Layers3, LogOut, Menu, ShieldCheck, Stethoscope, Users, Wallet,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { AuditWorkspace, CatalogWorkspace, StaffWorkspace } from './admin'
import { api, ApiError, errorText, setCsrfToken, useResource } from './api'
import { BillingWorkspace } from './billing'
import { ClinicalWorkspace } from './clinical'
import { EncounterList, PatientWorkspace, ReceptionWorkspace } from './encounters'
import { ClsWorkspace } from './cls'
import { ReportsWorkspace } from './reports'
import { initials, roleLabels } from './shared'
import type { Catalog, RoleCode, SessionUser } from './types'

export type Workspace = 'reception' | 'patients' | 'doctor' | 'cls' | 'billing' | 'catalog' | 'staff' | 'audit' | 'reports'

const navigation: { id: Workspace; label: string; role: RoleCode; icon: typeof Activity }[] = [
  { id: 'reception', label: 'Tiếp nhận', role: 'RECEPTION', icon: ClipboardList },
  { id: 'patients', label: 'Bệnh nhân', role: 'RECEPTION', icon: Users },
  { id: 'doctor', label: 'Khám bệnh', role: 'DOCTOR', icon: Stethoscope },
  { id: 'cls', label: 'Cận lâm sàng', role: 'CLS', icon: FlaskConical },
  { id: 'billing', label: 'Thu ngân', role: 'CASHIER', icon: Wallet },
  { id: 'reports', label: 'Báo cáo', role: 'MANAGER', icon: BarChart3 },
  { id: 'catalog', label: 'Danh mục', role: 'ADMIN', icon: Layers3 },
  { id: 'staff', label: 'Tài khoản', role: 'ADMIN', icon: Users },
  { id: 'audit', label: 'Nhật ký', role: 'ADMIN', icon: ShieldCheck },
]

function useHash() {
  const [hash, setHash] = useState(window.location.hash.slice(2))
  useEffect(() => {
    const change = () => setHash(window.location.hash.slice(2))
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
    setCsrfToken(session.csrf_token)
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
      setCsrfToken('')
      setNotice('Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại.')
      setUser(null)
    }
    window.addEventListener('session-expired', expire)
    return () => {
      controller.abort()
      window.removeEventListener('session-expired', expire)
    }
  }, [])

  if (user === undefined) return <div className="full-loader"><Spin size="large" description="Đang kiểm tra phiên…" /></div>
  if (!user) return <Login onSuccess={establish} notice={notice} />
  return <Shell user={user} onLogout={async () => {
    await api('/auth/logout', { method: 'POST' })
    setCsrfToken('')
    setUser(null)
    setNotice(undefined)
  }} />
}

function Shell({ user, onLogout }: { user: SessionUser; onLogout: () => Promise<void> }) {
  const hash = useHash()
  const [mobileOpen, setMobileOpen] = useState(false)
  const [logoutError, setLogoutError] = useState<string>()
  const catalog = useResource<Catalog>('/catalog')
  const links = navigation.filter(link => user.roles.includes(link.role))
  const [requested, rawId] = hash.split('/')
  const selected = links.find(link => link.id === requested) ?? links[0]
  const id = rawId && /^\d+$/.test(rawId) ? Number(rawId) : undefined

  const menu = <>
    <Brand />
    <nav aria-label="Phân hệ">
      {links.map(({ id: key, icon: Icon, label }) =>
        <a key={key} href={`#/${key}`} className={selected?.id === key ? 'nav-link selected' : 'nav-link'}
          aria-current={selected?.id === key ? 'page' : undefined} onClick={() => setMobileOpen(false)}>
          <Icon size={19} /><span>{label}</span>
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
    ? <BillingWorkspace id={id} />
    : <EncounterList mode="billing" catalog={catalog.data} />
  if (selected?.id === 'catalog') workspace = <CatalogWorkspace resource={catalog} />
  if (selected?.id === 'staff') workspace = <StaffWorkspace catalog={catalog.data} />
  if (selected?.id === 'audit') workspace = <AuditWorkspace />
  if (selected?.id === 'reports') workspace = <ReportsWorkspace />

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
  </div>
}
