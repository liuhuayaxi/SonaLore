const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/smartclass.js'), 'utf8')
  .replace(/\r\n/g, '\n')
  .replace(/\ncheckSession\(\);\nscheduledRefresh\(\);\s*$/, `
globalThis.selection = {loadLessons, renderLessons, renderCourseState, checkSession, refresh, loadProviders, resolveProviderUrl,
  groups(value) { currentGroups = value; renderLessons(); },
  ids() { return [...selectedLessonIds]; }};`);

class Element {
  constructor(tag = 'div') {
    this.tag = tag; this.children = []; this.dataset = {}; this.style = {};
    this.value = ''; this.checked = false; this.disabled = false; this.className = '';
  }
  set textContent(value) { this.text = value; this.children = []; }
  get textContent() { return this.text || ''; }
  replaceChildren(...children) { this.text = ''; this.children = children; }
  append(...children) { this.children.push(...children); }
  add(child) { this.append(child); }
  addEventListener(event, callback) { this[event] = callback; }
  querySelectorAll(selector) {
    const matches = node => selector.startsWith('.')
      ? node.className.split(' ').includes(selector.slice(1)) : node.tag === selector;
    return this.children.flatMap(child => [
      ...(matches(child) ? [child] : []), ...child.querySelectorAll(selector),
    ]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

const group = (id, single = false) => ({id, course_name: '测试课程', date: '2026-10-14',
  start: '2026-10-14 08:00', stop: '2026-10-14 09:35', duration: 5640,
  periods: single ? [1] : [1, 2], videos: (single ? [1] : [1, 2]).map(n => ({NewID: `${id}-${n}`}))});
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
};

function environment(groups = [group('a'), group('b')]) {
  const elements = new Map(), requests = [];
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const status = () => ({state: 'running', courses: [
    {key: 'course-a', CourseName: '课程 A', TeacherName: '教师', VideoTotal: 4},
    {key: 'course-b', CourseName: '课程 B', TeacherName: '教师', VideoTotal: 2},
  ], course_revision: null, options: {}, imports: [], lesson_course: element('courses').value});
  const env = {element, requests, lessonResponse: async () => ({groups}),
    importResponse: async () => ({added: ['a']}), status};
  const context = {URL, URLSearchParams, Date, Event, clearTimeout() {},
    Option: function(text, value) { const node = new Element('option'); node.textContent = text; node.value = value; return node; },
    location: {origin: 'http://127.0.0.1:8765', search: ''},
    document: {getElementById: element, createElement: tag => new Element(tag), addEventListener() {}},
    window: {addEventListener() {}, dispatchEvent() {}, clearTimeout() {},
      setTimeout(callback, delay) { env.timer = {callback, delay}; return 1; }},
    async fetch(url, init) {
      requests.push({url, body: init?.body ? JSON.parse(init.body) : null});
      const data = url.startsWith('/api/lessons?') ? await env.lessonResponse(url)
        : url === '/api/resolve-url' ? env.resolved
        : url === '/api/import' ? await env.importResponse()
        : url === '/api/providers' ? env.providers
        : url.startsWith('/api/status') ? env.status() : {saved: true};
      return {ok: true, json: async () => data};
    },
  };
  vm.createContext(context); vm.runInContext(source, context);
  env.api = context.selection;
  element('courses').value = 'course-a';
  env.api.groups(groups);
  env.input = id => element('lessons').querySelectorAll('input').find(input => input.value === id);
  env.choose = (id, checked = true) => { const input = env.input(id); input.checked = checked; input.onchange(); };
  env.ids = () => Array.from(env.api.ids());
  return env;
}

async function submitVideoSlides(resolved) {
  const env = environment([]);
  env.resolved = resolved;
  const status = env.status();
  env.status = () => ({...status, state:'idle', courses:[], active_account:'',
    options:{summary_provider:{}, vga_extract:true},
    providers:[{id:'bilibili', kind:'url_input'}]});
  await env.api.refresh();
  env.element('provider-url-input').value = resolved.groups[0].bvid;
  await env.api.resolveProviderUrl();
  env.choose(resolved.groups[0].id, false);
  const mode = env.element('import-mode-select');
  mode.value = 'slides_only';
  mode.change();
  await env.timer.callback();
  await env.element('import').onclick();
  return env;
}

module.exports = {environment, group, deferred, submitVideoSlides};

if (require.main === module) {
  // Pass the actual serialized POST bodies to the Python ASGI integration test.
  const resolved = JSON.parse(fs.readFileSync(0, 'utf8'));
  submitVideoSlides(resolved).then(env => {
    process.stdout.write(JSON.stringify(env.requests.filter(request => request.body)));
  });
}
