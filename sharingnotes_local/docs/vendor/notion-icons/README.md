# Notion interface icons

Original SVG geometry captured from the user's authorized Notion web interface
at https://app.notion.com/ on 2026-11-17. `originals.json` retains the original
SVG markup and icon names. It contains no workspace or account content.

`scripts/vendor_notion_icons.py` produces standalone SVGs and `sprite.svg`.
Path coordinates and fill rules are unchanged. Notion's runtime classes and
color variables are replaced by `currentColor` so the icons follow this site's
light, sepia and dark themes. No remote requests to Notion are needed at runtime.

`theme-light` (Notion `sun`) and `theme-dark` (Notion `moon`) come from the same
interface icon family, read from Notion's public web-app icon bundle on
2026-11-17, because Notion's interface has no visible light/dark toggle to
capture. The colour-scheme button shows the sun on 白纸／暖纸 and the moon on 纯黑.
Navigation icons `home`, `history` (`clockArrowBack`), `ai` (`sparkleMagnifyingGlass`),
`reading` (`eyeglasses`) and `chevron-right` (`arrowChevronSingleRight`) come from
the same bundle and family.
