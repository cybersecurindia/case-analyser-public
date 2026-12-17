// Case Examiner entry (served at /examine/). Desktop window: pywebview; developer mode: any browser.
import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import '../lib/zoom';
import '../lib/desktop';
import { ToastProvider, toast } from '../components/ui';
import { ContextMenuProvider } from '../components/Menu';
import { ShellProvider } from './shell';
import App from './App';
import '../styles.css';

const qc = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: (n, e) => n < ((e as { status?: number }).status === 503 ? 4 : 1) && ((e as { status?: number }).status ?? 500) >= 500, refetchOnWindowFocus: false } },
  queryCache: new QueryCache({ onError: (e, q) => { if (q.meta?.silent) return; toast('error', 'Request failed', (e as Error).message); } }),
  mutationCache: new MutationCache({ onError: (e) => toast('error', 'Action failed', (e as Error).message) }),
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <ContextMenuProvider>
          <BrowserRouter basename="/examine">
            <ShellProvider>
              <App />
            </ShellProvider>
          </BrowserRouter>
        </ContextMenuProvider>
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
