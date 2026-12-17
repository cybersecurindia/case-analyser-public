// STUB — replaced by the findings/reports UI agent. Exports and props are the contract; keep them.
import type { ReactNode } from 'react'

export type BookmarkTarget =
  | { kind: 'item'; item_id: number }
  | { kind: 'artifact'; artifact_id: number }
  | { kind: 'entity'; entity_id: number }
  | { kind: 'excerpt'; item_id: number; excerpt: { type: 'text'; start: number; end: number } | { type: 'chat'; artifact_ids: number[] } | { type: 'hex'; offset: number; length: number } }

/** Route /cases/:caseId/findings — findings board (folders, cards, linked data). */
export function FindingsPage(): ReactNode { return <div>Findings</div> }
/** Route /cases/:caseId/connections — connections graph (?item=, ?entity=, ?identity=). */
export function ConnectionsPage(): ReactNode { return <div>Connections</div> }
/** Route /cases/:caseId/reports — report builder + generated reports. */
export function ReportsPage(): ReactNode { return <div>Reports</div> }
/** Button that opens the "Add to findings" dialog for a target (item, artifact, entity or excerpt). */
export function BookmarkButton(_p: { caseId: string; target: BookmarkTarget; defaultTitle?: string; compact?: boolean }): ReactNode { return null }
/** Small marker shown in result rows / detail header when an item is bookmarked (count > 0). */
export function FindingBadge(_p: { count: number }): ReactNode { return null }
/** Detail-pane tab content: findings that include this item + its linked data / connections summary. */
export function ItemFindingsPanel(_p: { caseId: string; itemId: number }): ReactNode { return null }
