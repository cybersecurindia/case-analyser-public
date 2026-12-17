import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ToastProvider, toast } from './components/ui';
import App from './App';
import './styles.css';

const qc = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: (n, e) => n < ((e as { status?: number }).status === 503 ? 4 : 1) && ((e as { status?: number }).status ?? 500) >= 500, refetchOnWindowFocus: false } },
  queryCache: new QueryCache({ onError: (e) => toast('error', 'Request failed', (e as Error).message) }),
  mutationCache: new MutationCache({ onError: (e) => toast('error', 'Action failed', (e as Error).message) }),
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
