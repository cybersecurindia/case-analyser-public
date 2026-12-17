import React from 'react';
import ReactDOM from 'react-dom/client';
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ToastProvider, toast } from '../components/ui';
import App from './App';
import '../styles.css';
import './process.css';

const qc = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000, refetchOnWindowFocus: false,
      retry: (n, e) => n < 3 && ((e as { status?: number }).status ?? 500) >= 500,
    },
  },
  queryCache: new QueryCache({
    onError: (e, query) => { if (!query.meta?.silent) toast('error', 'Request failed', (e as Error).message); },
  }),
  mutationCache: new MutationCache({ onError: (e) => toast('error', 'Action failed', (e as Error).message) }),
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <App />
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
