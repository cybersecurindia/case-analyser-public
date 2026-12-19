/**
 * Arcanix MIRA UI v2 — design system entry point.
 *
 *   import { Card, StatNumber, ListRow } from '../ui';      // also loads fonts.css + tokens.css once
 *
 * Theme: document.documentElement.dataset.theme = 'light' | 'dark' (light is the default).
 * See ./README.md for the token reference and the migration guide.
 */
import './fonts.css';
import './tokens.css';

export { cx } from './lib/cx';
export { avatarSlot, initials } from './lib/avatar';
export { useControllable, useMeasure, useDismiss, usePrefersReducedMotion, rovingKeyDown } from './lib/hooks';
export { computePosition } from './lib/position';
export type { Placement } from './lib/position';
export type { Tone, StatusTone } from './lib/tones';
export { toneFill, toneStroke } from './lib/tones';

// layout & surfaces
export { Card } from './components/Card';
export type { CardProps, CardVariant } from './components/Card';

// numbers & data viz
export { StatNumber } from './components/StatNumber';
export type { StatNumberProps, StatDelta } from './components/StatNumber';
export { SegmentedPillBar } from './components/SegmentedPillBar';
export type { SegmentedPillBarProps, PillSegment, PillStyle } from './components/SegmentedPillBar';
export { ProgressLine, StripedProgress, RingProgress, HatchBarPair } from './components/Progress';
export type { ProgressLineProps, StripedProgressProps, RingProgressProps, HatchBarPairProps, HatchBarSide } from './components/Progress';
export { MiniBars } from './components/MiniBars';
export type { MiniBarsProps, MiniBar } from './components/MiniBars';
export { SegmentBars } from './components/SegmentBars';
export type { SegmentBarsProps, SegmentBarItem } from './components/SegmentBars';
export { LineChart } from './components/LineChart';
export type { LineChartProps, LineSeries } from './components/LineChart';

// labels & people
export { Badge } from './components/Badge';
export type { BadgeProps } from './components/Badge';
export { Chip } from './components/Chip';
export type { ChipProps } from './components/Chip';
export { Avatar, AvatarStack } from './components/Avatar';
export type { AvatarProps, AvatarStackProps, AvatarSize } from './components/Avatar';

// controls
export { Button } from './components/Button';
export type { ButtonProps } from './components/Button';
export { IconButton } from './components/IconButton';
export type { IconButtonProps, IconGlyph } from './components/IconButton';
export { PillTabs } from './components/PillTabs';
export type { PillTabsProps, PillTab } from './components/PillTabs';
export { PillSelect } from './components/PillSelect';
export type { PillSelectProps, PillSelectOption } from './components/PillSelect';
export { SearchField } from './components/SearchField';
export type { SearchFieldProps } from './components/SearchField';
export { Toggle, Switch } from './components/Toggle';
export type { ToggleProps } from './components/Toggle';
export { Checkbox } from './components/Checkbox';
export type { CheckboxProps } from './components/Checkbox';
export { Stepper } from './components/Stepper';
export type { StepperProps, StepperStep } from './components/Stepper';
export { PagerDots } from './components/PagerDots';
export { SignalBars } from './components/SignalBars';
export type { SignalBarsProps } from './components/SignalBars';
export type { PagerDotsProps } from './components/PagerDots';

// lists & navigation
export { ListRow, RowList } from './components/ListRow';
export type { ListRowProps, RowListProps, ListRowWarning } from './components/ListRow';
export { ChecklistItem } from './components/ChecklistItem';
export type { ChecklistItemProps } from './components/ChecklistItem';
export { TaskTree } from './components/TaskTree';
export type { TaskTreeProps, TaskGroup, TaskNode, TaskStatus } from './components/TaskTree';
export { WeekCalendar } from './components/WeekCalendar';
export type { WeekCalendarProps, CalendarDay, CalendarEvent } from './components/WeekCalendar';
export { NavTree } from './components/NavTree';
export type { NavTreeProps, NavItem, NavSection } from './components/NavTree';
export { IconRail } from './components/IconRail';
export type { IconRailProps, RailItem } from './components/IconRail';

// feedback & overlays
export { EmptyState, Skeleton, SkeletonGroup } from './components/Feedback';
export type { EmptyStateProps, SkeletonProps } from './components/Feedback';
export { Toast, ToastProvider, useToast } from './components/Toast';
export type { ToastProps, ToastOptions, ToastTone } from './components/Toast';
export { Popover } from './components/Popover';
export type { PopoverProps, PopoverAnchor } from './components/Popover';
export { Menu, MenuButton, ContextMenu } from './components/Menu';
export type { MenuProps, MenuItem, MenuEntry, MenuButtonProps, ContextMenuProps } from './components/Menu';
export { Dialog } from './components/Dialog';
export type { DialogProps } from './components/Dialog';
export { Tooltip } from './components/Tooltip';
export type { TooltipProps } from './components/Tooltip';

// brand
export { BrandTile, BRAND } from './brand/BrandTile';
export type { BrandApp } from './brand/BrandTile';
