// The read path's queries against the published-notes tables (analytics/migrations/0020_published_notes.sql).
const VISIBLE="state='visible'";
export const SQL={
 state:"SELECT published_at,generation FROM publish_state WHERE id=1",
 courses:"SELECT name FROM published_courses ORDER BY position,name",
 catalogNotes:`SELECT id,version,note_sha256,course,title,chapter,chapters_json,date,abstract,word_count,image_count,source_count,lesson_at,file FROM published_notes WHERE ${VISIBLE} ORDER BY date DESC,title DESC`,
 noteById:`SELECT id,version,note_sha256 FROM published_notes WHERE id=? AND ${VISIBLE}`,
 materials:"SELECT m.id,m.course,m.title,m.kind,m.pages,m.updated_at,m.pdf_sha256,m.bytes,m.url,m.source_pages,m.pending,m.extra_json,EXISTS(SELECT 1 FROM page_sets s WHERE s.pdf_sha256=m.pdf_sha256) AS has_pages FROM materials m LEFT JOIN published_courses c ON c.name=m.course ORDER BY c.position IS NULL,c.position,m.course,m.title,m.id",
 materialCourses:"SELECT DISTINCT m.course FROM materials m LEFT JOIN published_courses c ON c.name=m.course ORDER BY c.position IS NULL,c.position,m.course",
 materialHashes:"SELECT id,pdf_sha256 FROM materials",
 noteMaterials:`SELECT n.id AS note_id,l.material_id FROM published_notes n LEFT JOIN note_materials l ON l.note_id=n.id WHERE n.${VISIBLE} ORDER BY n.date DESC,n.title DESC,l.position`,
 manifestNotes:`SELECT n.id,n.file,n.note_sha256 AS sha256,b.size AS bytes FROM published_notes n LEFT JOIN publish_blobs b ON b.kind='note' AND b.sha256=n.note_sha256 WHERE n.${VISIBLE} ORDER BY n.date DESC,n.title DESC`,
 manifestImages:`SELECT DISTINCT r.sha256,b.size AS bytes FROM note_blob_refs r JOIN published_notes n ON n.id=r.note_id AND n.${VISIBLE} JOIN publish_blobs b ON b.kind='image' AND b.sha256=r.sha256 WHERE r.kind='image' ORDER BY r.sha256`,
 pageLinks:`SELECT p.note_id,p.payload_json FROM note_page_links p JOIN published_notes n ON n.id=p.note_id AND n.${VISIBLE} AND n.version=p.version ORDER BY p.note_id`,
 image:`SELECT 1 AS ok FROM note_blob_refs r JOIN published_notes n ON n.id=r.note_id AND n.${VISIBLE} WHERE r.kind='image' AND r.sha256=? LIMIT 1`,
 archive:`SELECT a.sha256 FROM published_archive a
   WHERE a.path=? AND NOT EXISTS (SELECT 1 FROM published_notes n WHERE n.id=a.note_id AND n.state='deleted')`,
 pageSet:"SELECT manifest_sha256 FROM page_sets WHERE pdf_sha256=?",
 pageFile:"SELECT full_sha256,thumb_sha256 FROM page_files WHERE pdf_sha256=? AND page=?",
};
