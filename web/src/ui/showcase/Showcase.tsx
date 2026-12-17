import { useEffect, useState } from 'react';
import { Moon, Sun } from 'lucide-react';
import { IconButton, PillTabs, ToastProvider } from '../index';
import { BoardOverview } from './BoardOverview';
import { BoardProcessing } from './BoardProcessing';
import { BoardList } from './BoardList';
import { Gallery } from './Gallery';
import './showcase.css';

const BOARDS = [
  { id: 'overview', label: 'ref1 · Overview' },
  { id: 'processing', label: 'ref2 · Processing' },
  { id: 'list', label: 'ref3 · Items list' },
  { id: 'gallery', label: 'Components' },
];

function useHash(): [string, (v: string) => void] {
  const read = () => (location.hash.replace('#', '') || 'overview');
  const [h, setH] = useState(read);
  useEffect(() => {
    const fn = () => setH(read());
    window.addEventListener('hashchange', fn);
    return () => window.removeEventListener('hashchange', fn);
  }, []);
  return [h, (v) => (location.hash = v)];
}

export function Showcase() {
  const [board, setBoard] = useHash();
  const [theme, setTheme] = useState<'light' | 'dark'>(() => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('ca.ui2.theme', theme);
  }, [theme]);
  const bare = new URLSearchParams(location.search).has('bare');
  return (
    <ToastProvider>
      <div className="ui-app sc-root">
        {!bare && (
          <header className="sc-bar">
            <div className="sc-bar__brand">
              <span className="sc-bar__logo" aria-hidden="true" />
              <b>Case Analyser</b>
              <span className="ui-muted">UI v2 showcase</span>
            </div>
            <PillTabs aria-label="Board" items={BOARDS} value={board} onChange={setBoard} size="sm" />
            <IconButton
              label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              icon={theme === 'dark' ? <Sun size={17} /> : <Moon size={17} />}
              variant="card"
              size="sm"
              onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            />
          </header>
        )}
        <main className="sc-main">
          {board === 'processing' ? <BoardProcessing /> : board === 'list' ? <BoardList /> : board === 'gallery' ? <Gallery /> : <BoardOverview />}
        </main>
      </div>
    </ToastProvider>
  );
}
