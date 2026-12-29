export function homeworkUrl(course, assignment = '', questionId = '', section = 'homework') {
  const params = new URLSearchParams();
  if (course) params.set('course', course);
  params.set('view', section);
  if (assignment) params.set('assignment', assignment);
  return '/?' + params + (questionId ? '#' + homeworkAnchor(questionId) : '');
}

export const homeworkAnchor = questionId => 'question-' + questionId;

/** The page of an exam paper that a question comes from: the original lies here, the browser opens it. */
export const paperUrl = ({sha256, page}) => `/past-papers/originals/${sha256}.pdf#page=${page}`;
