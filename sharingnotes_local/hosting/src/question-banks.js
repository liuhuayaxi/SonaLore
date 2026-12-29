// Homework and exam papers, as SonaLore publishes them: one catalog per bank and the
// files its questions name, kept in R2. A release of the site carries no questions, so
// it can neither lose nor bring back any. Every catalog that has been online is kept
// under history/, and files are never removed: an earlier state can always be read.
import {KEPT, RENEWED} from './published-data.js';
import {blobKey, legacyPdfKey} from './publish-keys.js';

const HASH = /^[a-f0-9]{64}$/, ID = /^[a-f0-9]{32}$/;
const FIGURE = /^figures\/([a-f0-9]{64})\.(png|jpg|webp)$/, SCAN = /^scans\/([a-f0-9]{32})-([1-9]\d{0,3})\.jpg$/;
const TYPES = {png:'image/png', jpg:'image/jpeg', webp:'image/webp'};
const BANKS = {'homework-bank':path => FIGURE.test(path), 'past-papers':path => FIGURE.test(path) || SCAN.test(path)};
const CATALOG_LIMIT = 8 * 1024 * 1024, FILE_LIMIT = 25 * 1024 * 1024;
export const BANK_ADDRESS = /^(homework-bank|past-papers)\/(.+)$/;

const at = (bank, name) => `banks/${bank}/${name}`;
const typeOf = path => TYPES[path.split('.').pop()];
class Invalid extends Error {}
const check = (ok, message) => { if (!ok) throw new Invalid(message); };
const reply = (value, status=200) => Response.json(value, {status, headers:{'Cache-Control':'no-store'}});
const hex = bytes => Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
const digest = async bytes => hex(await crypto.subtle.digest('SHA-256', bytes));

/** What readers get under /homework-bank/ and /past-papers/. Null when R2 has no such file. */
export async function serveBank(request, env, key) {
  const [, bank, path] = BANK_ADDRESS.exec(key) || [];
  if (!bank || !env.MEDIA || (path !== 'catalog.json' && !BANKS[bank](path))) return null;
  const catalog = path === 'catalog.json';
  const object = await env.MEDIA.get(at(bank, catalog ? path : 'files/' + path));
  if (!object) return null;
  const etag = `"${object.customMetadata?.sha256 || object.etag}"`;
  const headers = new Headers({ETag:etag, 'X-Content-Type-Options':'nosniff',
    'Content-Type':catalog ? 'application/json; charset=utf-8' : typeOf(path),
    // A figure is named after its content; a scan could be made anew, and only members see it.
    'Cache-Control':catalog ? 'private, max-age=0, must-revalidate' : SCAN.test(path) ? RENEWED : KEPT,
    ...(SCAN.test(path) ? {Vary:'Cookie'} : {})});
  const known = (request.headers.get('If-None-Match') || '').split(',').map(tag => tag.trim().replace(/^W\//, ''));
  if (known.includes(etag)) {
    await object.body?.cancel();
    return new Response(null, {status:304, headers});
  }
  if (request.method === 'HEAD') {
    await object.body?.cancel();
    return new Response(null, {headers});
  }
  return new Response(object.body, {headers});
}

async function listed(env, prefix) {
  const names = [];
  for (let cursor; ;) {
    const page = await env.MEDIA.list({prefix, cursor, include:['customMetadata']});
    names.push(...page.objects.map(object => ({name:object.key.slice(prefix.length), ...object.customMetadata})));
    if (!page.truncated) return names;
    cursor = page.cursor;
  }
}

function validate(bank, catalog) {
  const text = value => typeof value === 'string' && value.trim() !== '';
  check(catalog?.schemaVersion === 1 && Array.isArray(catalog.questions), 'Not a question catalog');
  const ids = new Set(), files = new Set(), originals = new Set();
  for (const row of catalog.questions) {
    const label = `${row?.chapter} ${row?.number}`;
    check(ID.test(row?.id) && !ids.has(row.id), 'Missing or repeated id: ' + label);
    ids.add(row.id);
    check(['course','chapter','number','statement','solution'].every(name => text(row[name])), 'Empty text: ' + label);
    check(Array.isArray(row.attachments), 'No attachments: ' + label);
    for (const asset of row.attachments) {
      check(FIGURE.test(asset?.path) && asset.type === typeOf(asset.path) && text(asset.name)
        && [undefined, 'statement', 'solution'].includes(asset.role), 'Invalid figure: ' + label);
      files.add(asset.path);
    }
    if (bank !== 'past-papers') continue;
    check(Number.isSafeInteger(row.position) && row.position > 0, 'No position: ' + label);
    if (!row.source) continue;
    const {file, page, printedPage, name, scan, sha256} = row.source;
    check(/^[a-f0-9]{32}\.pdf$/.test(file) && HASH.test(sha256) && text(name) && [page, printedPage].every(n => Number.isSafeInteger(n) && n > 0)
      && scan === `scans/${file.slice(0, -4)}-${page}.jpg`, 'Invalid source: ' + label);
    files.add(scan);
    originals.add(sha256);
  }
  return {files, originals};
}

async function putFile(request, env, bank, path) {
  check(BANKS[bank](path), 'Invalid file address');
  check(Number(request.headers.get('Content-Length') || 0) <= FILE_LIMIT, 'File too large');
  const bytes = new Uint8Array(await request.arrayBuffer());
  check(bytes.length > 0 && bytes.length <= FILE_LIMIT, 'File too large or empty');
  const starts = (...values) => values.every((value, index) => bytes[index] === value);
  const ascii = (from, to) => String.fromCharCode(...bytes.slice(from, to));
  check({png:() => starts(137, 80, 78, 71, 13, 10, 26, 10), jpg:() => starts(255, 216, 255), webp:() => ascii(0, 4) === 'RIFF' && ascii(8, 12) === 'WEBP'}[path.split('.').pop()](), 'Not the kind of image its name says');
  const sha256 = await digest(bytes), figure = FIGURE.exec(path);
  check(!figure || figure[1] === sha256, 'Content does not match the address');
  await env.MEDIA.put(at(bank, 'files/' + path), bytes, {httpMetadata:{contentType:typeOf(path)}, customMetadata:{sha256}});
  return reply({status:'accepted', path, sha256});
}

async function putCatalog(request, env, bank) {
  const bytes = new Uint8Array(await request.arrayBuffer());
  check(bytes.length <= CATALOG_LIMIT, 'Catalog too large');
  let catalog;
  try { catalog = JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(bytes)); } catch { throw new Invalid('Not JSON'); }
  const {files, originals} = validate(bank, catalog), sha256 = await digest(bytes);
  const current = await env.MEDIA.head(at(bank, 'catalog.json')), online = current?.customMetadata?.sha256 ?? null;
  const done = () => reply({status:'accepted', sha256, questions:catalog.questions.length});
  if (online === sha256) return done();
  const replaces = new URL(request.url).searchParams.get('replaces');
  check(replaces === 'none' || HASH.test(replaces || ''), '?replaces= names the catalog that this one takes the place of');
  const conflict = async () => reply({status:'conflict', sha256:(await env.MEDIA.head(at(bank, 'catalog.json')))?.customMetadata?.sha256 ?? null}, 409);
  if ((online ?? 'none') !== replaces) return conflict();
  const stored = new Set((await listed(env, at(bank, 'files/'))).map(file => file.name));
  const missing = [...files].filter(path => !stored.has(path));
  // The PDF of a paper, for "download the original". It comes as a blob, like courseware.
  for (const hash of originals)
    if (!await env.MEDIA.head(blobKey('pdf', hash)) && !await env.MEDIA.head(legacyPdfKey(hash))) missing.push(`originals/${hash}.pdf`);
  if (missing.length) return reply({status:'missing_files', missing}, 409);
  const publishedAt = new Date().toISOString();
  const about = {httpMetadata:{contentType:'application/json'}, customMetadata:{sha256, publishedAt, questions:String(catalog.questions.length)}};
  await env.MEDIA.put(at(bank, `history/${publishedAt.replace(/[-:]|\.\d+/g, '')}-${sha256}.json`), bytes, about);
  // Whoever was faster in the meantime is not overwritten.
  const saved = await env.MEDIA.put(at(bank, 'catalog.json'), bytes, {...about,
    onlyIf:new Headers(current ? {'If-Match':current.httpEtag} : {'If-None-Match':'*'})});
  return saved ? done() : conflict();
}

/** /api/publish/v1/banks/… for whoever holds the publish token; publish-api.js has checked it. */
export async function banksApi(request, env, address) {
  const [, bank, rest=''] = /^(homework-bank|past-papers)(?:\/(.+))?$/.exec(address) || [];
  if (!bank) return reply({status:'rejected', error:'Unknown bank'}, 404);
  const reading = request.method === 'GET', writing = request.method === 'PUT';
  try {
    if (!rest && reading) {
      const [head, files] = await Promise.all([env.MEDIA.head(at(bank, 'catalog.json')), listed(env, at(bank, 'files/'))]);
      const {sha256=null, publishedAt=null, questions=0} = head?.customMetadata || {};
      return reply({sha256, publishedAt, questions:Number(questions), files:Object.fromEntries(files.map(file => [file.name, file.sha256]))});
    }
    if (!rest && writing) return await putCatalog(request, env, bank);
    if (rest === 'catalog' && reading) {
      const object = await env.MEDIA.get(at(bank, 'catalog.json'));
      if (object) return new Response(object.body, {headers:{'Content-Type':'application/json', 'Cache-Control':'no-store'}});
    }
    if (rest.startsWith('files/') && writing) return await putFile(request, env, bank, rest.slice(6));
    if (rest === 'history' && reading) return reply({versions:(await listed(env, at(bank, 'history/'))).reverse()});
    const version = /^history\/([\w-]+\.json)$/.exec(rest);
    if (version && reading) {
      const object = await env.MEDIA.get(at(bank, 'history/' + version[1]));
      if (object) return new Response(object.body, {headers:{'Content-Type':'application/json', 'Cache-Control':'no-store'}});
    }
    return reply({status:'rejected', error:'Unknown address'}, 404);
  } catch (error) {
    if (error instanceof Invalid) return reply({status:'rejected', error:error.message}, 400);
    return reply({status:'rejected', error:'Storage failure'}, 500);
  }
}
