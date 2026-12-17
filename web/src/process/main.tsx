import React from 'react';
import ReactDOM from 'react-dom/client';
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import '../ui';
import { ToastProvider } from '../ui';
import { NotifyBridge, notify } from './notify';
import App from './App';
import './process.css';

const qc = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000, refetchOnWindowFocus: false,
      retry: (n, e) => n < 3 && ((e as { status?: number }).status ?? 500) >= 500,
    },
  },
  queryCache: new QueryCache({
    onError: (e, query) => { if (!query.meta?.silent) notify('error', 'Request failed', (e as Error).message); },
  }),
  mutationCache: new MutationCache({ onError: (e) => notify('error', 'Action failed', (e as Error).message) }),
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <NotifyBridge />
        <App />
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
