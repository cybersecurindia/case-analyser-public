// Feature bundle 1 — "extra" UI (docs/FEATURES_B1.md §3–§7): conversations, e-mail threads, hash sets, automation,
// search-term report, locations. Exports and prop types are the contract used by the Examiner shell and DetailPane.
import type { ReactNode } from 'react';
import './extra.css';
import { ConversationsPage as Conversations } from './Conversations';
import { HashSetsPage as HashSets } from './HashSets';
import { AutomationPage as Automation } from './Automation';
import { SearchTermReportPage as SearchTerms } from './SearchTerms';
import { LocationsPage as Locations } from './Locations';
import { ThreadPanel as Thread } from './ThreadPanel';
import { ConversationPanel as ConvPanel } from './ConversationPanel';
import { HashBadge as HashBadgeImpl } from './HashBadge';

/** Route /cases/:caseId/conversations and /cases/:caseId/conversations/:key — chat bubble view (?around=artifactId). */
export function ConversationsPage(): ReactNode { return <Conversations /> }
/** Route /cases/:caseId/hashsets — hash-set library, matching and hits. */
export function HashSetsPage(): ReactNode { return <HashSets /> }
/** Route /cases/:caseId/automation — automation rules and runs. */
export function AutomationPage(): ReactNode { return <Automation /> }
/** Route /cases/:caseId/search-terms — search term report. */
export function SearchTermReportPage(): ReactNode { return <SearchTerms /> }
/** Route /cases/:caseId/locations — locations list. */
export function LocationsPage(): ReactNode { return <Locations /> }
/** Detail-pane tab content for an e-mail: its thread (reply tree, inclusive markers). */
export function ThreadPanel(p: { caseId: string; itemId: number }): ReactNode { return <Thread {...p} /> }
/** Detail-pane content for chat items/artifacts: the conversation around a message. */
export function ConversationPanel(p: { caseId: string; itemId: number; artifactId?: number }): ReactNode { return <ConvPanel {...p} /> }
/** Badge for hash-set hits (known-bad = alert style, known-good = muted). */
export function HashBadge(p: { hits: { set_name: string; category: string }[] }): ReactNode { return <HashBadgeImpl {...p} /> }

// additional exports (helpers for other screens)
export { conversationHref } from './Conversations';
export { hashTone } from './HashBadge';
