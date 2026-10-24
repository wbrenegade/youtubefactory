import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { SaasRoot } from './root'
import '../styles.css'
import './saas.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <SaasRoot />
    </BrowserRouter>
  </React.StrictMode>,
)
