// Cross-case intelligence + watch lists (analyser/features/intel.py, watchlists.py; store <data_dir>/intel.db).
// Routes: /cases/:caseId/intel, /cases/:caseId/watchlists. IntelSeenChip: "Seen in N other cases" on entity rows.
export { IntelPage } from './IntelPage';
export { WatchlistsPage } from './WatchlistsPage';
export { IntelSeenChip, useIntelSeen } from './parts';
export { intelApi, watchApi } from './api';
