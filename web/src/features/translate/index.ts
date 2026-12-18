// Offline machine translation UI (analyser/features/translations.py). Everything shown is labelled
// "Machine translation — not a certified translation".
export { TranslationPanel, AlignedView, BubbleTranslation, Disclaimer, LangBadge, useTranslateJob, useTranslationCapabilities } from './TranslationPanel';
export { TranslateConversationButton, TranslateResultsButton, TranslateTabIcon, translateMenuItem, useConversationTranslations } from './actions';
export { DISCLAIMER, trapi, langName } from './api';
export type { Translation, TrSegment, ItemTranslation, TrCapabilities, RunTranslation } from './api';
