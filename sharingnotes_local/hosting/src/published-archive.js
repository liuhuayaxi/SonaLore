export const ARCHIVE_SOURCE = 'd1-archive';
export const PUBLISHED_SOURCE = 'd1';

export function archivePath(path) {
  if (typeof path !== 'string') return null;
  const note = /^notes\/([a-f0-9]{20})-([a-f0-9]{12})\.json$/.exec(path);
  if (note) return {kind:'note',noteId:note[1],versionPrefix:note[2]};
  if (/^notes\/[^/\\\x00-\x1f\x7f]+\.json$/.test(path)) return {kind:'note'};
  const image = /^images\/([a-f0-9]{64})\.png$/.exec(path);
  if (image) return {kind:'image',sha256:image[1]};
  if (/^pages\/[a-f0-9]{64}\/manifest\.json$/.test(path)) return {kind:'manifest'};
  if (/^pages\/[a-f0-9]{64}\/t?[1-9]\d{0,4}\.webp$/.test(path)) return {kind:'page'};
  return null;
}
