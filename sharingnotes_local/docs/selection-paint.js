// A single rectangle per visual line, not one per font run. KaTeX is atomic:
// its hidden MathML and layout struts must never affect selection geometry.
export function lineRects(rects) {
  const lines = [];
  for (const rect of rects.filter(r => r.width > 0 && r.height > 0).sort((a, b) => a.top - b.top || a.left - b.left)) {
    const center = (rect.top + rect.bottom) / 2;
    const line = lines.find(l => Math.abs((l.top + l.bottom) / 2 - center) < Math.max(l.bottom - l.top, rect.height) * .6);
    if (line) {
      line.left = Math.min(line.left, rect.left); line.right = Math.max(line.right, rect.right);
      line.top = Math.min(line.top, rect.top); line.bottom = Math.max(line.bottom, rect.bottom);
    } else lines.push({ left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom });
  }
  return lines.map(l => ({ ...l, width: l.right - l.left, height: l.bottom - l.top }));
}
export function selectionRects(root, range) {
  if (!range || !range.startContainer.isConnected || !range.endContainer.isConnected) return [];
  const rects = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!node.textContent.trim() || node.parentElement.closest('.katex,[data-annot-ui]') || !range.intersectsNode(node)) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  while (walker.nextNode()) {
    const node = walker.currentNode, part = document.createRange();
    part.selectNodeContents(node);
    if (node === range.startContainer) part.setStart(node, range.startOffset);
    if (node === range.endContainer) part.setEnd(node, range.endOffset);
    rects.push(...part.getClientRects());
  }
  for (const formula of root.querySelectorAll('.katex')) {
    if (range.intersectsNode(formula)) rects.push(formula.getBoundingClientRect());
  }
  return lineRects(rects);
}
