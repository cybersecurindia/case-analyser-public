import { Navigate, Route, Routes } from 'react-router-dom';
import CasesHome from './pages/CasesHome';
import CaseLayout from './pages/CaseLayout';
import Overview from './pages/Overview';
import Analyse from './pages/Analyse';
import FileTree from './pages/FileTree';
import Keywords from './pages/Keywords';
import Entities from './pages/Entities';
import Communications from './pages/Communications';
import Timeline from './pages/Timeline';
import Artifacts from './pages/Artifacts';
import Tags from './pages/Tags';
import EvidenceJobs from './pages/EvidenceJobs';
import Audit from './pages/Audit';

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<CasesHome />} />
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
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
