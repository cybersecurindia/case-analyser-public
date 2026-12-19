import { useEffect } from 'react';
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom';
import CaseLayout from '../pages/CaseLayout';
import Overview from '../pages/Overview';
import Analyse from '../pages/Analyse';
import FileTree from '../pages/FileTree';
import Keywords from '../pages/Keywords';
import Entities from '../pages/Entities';
import Communications from '../pages/Communications';
import Timeline from '../pages/Timeline';
import Artifacts from '../pages/Artifacts';
import Tags from '../pages/Tags';
import EvidenceJobs from '../pages/EvidenceJobs';
import Audit from '../pages/Audit';
import {
  AutomationPage, ConnectionsPage, ConversationsPage, FindingsPage, HashSetsPage, LocationsPage, PicturesPage, PortableCasePage, ReportsPage,
  ReviewPage, SearchTermReportPage,
} from '../features';
import { TakeoutPage } from '../features/takeout';
import { CourtPage } from '../features/court';
import { WindowsArtifactsPage } from '../features/windows';
import { DocActivityPage } from '../features/docactivity';
import { CryptoPage } from '../features/crypto';
import { RemoteAccessPage } from '../features/remoteaccess';
import { MediaArtifactsPage } from '../features/media';
import { PhonePage } from '../features/phone';
import { SocialsPage } from '../features/socials';
import { DevicesPage } from '../features/devices';
import { CustomArtifactsPage } from '../features/custom';
import { ChronologyPage } from '../features/chronology';
import { DashboardsPage } from '../features/dashboards';
import { TarPage } from '../features/tar';
import { IntelPage, WatchlistsPage } from '../features/intel';
import { SigningPage } from '../features/signing';
import { QaReviewPage } from '../features/qareview';
import { DiaryPage } from '../features/diary';
import { TagStatsPage } from '../features/tagkeys';
import { ColocationPage, PersonProfilePage, PersonsPage } from '../features/persons';
import { AssistantPage } from '../features/assistant';
import { FacesPage } from '../features/faces';
import { TemplatesPage } from '../features/templates';
import { KeyEvidencePage } from '../features/keyevidence/KeyEvidencePage';
import { AppFinderPage } from '../features/appfinder';
import { DataExportPage } from '../features/dataexport';
import { ProvenancePage, SuperTimelinePage } from '../features/connections';
import { RawSearchPage } from '../features/rawsearch';
import { ThreatPage } from '../features/threat';
import OpenCase from './OpenCase';
import ItemWindow from './ItemWindow';
import { caseHome, useShell } from './shell';
import { useContextMenu } from '../components/Menu';
import { copyText } from '../lib/clipboard';
import { toast } from '../components/ui';
import { PluginsPage } from '../features/plugins';

/** Window-level desktop behaviour: no browser drop navigation, no browser context menu, shell hooks. */
function DesktopBehaviour() {
  const shell = useShell();
  const nav = useNavigate();
  const ctx = useContextMenu();

  // Programmatic entry points for the desktop shell (single-instance forwarding: evaluate_js).
  useEffect(() => {
    window.caseExaminer = {
      openCase: (path: string) => { shell.openPath(path, 'overview'); },
      openCaseId: (id: string) => nav(caseHome(id)),
    };
  }, [shell, nav]);

  useEffect(() => {
    // Dropping a file onto a WebView navigates away from the app — never allow that.
    const over = (e: DragEvent) => { if (e.dataTransfer?.types.includes('Files')) { e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'; } };
    const drop = (e: DragEvent) => {
      if (!e.dataTransfer?.types.includes('Files')) return;
      e.preventDefault();
      const f = e.dataTransfer.files?.[0] as (File & { pywebviewFullPath?: string; path?: string }) | undefined;
      const full = f?.pywebviewFullPath || f?.path;
      if (full) shell.openPath(full);
      else toast('info', 'Open case', 'Use File › Open case… (Ctrl+O) to choose a case folder.');
    };
    // Replace the browser context menu: text inputs keep theirs, selected text gets "Copy", elsewhere nothing.
    const menu = (e: MouseEvent) => {
      if (e.defaultPrevented) return;
      const t = e.target as HTMLElement;
      if (t.closest('input, textarea, [contenteditable="true"]')) return;
      e.preventDefault();
      const sel = window.getSelection()?.toString() || '';
      if (sel.trim()) ctx(e, [{ label: 'Copy', shortcut: 'Ctrl+C', onClick: async () => { if (await copyText(sel)) toast('info', 'Copied'); } }]);
    };
    window.addEventListener('dragover', over);
    window.addEventListener('drop', drop);
    window.addEventListener('contextmenu', menu);
    return () => { window.removeEventListener('dragover', over); window.removeEventListener('drop', drop); window.removeEventListener('contextmenu', menu); };
  }, [shell, ctx]);
  return null;
}

export default function App() {
  return (
    <>
      <DesktopBehaviour />
      <Routes>
        <Route path="/" element={<OpenCase />} />
        <Route path="/cases/:caseId/item/:itemId" element={<ItemWindow />} />
        <Route path="/cases/:caseId" element={<CaseLayout />}>
          <Route index element={<Navigate to="overview" replace />} />
          <Route path="overview" element={<Overview />} />
          <Route path="analyse" element={<Analyse />} />
          <Route path="tree" element={<FileTree />} />
          <Route path="keywords" element={<Keywords />} />
          <Route path="entities" element={<Entities />} />
          <Route path="communications" element={<Communications />} />
          <Route path="timeline" element={<Timeline />} />
          <Route path="artifacts" element={<Artifacts />} />
          <Route path="tags" element={<Tags />} />
          <Route path="evidence" element={<EvidenceJobs />} />
          <Route path="audit" element={<Audit />} />
          {/* feature bundle 1 (docs/FEATURES_B1.md) */}
          <Route path="findings" element={<FindingsPage />} />
          <Route path="connections" element={<ConnectionsPage />} />
          <Route path="reports" element={<ReportsPage />} />
          <Route path="conversations" element={<ConversationsPage />} />
          <Route path="conversations/:key" element={<ConversationsPage />} />
          <Route path="hashsets" element={<HashSetsPage />} />
          <Route path="automation" element={<AutomationPage />} />
          <Route path="search-terms" element={<SearchTermReportPage />} />
          <Route path="locations" element={<LocationsPage />} />
          {/* feature bundle 2: portable case, pictures gallery, review sets */}
          <Route path="portable" element={<PortableCasePage />} />
          <Route path="pictures" element={<PicturesPage />} />
          <Route path="review" element={<ReviewPage />} />
          <Route path="review/*" element={<ReviewPage />} />
          <Route path="takeout" element={<TakeoutPage />} />
          <Route path="court" element={<CourtPage />} />
          <Route path="windows" element={<WindowsArtifactsPage />} />
          <Route path="doc-activity" element={<DocActivityPage />} />
          <Route path="crypto" element={<CryptoPage />} />
          <Route path="remote-access" element={<RemoteAccessPage />} />
          <Route path="media-artifacts" element={<MediaArtifactsPage />} />
          <Route path="phone" element={<PhonePage />} />
          <Route path="socials" element={<SocialsPage />} />
          <Route path="devices" element={<DevicesPage />} />
          <Route path="custom-artifacts" element={<CustomArtifactsPage />} />
          <Route path="chronology" element={<ChronologyPage />} />
          <Route path="dashboards" element={<DashboardsPage />} />
          <Route path="tar" element={<TarPage />} />
          <Route path="intel" element={<IntelPage />} />
          <Route path="watchlists" element={<WatchlistsPage />} />
          <Route path="signing" element={<SigningPage />} />
          <Route path="qa" element={<QaReviewPage />} />
          <Route path="diary" element={<DiaryPage />} />
          <Route path="tag-stats" element={<TagStatsPage />} />
          <Route path="faces" element={<FacesPage />} />
          <Route path="assistant" element={<AssistantPage />} />
          <Route path="persons" element={<PersonsPage />} />
          <Route path="persons/:personId" element={<PersonProfilePage />} />
          <Route path="colocation" element={<ColocationPage />} />
          <Route path="templates" element={<TemplatesPage />} />
          <Route path="key-evidence" element={<KeyEvidencePage />} />
          <Route path="app-finder" element={<AppFinderPage />} />
          <Route path="threat" element={<ThreatPage />} />
          <Route path="data-export" element={<DataExportPage />} />
          <Route path="provenance" element={<ProvenancePage />} />
          <Route path="super-timeline" element={<SuperTimelinePage />} />
          <Route path="raw-search" element={<RawSearchPage />} />
          <Route path="plugins" element={<PluginsPage />} />
          <Route path="*" element={<Navigate to="overview" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </>
  );
}
