// When and where the exams are: reads the lists that schools and calendars hand
// out, finds the course of this site each belongs to, and says how much time is
// left. Times are those of a clock in Beijing, "2026-12-30T08:00", wherever the
// reader is.
export const EXAMS_PREFERENCE = "exams";
export const MOST_EXAMS = 60;
const ZONE = "+08:00", HOUR = 3600000, DAY = 86400000;
const two = (value) => String(value).padStart(2, "0");
const tidy = (value) => String(value ?? "").normalize("NFKC").replace(/[\s\u200b]+/g, " ").trim();
const moment = (local) => Date.parse(local + ":00" + ZONE);
/** Date and time on a clock in Beijing. */
const clock = (time) => new Date(time + 8 * HOUR).toISOString().slice(0, 16);

// Times ----------------------------------------------------------------------
/** "2025年01月10日(08:00-09:50)", "2026-12-30 8:00~9:50", "12月30日 14:00" … as { start, end }, or null. */
export function readTime(text, now = Date.now()) {
  const line = tidy(text).replace(/[~～—–−至到]/g, "-");
  const day = /(?:(\d{4})\s*[年/.-]\s*)?(\d{1,2})\s*[月/.-]\s*(\d{1,2})\s*日?/.exec(line);
  if (!day) return null;
  const times = [...line.slice(day.index + day[0].length).matchAll(/(下午|晚上|晚|中午)?\s*(\d{1,2})\s*[:时点]\s*(\d{2})?/g)].map(([, part, hour, minute]) => {
    const late = part && Number(hour) < 12 && !(part === "中午" && Number(hour) > 10) ? 12 : 0;
    return [Number(hour) + late, Number(minute || 0), late];
  });
  if (!times.length) return null;
  // "下午2:00-4:00" says it only once.
  if (times[0][2] && times[1] && times[1][0] < 12) times[1][0] += 12;
  const [month, date] = [Number(day[2]), Number(day[3])];
  const at = (year, [hour, minute]) => `${year}-${two(month)}-${two(date)}T${two(hour)}:${two(minute)}`;
  let year = Number(day[1]) || Number(clock(now).slice(0, 4));
  // Without a year it is the one that lies ahead: January, seen from December.
  if (!day[1] && moment(at(year, times[0])) < now - 60 * DAY) year++;
  const start = at(year, times[0]), end = times[1] ? at(year, times[1]) : "";
  if (!valid(start) || (end && (!valid(end) || end <= start))) return null;
  return { start, end };
}
export function valid(local) {
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(local) && Number.isFinite(moment(local)) && clock(moment(local)) === local;
}

// Lists ----------------------------------------------------------------------
const HEADS = {
  course: /^(课程名称?|课程|科目|考试科目|考试课程|course(name)?|kcmc)$/i,
  time: /^(考试时间|时间|考试日期时间|time|kssj)$/i,
  date: /^(考试日期|日期|date)$/i,
  place: /^(教室名称|教室|考场|考试地点|地点|考试教室|考场名称|location|place|room|cdmc)$/i,
  campus: /^(校区|考试校区|所在校区|campus|cdxqmc)$/i,
  seat: /^(座位号?|座号|seat|zwh)$/i,
  group: /^(班级(名称?)?|教学班|考试班级|class)$/i,
};
/** A table with a line of headings in it. */
function fromTable(rows, now) {
  const at = rows.findIndex((row) => row.some((cell) => HEADS.course.test(tidy(cell).replace(/ /g, ""))) && row.some((cell) => /时间|日期|time|date|kssj/i.test(tidy(cell))));
  if (at < 0) return null;
  const column = {};
  rows[at].forEach((cell, i) => { for (const [name, heading] of Object.entries(HEADS)) if (heading.test(tidy(cell).replace(/ /g, "")) && column[name] === undefined) column[name] = i; });
  if (column.course === undefined || (column.time === undefined && column.date === undefined)) return null;
  return rows.slice(at + 1).filter((row) => row.some((cell) => tidy(cell))).map((row) => {
    const cell = (name) => column[name] === undefined ? "" : tidy(row[column[name]]);
    return entry({ name: cell("course"), when: cell("date") + " " + cell("time"), place: cell("place"), campus: cell("campus"), seat: cell("seat"), group: cell("group") }, now);
  });
}
function entry({ name, when, time, place = "", campus = "", seat = "", group = "" }, now) {
  // "仙林 教2-102", but not "仙林 仙林教2-102".
  const where = campus && !place.includes(campus) ? tidy(campus + " " + place) : place;
  return { name: tidy(name).slice(0, 80), place: where.slice(0, 80), seat: tidy(seat).slice(0, 20), group: tidy(group).slice(0, 80), said: tidy(when).slice(0, 80), ...(time || readTime(when, now) || { start: "", end: "" }) };
}
function fromCalendar(text, now) {
  const lines = text.replace(/\r?\n[ \t]/g, "").split(/\r?\n/), found = [];
  let event = null;
  const plain = (value) => value.replace(/\\n/gi, " ").replace(/\\([,;\\])/g, "$1");
  const stamp = (value, zone) => {
    const [, y, m, d, h, i] = /^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2}))?/.exec(value) || [];
    if (!y || h === undefined) return "";
    const local = `${y}-${m}-${d}T${h}:${i}`;
    // UTC, or some other place that says how far it is from there.
    return value.endsWith("Z") && !zone ? clock(Date.parse(local + ":00Z")) : local;
  };
  for (const line of lines) {
    const [, name, more, value] = /^([A-Z-]+)((?:;[^:]*)?):(.*)$/i.exec(line) || [];
    if (line === "BEGIN:VEVENT") event = {};
    else if (line === "END:VEVENT" && event) {
      if (event.start) found.push(entry({ name: event.summary, place: event.location, time: { start: event.start, end: event.end > event.start ? event.end : "" }, when: event.start }, now));
      event = null;
    } else if (event && name) {
      const key = name.toUpperCase();
      if (key === "SUMMARY") event.summary = plain(value).replace(/[（(【[]?(期末|期中)?考试[）)】\]]?\s*[:：-]?\s*/g, "").trim() || plain(value);
      if (key === "LOCATION") event.location = plain(value);
      if (key === "DTSTART") event.start = stamp(value, /TZID/i.test(more) && !value.endsWith("Z"));
      if (key === "DTEND") event.end = stamp(value, /TZID/i.test(more) && !value.endsWith("Z"));
    }
  }
  return found;
}
/** Lines with tabs or commas, quoted or not. */
export function cells(text) {
  const mark = (text.match(/\t/g) || []).length >= (text.match(/[,，]/g) || []).length ? "\t" : ",", rows = [[]];
  let value = "", quoted = false;
  const close = () => { rows.at(-1).push(value); value = ""; };
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) { if (c === '"' && text[i + 1] === '"') { value += c; i++; } else if (c === '"') quoted = false; else value += c; }
    else if (c === '"' && !value) quoted = true;
    else if (c === mark) close();
    else if (c === "\n") { close(); rows.push([]); }
    else if (c !== "\r") value += c;
  }
  close();
  return rows;
}
/** One exam to a line, in no particular order: 物理光学 2026-12-30 08:00-09:50 教2-102 */
function fromLines(text, now) {
  return text.split(/\r?\n/).map(tidy).filter(Boolean).map((line) => {
    const time = /(?:\d{4}\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?[^\d]{0,12}\d{1,2}\s*[:时点]\s*(?:\d{2})?(?:\s*分)?\s*(?:[-~～—–至到]+\s*(?:下午|晚上)?\s*\d{1,2}\s*[:时点]\s*(?:\d{2})?)?\s*[)）]?/.exec(line);
    if (!time) return entry({ name: line, when: "" }, now);
    const [before, after] = [line.slice(0, time.index), line.slice(time.index + time[0].length)].map((part) => part.replace(/^[\s,，;；:：|·-]+|[\s,，;；:：|·(（-]+$/g, ""));
    const [name, ...rest] = before ? [before, after] : after.split(/[\s,，;；|·]+/);
    const place = rest.join(" "), seat = /座位?号?\s*[:：]?\s*(\d{1,3})/.exec(place);
    return entry({ name, when: time[0], place: seat ? tidy(place.replace(seat[0], "")).replace(/[,，;；|·]\s*$/, "") : place, seat: seat?.[1] || "" }, now);
  });
}
/** What the njupt command line tool, or a backup of this list, says. */
function fromJSON(value, now) {
  const list = Array.isArray(value) ? value : value?.exams || value?.data?.exams || value?.items;
  if (!Array.isArray(list)) return null;
  return list.filter((row) => row && typeof row === "object").map((row) => entry({
    name: row.course || row.name || row.kcmc, when: row.time || row.kssj || row.start || "", place: tidy(row.location || row.place || row.cdmc),
    campus: tidy(row.campus || row.cdxqmc), seat: row.seat || row.zwh || "", ...(valid(row.start) ? { time: { start: row.start, end: valid(row.end) ? row.end : "" } } : {}),
  }, now));
}
/** The exams in a text of any of these kinds. Those whose time could not be read have no `start`. */
export function readExams(text, now = Date.now()) {
  text = String(text || "").replace(/^\ufeff/, "").trim();
  if (!text) return [];
  let rows = null;
  if (/^[[{]/.test(text)) try { rows = fromJSON(JSON.parse(text), now); } catch {}
  if (!rows && /BEGIN:VCALENDAR/i.test(text)) rows = fromCalendar(text, now);
  rows ||= fromTable(cells(text), now) || fromLines(text, now);
  return finish(rows);
}
export const readRows = (rows, now = Date.now()) => finish(fromTable(rows, now) || fromLines(rows.map((row) => row.map(tidy).filter(Boolean).join(" ")).join("\n"), now));
function finish(rows) {
  const seen = new Set();
  return rows.filter((row) => {
    const key = [row.name, row.start, row.place, row.seat, row.group].join("|");
    if (!row.name || seen.has(key)) return false;
    return seen.add(key);
  }).slice(0, 5000); // a whole school has some 1200 in one list
}

// Files ----------------------------------------------------------------------
/** What a file holds: a table for a workbook, and a text for all else. Excel in China writes GB 18030. */
export async function readFile(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  if (bytes[0] === 0x50 && bytes[1] === 0x4b) return { rows: await workbook(bytes) };
  if (bytes[0] === 0xd0 && bytes[1] === 0xcf) throw new Error("这是旧版 .xls 文件，请在 Excel 或 WPS 里另存为 .xlsx 或 .csv 再导入");
  if (bytes[0] === 0x25 && bytes[1] === 0x50) throw new Error("暂时读不了 PDF，请复制里面的表格粘贴进来");
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return { text: new TextDecoder("utf-16le").decode(bytes) };
  try { return { text: new TextDecoder("utf-8", { fatal: true }).decode(bytes) }; } catch { return { text: new TextDecoder("gb18030").decode(bytes) }; }
}
/** The first sheet of an .xlsx that has something in it, as rows of texts. */
export async function workbook(bytes) {
  const files = unpack(bytes), read = async (name) => files.has(name) ? new TextDecoder().decode(await files.get(name)()) : "";
  const words = (xml) => [...xml.matchAll(/<(?:\w+:)?t(?:\s[^>]*)?>([^<]*)<\/(?:\w+:)?t>/g)].map(([, text]) => plainXML(text)).join("");
  const strings = [...(await read("xl/sharedStrings.xml")).matchAll(/<(?:\w+:)?si>([\s\S]*?)<\/(?:\w+:)?si>|<(?:\w+:)?si\s*\/>/g)].map(([, body = ""]) => words(body.replace(/<(?:\w+:)?rPh[\s\S]*?<\/(?:\w+:)?rPh>/g, "")));
  for (const name of [...files.keys()].filter((name) => /^xl\/worksheets\/[^/]+\.xml$/.test(name)).sort()) {
    const rows = [...(await read(name)).matchAll(/<(?:\w+:)?row[\s>][\s\S]*?<\/(?:\w+:)?row>/g)].map(([row]) => {
      const out = [];
      for (const [, attributes, body = ""] of row.matchAll(/<(?:\w+:)?c((?:\s[^>]*?)?)(?:\/>|>([\s\S]*?)<\/(?:\w+:)?c>)/g)) {
        const letters = /\sr="([A-Z]+)\d+"/.exec(attributes)?.[1], kind = /\st="(\w+)"/.exec(attributes)?.[1], raw = /<(?:\w+:)?v>([^<]*)</.exec(body)?.[1];
        const at = letters ? [...letters].reduce((sum, letter) => sum * 26 + letter.charCodeAt(0) - 64, 0) - 1 : out.length;
        if (at < 200) out[at] = kind === "s" ? strings[Number(raw)] || "" : kind === "inlineStr" ? words(body) : serial(plainXML(raw || ""));
      }
      return Array.from(out, (cell) => cell ?? "");
    });
    if (rows.some((row) => row.some(Boolean))) return rows;
  }
  throw new Error("这个表格里没有内容");
}
const plainXML = (text) => text.replace(/&#x([0-9a-f]+);/gi, (_, code) => String.fromCodePoint(parseInt(code, 16))).replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code))).replace(/&(lt|gt|quot|apos|amp);/g, (_, name) => ({ lt: "<", gt: ">", quot: '"', apos: "'", amp: "&" })[name]);
/** Excel keeps a date as the number of days since 1900. */
function serial(value) {
  const days = Number(value);
  if (!/^\d{5}(\.\d+)?$/.test(value) || days < 43000 || days > 60000) return value;
  const time = new Date(Math.round((days - 25569) * 1440) * 60000).toISOString();
  return value.includes(".") ? time.slice(0, 16).replace("T", " ") : time.slice(0, 10);
}
/** The files in a zip archive: each is unpacked when it is asked for. */
function unpack(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength), files = new Map();
  let end = bytes.length - 22;
  while (end >= 0 && view.getUint32(end, true) !== 0x06054b50) end--;
  if (end < 0) throw new Error("文件不完整，打不开");
  let at = view.getUint32(end + 16, true);
  for (let i = view.getUint16(end + 10, true); i-- && at + 46 <= bytes.length && view.getUint32(at, true) === 0x02014b50;) {
    const method = view.getUint16(at + 10, true), size = view.getUint32(at + 20, true), full = view.getUint32(at + 24, true), from = view.getUint32(at + 42, true);
    const [name, extra, comment] = [28, 30, 32].map((offset) => view.getUint16(at + offset, true));
    files.set(new TextDecoder().decode(bytes.subarray(at + 46, at + 46 + name)), async () => {
      if (full > 20 * 1024 * 1024) throw new Error("表格太大了");
      const start = from + 30 + view.getUint16(from + 26, true) + view.getUint16(from + 28, true), packed = bytes.subarray(start, start + size);
      if (!method) return packed;
      return new Uint8Array(await new Response(new Blob([packed]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer());
    });
    at += 46 + name + extra + comment;
  }
  return files;
}

// Courses --------------------------------------------------------------------
const bare = (name) => tidy(name).toLowerCase().replace(/[\s《》"'“”·:：,，_-]/g, "");
const short = (name) => bare(name).replace(/[([【][^)\]】]*[)\]】]/g, "");
/** The course of this site an exam belongs to, or "" when it is none or could be several. */
export function matchCourse(name, courses) {
  for (const by of [bare, short]) {
    const same = courses.filter((course) => by(course) === by(name) && by(name));
    if (same.length === 1) return same[0];
    if (same.length) return "";
  }
  // "通信原理" for "通信原理 C", "微机原理与接口技术" for "微型计算机原理与接口技术".
  const letters = short(name), near = courses.filter((course) => {
    const other = short(course), [less, more] = letters.length < other.length ? [letters, other] : [other, letters];
    if (less.length < 4) return false;
    // Only a letter or a number more: 物理光学实验 is another course than 物理光学.
    if (more.startsWith(less)) return /^[a-z0-9]{1,2}$/.test(more.slice(less.length));
    let i = 0;
    for (const letter of more) if (letter === less[i]) i++;
    return i === less.length && less[0] === more[0] && less.at(-1) === more.at(-1) && less.length / more.length >= .7;
  });
  return near.length === 1 ? near[0] : "";
}

const alike = (name, course) => bare(name) === bare(course) ? 2 : short(name) === short(course) ? 1 : 0;
/** What was read, ready to choose from. The rooms of one exam stand together, and
    ticked is what is surely the reader's: the list may be that of a whole school. */
export function arrange(exams, courses, group = "", now = Date.now()) {
  const rows = new Map();
  for (const exam of exams.filter(({ start }) => start)) {
    const key = [exam.name, exam.start, exam.end, exam.group, exam.seat].join("|");
    if (!rows.has(key)) rows.set(key, { exam, course: matchCourse(exam.name, courses), rooms: [], on: false });
    if (exam.place && !rows.get(key).rooms.includes(exam.place)) rows.get(key).rooms.push(exam.place);
  }
  const all = [...rows.values()].map((row) => row.rooms.length > 1 ? { ...row, exam: { ...row.exam, place: "" } } : row);
  const school = all.length > MOST_EXAMS;
  for (const course of courses) {
    const same = all.filter((row) => row.course === course), best = Math.max(...same.map(({ exam }) => alike(exam.name, course)));
    const own = same.filter(({ exam }) => group && exam.group.toUpperCase().includes(group)), left = (row) => !over(row.exam, now);
    // A whole school has other courses with nearly the same name.
    const mine = (own.length ? own : same.filter(({ exam }) => alike(exam.name, course) === best && (best || !school))).filter(left);
    // Several of one course: in a list of one's own all of them, else only the reader can tell.
    if (mine.length === 1 || !school && !mine.some(({ exam }) => exam.group)) for (const row of mine) row.on = true;
  }
  return all.sort((a, b) => Number(Boolean(b.course)) - Number(Boolean(a.course)) || (a.exam.start < b.exam.start ? -1 : a.exam.start > b.exam.start ? 1 : 0));
}

// The school's own list ------------------------------------------------------
/** A student number ends with the class and the number in it: A00000307 is 07 of class 03. */
export const classOf = (username) => /^[A-Z]\d{8}$/i.test(username || "") ? username.slice(0, -2).toUpperCase() : "";
/** What the school has set (exams-official.js) for a reader of this class, as far as
    the reader has not entered it, and has not said that it is not for them. */
export function scheduled(official, group, { items = [], skip = [] } = {}, now = Date.now()) {
  return official.exams.filter((exam) => !over(exam, now) && !skip.includes(exam.course) && !items.some((item) => item.course === exam.course && !over(item, now)))
    .map(({ course, name, start, end, rooms, classes }) => ({ name, course, start, end, place: classes[group] || "", seat: "", rooms }));
}

// What is kept ---------------------------------------------------------------
/** The list as it is kept with the account; the server checks it with this, too. */
export function normalizeExams(value) {
  if (!Array.isArray(value?.items) || value.items.length > MOST_EXAMS) throw Error("invalid");
  if (value.skip !== undefined && !(Array.isArray(value.skip) && value.skip.length <= MOST_EXAMS && value.skip.every((course) => typeof course === "string"))) throw Error("invalid");
  const text = (word, most) => typeof word === "string" ? tidy(word).slice(0, most) : "";
  // Courses of the school's list that are not for this reader.
  const skip = [...new Set((value.skip || []).map((course) => course.trim().slice(0, 80)).filter(Boolean))];
  return { ...(skip.length ? { skip } : {}), items: value.items.map((item) => {
    const name = text(item?.name, 80), start = String(item?.start || ""), end = String(item?.end || "");
    if (!name || !valid(start) || (end && (!valid(end) || end <= start))) throw Error("invalid");
    // The course as this site writes it, to the letter: 光电子器件（全英文） with its own brackets.
    return { name, course: typeof item.course === "string" ? item.course.trim().slice(0, 80) : "", start, end, place: text(item.place, 80), seat: text(item.seat, 20) };
  }).sort((a, b) => a.start < b.start ? -1 : a.start > b.start ? 1 : 0) };
}
/** New ones join the list; those of the same name that are still to come make room for them. */
export function mergeExams(old, added, now = Date.now()) {
  const names = new Set(added.map(({ name }) => bare(name)));
  return normalizeExams({ items: [...old.filter((item) => !names.has(bare(item.name)) || over(item, now)), ...added] }).items;
}

// What is said ---------------------------------------------------------------
const ending = (exam) => moment(exam.end || exam.start) + (exam.end ? 0 : 2 * HOUR);
/** Whether it is over; one that does not say when it ends is given two hours. */
export const over = (exam, now = Date.now()) => ending(exam) <= now;
/** The next exam of a course, or of all of them. */
export function nextExam(items, course = "", now = Date.now()) {
  return items.filter((item) => (!course || item.course === course) && !over(item, now)).sort((a, b) => moment(a.start) - moment(b.start))[0] || null;
}
/** "12 月 30 日（周三）08:00–09:50", with the year only when it is far off. */
export function whenText({ start, end }, now = Date.now()) {
  const [date, time] = start.split("T"), [year, month, day] = date.split("-").map(Number);
  const days = Math.round((Date.parse(date + "T00:00Z") - Date.parse(clock(now).slice(0, 10) + "T00:00Z")) / DAY);
  const near = ["今天", "明天", "后天"][days] || "周" + "日一二三四五六"[new Date(date + "T00:00Z").getUTCDay()];
  return `${Math.abs(days) < 200 ? "" : year + " 年 "}${month} 月 ${day} 日（${near}）${time}${end ? "–" + (end.slice(0, 10) === date ? end.slice(11) : end.slice(5).replace("T", " ")) : ""}`;
}
/** "还有 5 天 3 小时", by the minute only on the last day. */
export function leftText(exam, now = Date.now()) {
  const left = moment(exam.start) - now;
  if (left <= 0) return exam.end ? `正在考试，${exam.end.slice(11)} 结束` : "已经开始";
  const minutes = Math.ceil(left / 60000), days = Math.floor(minutes / 1440), hours = Math.floor(minutes % 1440 / 60);
  if (days) return `还有 ${days} 天${hours ? ` ${hours} 小时` : ""}`;
  return "还有 " + [hours && hours + " 小时", minutes % 60 && minutes % 60 + " 分钟"].filter(Boolean).join(" ");
}
/** In how many milliseconds these words change. */
export function nextChange(exam, now = Date.now()) {
  const left = moment(exam.start) - now, midnight = DAY - (now + 8 * HOUR) % DAY; // then tomorrow is today
  if (left <= 0) return Math.max(1000, Math.min(ending(exam) - now, midnight));
  const minutes = Math.ceil(left / 60000), then = minutes < 1440 ? minutes - 1 : Math.floor(minutes / 60) * 60 - 1;
  return Math.min(left - then * 60000, midnight);
}
