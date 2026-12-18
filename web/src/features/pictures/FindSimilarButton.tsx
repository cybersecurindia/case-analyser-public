import { useNavigate } from 'react-router-dom';
import { ScanSearch } from 'lucide-react';
import { Button, IconButton } from '../../ui';
import { picturesHref } from './api';

/** Opens the Pictures page with the pictures that look like this item (perceptual-hash search; derived). */
export function FindSimilarButton({ caseId, itemId, compact }: { caseId: string; itemId: number; compact?: boolean }) {
  const nav = useNavigate();
  const go = (e: { stopPropagation: () => void }) => { e.stopPropagation(); nav(picturesHref(caseId, itemId)); };
  return compact ? (
    <IconButton label="Find similar pictures" variant="soft" size="sm" icon={<ScanSearch size={16} strokeWidth={1.8} aria-hidden="true" />} onClick={go} />
  ) : (
    <Button size="sm" variant="secondary" leadingIcon={<ScanSearch size={15} strokeWidth={1.8} />} onClick={go} title="Find pictures that look like this one">
      Find similar
    </Button>
  );
}
