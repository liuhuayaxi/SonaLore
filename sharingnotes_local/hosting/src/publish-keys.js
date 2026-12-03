const LAYOUT = Object.freeze({
  note: ['notes', 'json'],
  image: ['images', 'png'],
  page: ['pages', 'webp'],
  pdf: ['pdfs', 'pdf'],
  manifest: ['manifests', 'json'],
});
const HASH = /^[0-9a-f]{64}$/;

function validateHash(sha256) {
  if (typeof sha256 !== 'string' || sha256.length !== 64 || !HASH.test(sha256)) throw new TypeError('Invalid SHA-256');
}

export function blobKey(kind, sha256) {
  if (typeof kind !== 'string' || !Object.hasOwn(LAYOUT, kind)) throw new TypeError('Invalid blob kind');
  validateHash(sha256);
  const [prefix, extension] = LAYOUT[kind];
  return `${prefix}/sha256/${sha256}.${extension}`;
}

export function parseBlobKey(key) {
  if (typeof key !== 'string') throw new TypeError('Invalid blob key');
  for (const [kind, [prefix, extension]] of Object.entries(LAYOUT)) {
    const match = key.match(new RegExp(`^${prefix}/sha256/([0-9a-f]{64})\\.${extension}$`));
    if (match && match[0] === key) return {kind, sha256: match[1]};
  }
  throw new TypeError('Invalid blob key');
}

export function legacyPdfKey(sha256) {
  validateHash(sha256);
  return `pdf-${sha256}.pdf`;
}

export function parseLegacyPdfKey(key) {
  const match = typeof key === 'string' && key.match(/^pdf-([0-9a-f]{64})\.pdf$/);
  if (!match || match[0] !== key) throw new TypeError('Invalid legacy PDF key');
  return {kind: 'pdf', sha256: match[1]};
}
