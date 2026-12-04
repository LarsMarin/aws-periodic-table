# Legend as category filter (shareable via URL)

## Intent

Users want to focus the periodic table on one or more categories by clicking the legend, and share that view as a link (chats, presentations).

## Goals

- Click a legend entry: toggles that category; multi-select; "Show all" resets.
- Works together with "Show ESC Only" on the global tabs without either filter undoing the other.
- State lives in the URL fragment: `index_directory.html#cat=Compute,Storage&esc=1`. Opening such a link restores the view; back/forward and hand-edited fragments work.
- Selection survives switching tabs (categories are canonical and identical across tabs).

## Non-goals

Search box, prefix filter, hiding tiles (tiles are dimmed, the grid never reflows).

## Approach

Fragment, not query string: a query string would reach the server, split the CloudFront cache per combination and miss the service worker cache. Only one sensible approach, so no alternatives were weighed further.

## Design

- Legend entries become `<button type="button" aria-pressed data-cat="{{class}}">`; tiles get `data-cat="{{category}}"`.
- One `applyFilters()` evaluates both filters: a tile is visible when its category is selected (or none is) and it passes the ESC filter (or that is off). Hidden tiles: opacity 0.15, not clickable. The ESC toggle calls the same function.
- Every change writes the fragment with `history.replaceState` (no history spam) and updates the tab links' fragments. The fragment is read on `DOMContentLoaded` and `hashchange`.
- `esc=1` applies only where the toggle exists (global tabs).
- Security: fragment values are only compared against the legend's existing `data-cat` values; never used in selectors or HTML. Unknown values are dropped.

## Small screens (< 1024 px)

The in-grid legend has only two grid rows of room there and overflowed onto the tiles (pre-existing), with 12 px tap targets. Below 1024 px it is hidden and a chip bar (`.LegendBar`, same buttons, min 32 px tall, sticky on horizontal scroll) sits above the grid, as a native `<details>` collapsed by default; its summary shows the number of selected categories. Both legends share state; reset buttons are addressed by class.

## Verification

Template test for the buttons and `data-cat`; headless browser check: select, check URL, reload link, check state, combine with ESC toggle.
