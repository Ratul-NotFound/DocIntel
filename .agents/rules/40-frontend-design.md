# Frontend and design rules

Design direction: "calm operations dashboard", in the spirit of Linear and Stripe. Clean, dense where useful, nothing decorative.

Visual system
- Font: Inter (UI), JetBrains Mono (extracted values, IDs).
- Palette: slate neutrals, one accent (indigo-600). Semantic colors only for state: green = approved/valid, amber = needs review/warning, red = failed/error, blue = processing.
- Spacing: 4/8 px grid. Radius 8 px for cards, 6 px for inputs. 1 px borders, minimal shadows.
- Light and dark mode via CSS variables (respect `prefers-color-scheme`).
- Never use color as the only signal; pair it with an icon and a text label.

Screens
1. Upload: drag-and-drop multi-file zone, per-file type and size validation, queue list with live progress bars (poll or SSE), cancel, retry.
2. Documents list: table with filters (status, type, date, supplier, needs-review), sortable columns, pagination, status badges, bulk reprocess for failed items.
3. Document detail (the key screen): split view. Left: page viewer (PDF/image) with selectable pages. Right: extracted fields as an editable form with confidence indicators, source snippet on hover/click, validation issues panel grouped by severity, line-items table, history tab (processing events and corrections). Save writes a correction (who, field, old, new, time).
4. Search: single search box with a toggle for Keyword vs Semantic, filters, result cards with highlighted snippets and score.
5. Review queue: only `needs_review`, keyboard-friendly (next/prev, approve, reject).

Quality bar
- Loading, empty, error and success states for every view. Skeletons instead of spinners for lists.
- Accessible: labels on all inputs, focus rings, keyboard navigation, WCAG AA contrast, aria-live for progress updates.
- Responsive down to tablet width; desktop is the priority.
- Types generated from the OpenAPI schema; no `any`.
- All API calls through one typed client; errors displayed from the error envelope.
- Do not build marketing pages, animations, or extra theming.
