import '@fontsource/be-vietnam-pro/400.css'
import '@fontsource/be-vietnam-pro/500.css'
import '@fontsource/be-vietnam-pro/600.css'
import '@fontsource/be-vietnam-pro/700.css'
import { App as AntApp, ConfigProvider } from 'antd'
import viVN from 'antd/locale/vi_VN'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { ClinicApp } from './shell'
import './style.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ConfigProvider locale={viVN} theme={{
      token: {
        colorPrimary: '#087c72', colorInfo: '#087c72', colorText: '#172d40',
        colorTextSecondary: '#5a6c7e', colorBorder: '#d8e2e9', borderRadius: 9,
        fontFamily: '"Be Vietnam Pro", "Segoe UI", sans-serif', controlHeight: 38,
      },
      components: {
        Table: { headerBg: '#f5f8fa', headerColor: '#486074', cellPaddingBlock: 14 },
        Button: { fontWeight: 600, defaultShadow: 'none', primaryShadow: 'none' },
        Modal: { titleFontSize: 18 },
      },
    }}>
      <AntApp><ClinicApp /></AntApp>
    </ConfigProvider>
  </StrictMode>,
)
