const OFFSET_MS = 8 * 3600000;
export const STUDY_DETAIL_DAYS = 180;

export function dateKey(timestamp) {
  return new Date(timestamp + OFFSET_MS).toISOString().slice(0, 10);
}
