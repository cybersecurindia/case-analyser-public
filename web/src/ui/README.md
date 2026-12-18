# Case Analyser UI v2 — design system (`web/src/ui`)

Implementation of `docs/DESIGN.md`: calm grey canvas, white cards with large radii and soft shadows, charcoal
emphasis cards, light display numbers, pills everywhere, lime/lavender accents. React 18 + TypeScript, no runtime
dependencies beyond React and `lucide-react`. Everything is presentational (props in, callbacks out) and works in
both themes.

```
web/src/ui/
  index.ts          public API (import from here; it also loads fonts.css + tokens.css)
  fonts.css         @font-face for the bundled Manrope + Inter variable fonts (offline, OFL)
  fonts/            woff2 files + OFL licence texts
  tokens.css        tokens (light default, dark), base styles, utilities
  components/       one .tsx + .css per component (class prefix `ui-`)
  lib/              cx, hooks (useControllable, useMeasure, useDismiss…), positioning, tones, avatar colours
  showcase/         dev-only showcase (3 reference boards + gallery)
```

Showcase: `cd web && npx vite --config vite.showcase.config.ts` → <http://localhost:5180/>
(`?theme=dark`, `#overview | #processing | #list | #gallery`, `&bare` hides the top bar).

## Using it

```tsx
import { Card, StatNumber, IconButton, ListRow, RowList, Badge } from '../ui'; // path relative to your file

<Card title="E-mails" action={<IconButton label="Open e-mails" />}>
  <StatNumber value="231" label="e-mails this week" labelPosition="right" />
</Card>
```

**CSS order.** Import the design system *once* near the entry point, **before** any screen CSS:

```ts
// examine/main.tsx, process/main.tsx
import '../ui';            // fonts.css → tokens.css → component CSS
import '../styles.css';    // legacy CSS (until removed); screen CSS after this
```

Each component imports its own CSS, so tree-shaken screens only ship what they use. Base element rules (`html`,
`body`, `h1–h4`, `mark`, `:focus-visible`) live in the `ui-base` cascade layer, so un-layered legacy CSS still wins
while a screen is half-migrated. Delete the legacy `body`/`:root` rules from `styles.css` when the last screen moves.

Wrap the app root with `ToastProvider` once and wrap scrolling regions with the `ui-app` (or `ui-scroll`) class to get
the v2 scrollbars.

## Theme

```ts
document.documentElement.dataset.theme = 'dark';   // or 'light' (default)
```

Everything is driven by CSS custom properties; no component reads the theme in JS. Dark *cards* (`Card variant="dark"`,
`IconRail`, `Toast`) add the `ui-surface-dark` class, which re-maps `--ink*`, `--line`, `--fill*` locally — so any
component placed inside a dark card renders "on dark" automatically. Use `className="ui-surface-dark"` on your own dark
panels to get the same behaviour.

> Note: the legacy app defaults to **dark** (`useLocalStorage('ca.theme.v', 'dark')` in `src/lib/hooks.ts`,
> `process/App.tsx`). DESIGN.md makes **light** the default — flip those defaults when you migrate the shell.

## Density

```ts
import { setDensity } from '../lib/density';   // 'compact' (default) | 'comfortable', persisted in localStorage `ca.density`
```

`<html data-density>` switches every size token (type, spacing, radii, control and row heights). **Compact is the
default**; comfortable is the original airy reference look. Size tokens live in the "Density scale" block of
`tokens.css`. Screen CSS with literal pixel sizes multiplies them by the density factors so the switch re-flows
everything — write `calc(24px * var(--dz-s2))`, not `24px`:

| Factor | Applies to (comfortable px) | Compact |
|---|---|---|
| `--dz-t0` / `-t1` / `-t2` / `-t3` / `-t4` | font sizes 13.5 / 14–15 / 16–21 / 22–35 / 36+ | 0.963 / 0.93 / 0.87 / 0.8 / 0.68 |
| `--dz-s1` / `-s2` | padding, margin, gap 10–15 / 16+ | 0.85 / 0.72 |
| `--dz-h` | control heights and circle sizes 26–64 | 0.84 |
| `--dz-r` | literal radii ≥ 14 | 0.72 |

Sizes below 13px type / 10px space are never scaled. JS-sized visuals (chart heights, rings) use
`densityScale()` / `useDensity()` from `lib/density`. Compact-only layout changes are scoped with
`:root:not([data-density='comfortable'])`. Values in the table below are compact (comfortable).

## Tokens (cheat sheet)

| Group | Tokens |
|---|---|
| Surfaces | `--canvas` app bg · `--canvas-2` inner frame · `--card` · `--card-nested` (card in card) · `--card-dark` · `--card-dark-2` · `--fill` / `--fill-2` (soft grey fills, hover) · `--overlay` |
| Text | `--ink` (primary) · `--ink-2` (secondary; AA on all surfaces) · `--ink-3` (placeholder/decorative only — fails AA for small text) · `--on-dark*` |
| Lines | `--line` hairline · `--line-strong` dashed rules, outlines |
| Accents | `--lime` `--lavender` `--orange` `--red` `--cyan`, each with `-ink` (text *on* the fill), `-soft` (tinted bg), `-text` (coloured text on light surfaces). `--lavender-strong` for chart strokes/selection. `--note*` warm note card |
| Actions | `--btn-primary` / `--btn-primary-ink` (charcoal in light, near-white in dark) · `--focus` (focus rings) · `--contrast` ("dark" data tone) |
| Data | `--series-1…8` categorical order · `--heat-0…5` lavender ramp (light: text `--ink` on 0–2, `#fff` on 3–5; dark: `--ink` on 0–3, `--canvas` on 4–5) · `--hl` / `--hl-ink` search-hit `<mark>` |
| Hatching | `--hatch-a/b` (spec formula `--hatch`), `--hatch-line` (thin-line pills), `--stripe-lime-a/b`, `--stripe-cyan-a/b`. Utilities `.ui-hatch`, `.ui-hatch-fine`, `.ui-hatch-lime`, `.ui-hatch-cyan` |
| Shape | `--r-card` 20 (28) · `--r-inner` 14 (20) · `--r-sm` 10 (12) · `--r-xs` 6 · `--r-pill` — compact (comfortable) |
| Elevation | `--shadow-card` · `--shadow-raised` (small tiles) · `--shadow-float` (floating cards, selected rows) · `--shadow-pop` (menus) |
| Space | `--sp-1…12` (4px base) · `--card-pad` 18 (26) · `--card-pad-sm` 14 (18) · `--card-pad-lg` 22 (32) · `--card-gap` 12 (18) · `--grid-gap` 12 (18) · `--page-pad` 16 (28) |
| Controls | `--btn-h` 32 (40) · `--ctl-h` 30 (36) · `--ctl-h-sm` 26 (30) · `--ctl-h-lg` 38 (48) · `--row-pad-y/x` 12/16 (18/22) · `--row-pad-y/x-dense` 7/12 (11/16) · `--rail-w-ui` 64 (88) |
| Type | `--font-display` (Manrope) · `--font-ui` (Inter) · `--font-mono`; sizes `--fs-display-xl` 38 (56) · `-l` 28 (40) · `-m` 23 (30) · `--fs-hero` 54 (80) · `--fs-title` 18 (22) · `--fs-body` 13 (14) · `--fs-small` 12 (12.5) · `--fs-micro` 10.5 (11) |
| Motion | `--ease`, `--ease-out`, `--dur-1/2/3` (all 0 under `prefers-reduced-motion`) |
| Layers | `--z-popover` < `--z-dialog` < `--z-toast` < `--z-tooltip` |

Utilities: `.ui-display-xl/-l/-m`, `.ui-title`, `.ui-small`, `.ui-micro` (11px uppercase +0.06em), `.ui-muted`,
`.ui-faint`, `.ui-tnum` (tabular numerals), `.ui-mono`, `.ui-ellipsis`, `.ui-sr-only`, `.ui-dots` (ref2 dotted canvas),
`.ui-dashed-rule`, `.ui-dotted-rule`, `.ui-mark`, `.ui-scroll`.

Font stacks fall back to `Nirmala UI` (Windows) and `Noto Sans Devanagari` for Devanagari text in evidence data.

## Components

| Component | Use for | Notes |
|---|---|---|
| `Card` | every panel | `variant`: default · dark · floating · nested · raised · note; slots `eyebrow`, `title`, `subtitle`, `action`, `footer`; `stacked` (peeking card behind), `interactive` |
| `StatNumber` | hero numbers | `size` hero/xl/l/m/s, `unit`, `label` (+`labelPosition`), `delta {value, tone, caption}`, `icon`, `sparkline` |
| `SegmentedPillBar` | status distribution (OK / Encrypted / Damaged / Unsupported) | segment `style` solid·white·hatch·outline·lime·lavender·dot; `labelStyle` text·tick; clickable → filter |
| `ProgressLine` · `StripedProgress` · `RingProgress` · `HatchBarPair` | progress | all `role="progressbar"`/`img` with values; `StripedProgress` without `value` = indeterminate |
| `MiniBars` | per-day counts | `state` normal·highlight (lavender + chip)·ghost (hatched, no data); `reference` dashed line |
| `SegmentBars` | per-custodian stacks on dark cards | `tone: 'muted'` for the tail, avatars under columns |
| `LineChart` | timelines | smooth (monotone) or linear, hover cursor + tooltip, legend chips toggle series, pill x-axis (`selectedIndex`/`onSelect`), `goal`, `endLabel`, ←/→ keyboard, hidden data table for screen readers |
| `Badge` | status (OK, ENCRYPTED…) | tone success·warn·alert·info·lavender·neutral·dark; variant solid·soft·outline |
| `Chip` | values, time chips, filter chips | `onRemove` (×), `onClick` + `selected` (toggle), `dot` |
| `Avatar` · `AvatarStack` | people/entities | deterministic soft colour + initials; photo via `src` |
| `Button` · `IconButton` | actions | IconButton `glyph` arrow(↗)·prev·next·more·close·…; `label` is required (aria-label) |
| `PillTabs` · `PillSelect` | tabs, period selects | tablist with roving focus; select = listbox popover with keyboard + typeahead |
| `SearchField` | search | pill / soft / filled; `shortcut` hint; Esc clears |
| `Toggle` (`Switch`) · `Checkbox` | settings | `role="switch"`; checkbox square (ref2) or circle |
| `Stepper` | processor wizard | done (lime ✓) / current (charcoal) / upcoming (outline) |
| `ListRow` + `RowList` | result lists (ref3) | title + badge + `adornment` + right `metrics`, `secondary`, `tertiary`, `status`, `warning` strip, `selected` lifts; `RowList` = listbox with ↑/↓ |
| `ChecklistItem` | insights / follow-ups | `done` = strikethrough + lime check; `role="checkbox"` |
| `TaskTree` | phases | `mode="checkbox"` (ref2) or `"status"` (done/active/pending/error) |
| `WeekCalendar` | activity week | events as pills centred on day lines |
| `NavTree` | sidebar tree (ref3) | sections, counts, connector lines, collapsible; full ARIA tree keyboard model |
| `IconRail` | examiner rail (ref1) | active white circle, red count dots, tooltips |
| `SignalBars` | relevance/strength | 4 rising bars |
| `PagerDots` | carousel pages | |
| `EmptyState` · `Skeleton` · `SkeletonGroup` | empty/loading | |
| `ToastProvider` + `useToast()` · `Toast` | notifications | `show({title, description, tone, action, duration})` |
| `Menu` · `MenuButton` · `ContextMenu` | menus | arrows/Home/End/typeahead/Esc; ContextMenu also opens on Shift+F10 / Menu key |
| `Dialog` | modals | focus trap, Esc, scroll lock, focus restore |
| `Tooltip` · `Popover` | hints / custom floating UI | portal-rendered, flip + clamp to viewport |

## Migration guide for screen agents

### Variables (`src/styles.css` → v2 tokens)

| Legacy | v2 | Note |
|---|---|---|
| `--bg` | `--canvas` | |
| `--bg-2` | `--canvas-2` (frames, sidebars) or `--card-nested` | |
| `--panel` | `--card` | |
| `--panel-2` | `--card-nested` | |
| `--raised` | `--card` + `--shadow-raised` / `--shadow-pop` | elevation now comes from shadow, not colour |
| `--hover` | `--fill` | |
| `--sel` / `--sel-strong` | `--fill` (nav/rows) or `--lavender-soft` + `--lavender-strong` outline | selected list rows: use `ListRow selected` (elevated card) |
| `--border` / `--border-2` | `--line` / `--line-strong` | prefer no border + shadow on cards |
| `--grid` | `--line` (dashed) | |
| `--text` / `--text-2` / `--text-3` | `--ink` / `--ink-2` / `--ink-3` | use `--ink-2` for any readable small text |
| `--accent`, `--accent-2`, `--accent-ink` | `--btn-primary`, `--btn-primary-ink` (actions); `--lavender-strong` (selection, links); `--focus` (rings); `--lavender-text` (link text) | there is no blue in v2 |
| `--good` / `--warn` / `--bad` / `--info` | `--lime` / `--orange` / `--red` / `--cyan` (fills) and `-text` variants for coloured text | |
| `--mark-bg` / `--mark-fg` | `--hl` / `--hl-ink` (or `.ui-mark`) | |
| `--shadow` | `--shadow-pop` (popovers) / `--shadow-card` | |
| `--s1…--s8` | `--series-1…--series-8` | |
| `--seq-0…--seq-5` | `--heat-0…--heat-5` | |

### Classes → components

| Legacy | v2 |
|---|---|
| `.card`, `.card-h`, `.card-b` | `<Card title action footer>` |
| `.tile` / `.tiles` | `<Card><StatNumber/></Card>` in a CSS grid with `gap: var(--grid-gap)` |
| `.btn`, `.btn.primary`, `.btn.ghost`, `.btn.icon` | `<Button variant>`, `<IconButton label glyph|icon>` |
| `.input`, `.global-search` | `<SearchField>` (other inputs: style with `--card`, `--line`, `--r-sm`) |
| `.badge.good/warn/bad/info`, `.tagchip` | `<Badge tone="success|warn|alert|info">`, `<Chip>` |
| `.progress`, `.progress.indet`, `.jobpill` | `<ProgressLine>`, `<StripedProgress>` (no value = indeterminate) |
| `.barlist` | `<MiniBars>` (time), `<ProgressLine>` rows (categories), `<HatchBarPair>` (two-way split) |
| `.insight.alert/warn/info` | `<Card variant="dark">` with `<ChecklistItem>` rows + "n/m" counter |
| `.tbl` result tables | `<RowList><ListRow …/></RowList>` (keep a dense table only for hex/metadata grids) |
| `.sidenav`, `.cat-tree` | `<IconRail>` (Examiner) or `<NavTree>` (Processor / category trees) |
| `.toast`, `.toasts` | `ToastProvider` + `useToast()` |
| `.modal-*` | `<Dialog>` |
| `.popover`, `.menu`, `components/Menu.tsx` | `<Menu>`, `<MenuButton>`, `<ContextMenu>`, `<Popover>` |
| `.empty`, `.skeleton` | `<EmptyState>`, `<Skeleton>` |
| `.chart-tip`, `.legend` | built into `<LineChart>`; for custom charts reuse `Tooltip`/`Chip dot` |
| `.section-title` | `.ui-micro .ui-muted` |
| `.page-h h1` | `.ui-display-l` (screen titles) / `.ui-display-xl` (case overview hero) |

### Checklist per screen
1. Replace legacy components with the table above; keep data wiring untouched (all v2 components are controlled).
2. Remove hard-coded colours; only use tokens. Numbers get `.ui-tnum`.
3. Page background `--canvas`, content in cards with `gap: var(--grid-gap)`; padding 24–28px.
4. Check both themes and keyboard flow (Tab, arrows in lists/trees/tabs, Esc closes overlays).
