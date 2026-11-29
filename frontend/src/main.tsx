// Global error suppression for browser extensions / autoplay aborts
if (typeof window !== 'undefined') {
  const isAbort = (e: any): boolean => {
    if (!e) return false;
    let str = '';
    try {
      str = (e.name || '') + ' ' + (e.message || '') + ' ' + String(e);
    } catch (_) {}
    return (
      str.includes('AbortError') ||
      str.includes('interrupted by a call to pause') ||
      (str.includes('play()') && str.includes('pause()'))
    );
  };

  window.addEventListener(
    'unhandledrejection',
    (event) => {
      if (isAbort(event.reason)) {
        event.preventDefault();
        if (typeof event.stopImmediatePropagation === 'function') {
          event.stopImmediatePropagation();
        }
      }
    },
    true
  );

  const prevOnError = window.onerror;
  window.onerror = function (msg, url, line, col, error) {
    if (isAbort(msg) || isAbort(error)) return true;
    if (typeof prevOnError === 'function') {
      return prevOnError.apply(this, arguments as any);
    }
    return false;
  };

  const origError = console.error;
  console.error = (...args: any[]) => {
    if (args.some(isAbort)) return;
    origError(...args);
  };
}

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
