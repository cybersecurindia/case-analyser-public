# Case Analyser — design language (v2)

Inspired by three reference shots (kept outside the repo — copyrighted third-party designs; agents find them at
`/tmp/claude-0/s/310654599290/scratchpad/design-refs/`): **ref1** soft dashboard cards, **ref2** widget grid,
**ref3** clean sidebar + list rows. We borrow the *language*, not the content: calm, airy, premium, data-forward.

## Principles
1. **Calm canvas, floating cards.** Light grey canvas, white cards with large radius and soft shadow; a few
   charcoal "dark cards" for emphasis (attention lists, key metric). Generous padding, few borders.
2. **Numbers are the hero.** Key figures in a large, light-weight display font (`70.4`, `146`, `36h 15m`);
   labels small and muted beside or above.
3. **Pills everywhere.** Progress, distribution, status, filters, tabs and chips are pill-shaped.
   Distributions use the *4-pill segmented bar* (ref1 "On track / Behind / Off track / Paused"):
   solid-dark, white, hatched, outlined — each pill width proportional, label above, % inside.
4. **Two accents, used sparingly.** Lime green = positive/active/done; lavender = selection/highlight/secondary.
   Orange = warning, red = alert. Everything else greyscale.
5. **Lists like ref3.** Bold primary id/name + small uppercase status badge + right-aligned metrics on the first
   line, muted secondary line(s) below; hairline separators; the selected row lifts into an elevated card;
   problem rows get a ⚠ footer strip ("ENCRYPTED · EXTENSION MISMATCH").
6. **Quiet chrome.** Icon rail or clean nav tree with connector lines (ref3); small uppercase section labels;
   circular icon buttons (↗, ‹ ›, ⋯); no heavy toolbars.
7. **Both themes.** Light is the default (matches refs); dark theme keeps the same structure (canvas #0F1115,
   cards #171A21, dark-cards invert to #23262F with lime/lavender accents). Contrast WCAG AA for text.

## Tokens (CSS custom properties, `web/src/ui/tokens.css`)
| Token | Light | Dark | Use |
|---|---|---|---|
| `--canvas` | `#ECEEF2` | `#0F1115` | app background |
| `--card` | `#FFFFFF` (or `#F6F7F9` for nested) | `#171A21` | cards |
| `--card-dark` | `#383842` | `#23262F` | emphasis cards, sidebar rail |
| `--ink` / `--ink-2` / `--ink-3` | `#16161D` / `#5B5E6B` / `#9A9DA8` | `#F2F3F5` / `#B4B8C3` / `#7C808C` | text levels |
| `--line` | `#E4E6EB` | `#262A33` | hairlines, dotted grid |
| `--lime` | `#3FD95A` (text on it `#0E2A12`) | `#57E36F` | positive, active, done |
| `--lavender` | `#B6A4F6` (chip bg `#ECE7FF`) | `#9C88F0` | highlight, selection |
| `--orange` | `#F08A1C` | `#FF9D3A` | warning |
| `--red` | `#E5484D` | `#FF6369` | alert |
| `--cyan` | `#20C1E8` | `#3AD0F2` | info series (ref2) |
| radii | card 28px, inner 20px, pill 999px, small 12px | same | |
| shadow | `0 1px 2px rgb(16 18 27/4%), 0 12px 32px rgb(16 18 27/8%)`; floating `0 24px 60px rgb(16 18 27/14%)` | darker | |
| spacing | 4px base; card padding 24–28px; grid gap 16–20px | | |
| hatch | `repeating-linear-gradient(135deg, var(--hatch-a) 0 6px, var(--hatch-b) 6px 12px)` | | hatched pills/bars |

**Type:** self-hosted variable fonts bundled offline (no CDN — police networks may be offline):
display = **Manrope** (weights 200–300 for big numbers/titles), UI = **Inter** (400/500/600). Scale:
display-xl 56/1.05 light, display-l 40 light, title 22 medium, body 14, small 12.5, micro 11 uppercase +0.06em
tracking. Tabular numerals for metrics (`font-variant-numeric: tabular-nums`).

## Component catalogue (`web/src/ui/`, React + TS, no new runtime deps)
`Card` (variants: default, dark, floating, nested; slots: title, subtitle, action (↗ circle button), footer) ·
`StatNumber` (value, unit, label, delta ±, sparkline?) · `SegmentedPillBar` (segments: {label, value, style:
solid|white|hatch|outline|lime|lavender}) · `ProgressLine` (thin, colour, label + "18 / 24") · `StripedProgress`
(ref2 82%) · `RingProgress` (ref1 calories) · `MiniBars` (ref1 training: dark bars + highlighted lavender bar
with value chip, dotted baseline, day labels) · `SegmentBars` (ref2 dark card stacked dashes per person, avatar
under each) · `LineChart` (ref2 working-time: smooth lines, hover marker, pill x-axis selectors) ·
`HatchBarPair` (ref2 active vs pause) · `Badge` (uppercase status pill: success/warn/alert/neutral/info) · `Chip`
(lavender value chip, removable filter chip) · `Avatar` / `AvatarStack` (initials with deterministic soft colour
when no photo) · `IconButton` (circle; ↗ ‹ › ⋯) · `PillTabs` / `PillSelect` ("Weekly ▾") · `ListRow` (ref3
anatomy incl. selected-elevated + warning footer) · `ChecklistItem` (ref1 follow-ups: avatar, title, time,
check circle; done = strikethrough + lime check) · `TaskTree` (ref2 tasks with connector lines + durations) ·
`WeekCalendar` (ref1 week view with event pills) · `NavTree` (ref3 sidebar tree with connector lines, section
labels, icons) · `IconRail` (ref1 dark rail with active white circle + red count dots) · `SearchField` (pill) ·
`EmptyState`, `Skeleton`, `Toast`, `Menu`/`ContextMenu`, `Dialog`, `Tooltip`.

## Screen mapping
| Screen | Pattern |
|---|---|
| Examiner **Overview** | ref1: big light title "Operation Silver Harbour" + subtitle; *SegmentedPillBar* of processing status (OK / Encrypted / Damaged / Unsupported); big *StatNumber*s (items, e-mails, entities, duplicates) with ↗ to drill in; category breakdown as *MiniBars*/hatched bars; **Insights as a dark Follow-ups card** with *ChecklistItem*s (mark as reviewed → persisted per case in localStorage) and "2/6" counter; custodians *AvatarStack*; activity *WeekCalendar*/timeline strip; floating "This case" card with *ProgressLine*s (keyword hits, tagged, reviewed). |
| Examiner **Analyse / File tree / Entities / Artifacts / Keywords lists** | ref3: *NavTree* left (category tree with connector lines + counts), *ListRow* results (bold name + category Badge + size/date right, path + snippet below, ⚠ footer for encrypted/mismatch/corrupt), selected row elevated; detail pane as floating card with pill tabs. |
| Examiner **Communications / Timeline** | ref2: *LineChart* with pill day/period selectors; strongest links as *ListRow*s with *AvatarStack*; graph canvas inside a large card. |
| Examiner **Keywords** | ref2: big numbers, *StripedProgress* per term, matrix cells as rounded tiles (lavender intensity). |
| Processor **Start / Wizard** | ref1 cards; stepper as pill steps; evidence sources as *ListRow*s with pre-scan metrics; options as cards with toggles. |
| Processor **Dashboard** | ref2: overall *StripedProgress* (82%), *HatchBarPair* (processed vs remaining / ok vs problem), dark card *SegmentBars* per evidence/custodian, *TaskTree* of phases (Scan ✓ 2h 15m, Process …, Finalise …) with durations, items/sec *StatNumber*, log as quiet mono card, errors as warning *ListRow*s. |
| App chrome | Examiner: ref1 dark *IconRail* + top bar (case title, pill *SearchField*, theme toggle, examiner avatar); Processor: ref3 white *NavTree* sidebar. Status bar slim and muted. |

## Density
Two densities, switched with `<html data-density>` (Examiner: Options / View ▸ Density; Processor: top bar; persisted
as `ca.density`, shared by both apps). **Compact is the default** — body 13px, display sizes about a third smaller,
card padding 18, grid gap 12, card radius 20, 30–32px controls, two-line result rows — so the Overview board, the
Processor dashboard and at least nine Analyse rows fit a 1366x768 laptop without scrolling. **Comfortable** is the
original airy reference look. Zoom (Ctrl+Plus / Ctrl+Minus) is independent and multiplies either density. Below
1500px wide the navigation and detail columns narrow before the result list does. See `web/src/ui/README.md`.
