export function homeworkUrl(course, assignment = '', questionId = '', section = 'homework') {
  const params = new URLSearchParams();
  if (course) params.set('course', course);
  params.set('view', section);
  if (assignment) params.set('assignment', assignment);
  return '/?' + params + (questionId ? '#' + homeworkAnchor(questionId) : '');
}

export const homeworkAnchor = questionId => 'question-' + questionId;

/** The page of an exam paper that a question comes from, in the viewer. */
export function paperUrl({sha256, file, page, printedPage}) {
  const params = new URLSearchParams({paper:sha256, page:String(page)});
  // Printed page numbers differ where a file holds several papers.
  if (printedPage) params.set('label', String(printedPage));
  // Names the picture, so that it can be asked for before anything is loaded.
  const scan = /^([a-f0-9]{32})\.pdf$/.exec(file || '');
  if (scan) params.set('scan', scan[1]);
  return '/pdf-viewer.html?' + params;
}
