// STUB — replaced by the conversations/hash-sets UI agent. Exports and props are the contract; keep them.
import type { ReactNode } from 'react'

/** Route /cases/:caseId/conversations and /cases/:caseId/conversations/:key — chat bubble view (?around=artifactId). */
export function ConversationsPage(): ReactNode { return <div>Conversations</div> }
/** Route /cases/:caseId/hashsets — hash-set library, matching and hits. */
export function HashSetsPage(): ReactNode { return <div>Hash sets</div> }
/** Route /cases/:caseId/automation — automation rules and runs. */
export function AutomationPage(): ReactNode { return <div>Automation</div> }
/** Route /cases/:caseId/search-terms — search term report. */
export function SearchTermReportPage(): ReactNode { return <div>Search term report</div> }
/** Route /cases/:caseId/locations — locations list. */
export function LocationsPage(): ReactNode { return <div>Locations</div> }
/** Detail-pane tab content for an e-mail: its thread (reply tree, inclusive markers). */
export function ThreadPanel(_p: { caseId: string; itemId: number }): ReactNode { return null }
/** Detail-pane content for chat items/artifacts: the conversation around a message. */
export function ConversationPanel(_p: { caseId: string; itemId: number; artifactId?: number }): ReactNode { return null }
/** Badge for hash-set hits (known-bad = alert style, known-good = muted). */
export function HashBadge(_p: { hits: { set_name: string; category: string }[] }): ReactNode { return null }
