// Findings (bookmarks), connections and the report builder — docs/FEATURES_B1.md §1, §2, §8.
// Exports and props below are the contract used by the Examiner shell and the Analyse detail pane; keep them.
//
// Wiring notes for the shell / Analyse:
//  * Routes: /cases/:caseId/findings → <FindingsPage/>, /connections → <ConnectionsPage/>, /reports → <ReportsPage/>.
//  * Ctrl+B: either add a menu item { shortcut: 'Ctrl+B', onClick: () => openBookmarkDialog(cid, target) } and mount
//    <BookmarkDialogHost/> once (e.g. in CaseLayout / ItemWindow), or call `const bm = useBookmarkShortcut(cid, target)`
//    in the component that knows the selection and render `{bm}`. Not both.
export type { BookmarkTarget } from './BookmarkDialog';
export { BookmarkButton, BookmarkDialog, BookmarkDialogHost, openBookmarkDialog, useBookmarkShortcut } from './BookmarkDialog';
/** Route /cases/:caseId/findings — findings board (folders, cards, linked data). */
export { FindingsPage } from './FindingsPage';
/** Route /cases/:caseId/connections — connections graph (?item=, ?entity=, ?identity=). */
export { ConnectionsPage } from './ConnectionsPage';
/** Route /cases/:caseId/reports — report builder + generated reports. */
export { ReportsPage } from './ReportsPage';
/** FindingBadge: marker for bookmarked items; ItemFindingsPanel: detail-pane tab content. */
export { FindingBadge, ItemFindingsPanel } from './ItemPanel';
export { coreApi, fk as findingsQueryKeys } from './api';
