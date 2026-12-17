import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Briefcase, FolderPlus, Moon, Plus, Search, Sun } from 'lucide-react';
import { api } from '../api/client';
import { fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { useTheme } from '../lib/hooks';
import { Empty, ErrorBox, Modal, Skeleton, useToast } from '../components/ui';

function CreateCase({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [examiner, setExaminer] = useState(() => localStorage.getItem('ca.examiner') || '');
  const qc = useQueryClient();
  const nav = useNavigate();
  const toast = useToast();
  const m = useMutation({
    mutationFn: () => api.createCase({ name: name.trim(), description: description.trim() || undefined, examiner: examiner.trim() || undefined }),
    onSuccess: (c) => {
      if (examiner) localStorage.setItem('ca.examiner', examiner);
      qc.invalidateQueries({ queryKey: ['cases'] });
      toast('success', `Case “${c.name}” created`);
      nav(`/cases/${c.id}/evidence`);
    },
  });
  return (
    <Modal title="New case" onClose={onClose}
      footer={<><button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={!name.trim() || m.isPending} onClick={() => m.mutate()}>{m.isPending ? 'Creating…' : 'Create case'}</button></>}>
      <label className="field">Case name<input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Operation Nightjar" onKeyDown={(e) => e.key === 'Enter' && name.trim() && m.mutate()} /></label>
      <label className="field">Description<textarea className="textarea" style={{ fontFamily: 'inherit', fontSize: 13 }} rows={3} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Reference, offence, scope…" /></label>
      <label className="field">Examiner<input className="input" value={examiner} onChange={(e) => setExaminer(e.target.value)} placeholder="Name / badge number" /></label>
    </Modal>
  );
}

export default function CasesHome() {
  const { data, isLoading, error } = useQuery({ queryKey: ['cases'], queryFn: api.listCases });
  const [creating, setCreating] = useState(false);
  const [theme, setTheme] = useTheme();
  return (
    <div style={{ minHeight: '100%' }}>
      <header className="topbar" style={{ height: 48 }}>
        <Link to="/" className="brand"><span className="brand-logo"><Search size={14} strokeWidth={2.6} /></span>Case Analyser</Link>
        <div style={{ flex: 1 }} />
        <button className="btn ghost sm icon" aria-label="Toggle theme" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}</button>
      </header>
      <div className="home">
        <div className="home-hero">
          <div>
            <h1>Cases</h1>
            <div className="muted" style={{ marginTop: 4 }}>Ingest pre-extracted logical folders into a self-contained case, then search and analyse.</div>
          </div>
          <div style={{ flex: 1 }} />
          <button className="btn primary" onClick={() => setCreating(true)}><Plus size={15} /> New case</button>
        </div>
        {error ? <ErrorBox error={error} /> : isLoading ? (
          <div className="case-grid">{[0, 1, 2].map((i) => <div key={i} className="card case-card"><Skeleton h={18} w="60%" /><Skeleton h={12} /><Skeleton h={30} w="80%" /></div>)}</div>
        ) : !data?.length ? (
          <div className="card"><Empty icon={<FolderPlus size={22} />} title="No cases yet" action={<button className="btn primary" onClick={() => setCreating(true)}><Plus size={15} /> Create your first case</button>}>
            A case is a single folder containing the index, extracted text and a verified copy of every native file — it keeps working when the source drive is disconnected.
          </Empty></div>
        ) : (
          <div className="case-grid">
            {data.map((c) => (
              <Link key={c.id} to={`/cases/${c.id}/overview`} className="card case-card">
                <div className="row">
                  <span className="caticon" style={{ width: 32, height: 32, background: 'color-mix(in srgb, var(--accent) 15%, transparent)', color: 'var(--accent)' }}><Briefcase size={16} /></span>
                  <div className="grow">
                    <div style={{ fontWeight: 650, fontSize: 15 }} className="ellipsis">{c.name}</div>
                    <div className="faint small">{c.examiner ? `${c.examiner} · ` : ''}created {fmtDate(c.created_at, { seconds: false })}</div>
                  </div>
                </div>
                <div className="muted small" style={{ minHeight: 36 }}>{c.description || <span className="faint">No description</span>}</div>
                <div className="stats">
                  <div><b>{fmtNum(c.items)}</b><span className="faint small">items</span></div>
                  <div><b>{fmtBytes(c.bytes)}</b><span className="faint small">indexed</span></div>
                  {c.items === 0 && <span className="badge warn" style={{ alignSelf: 'center', marginLeft: 'auto' }}>Needs evidence</span>}
                </div>
              </Link>
            ))}
          </div>
        )}
      </div>
      {creating && <CreateCase onClose={() => setCreating(false)} />}
    </div>
  );
}
