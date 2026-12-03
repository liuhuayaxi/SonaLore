import { readFileSync, readdirSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';

const execute = Symbol('run statement synchronously');
const binding = value => value == null ? null : typeof value === 'boolean' ? Number(value)
  : value instanceof ArrayBuffer ? new Uint8Array(value) : value;
const rowValue = row => row && Object.fromEntries(Object.entries(row).map(([key, value]) => [
  key, value instanceof Uint8Array ? value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength) : value,
]));

export function sqlite(path, migrations = new URL('../analytics/migrations/', import.meta.url)) {
  const db = new DatabaseSync(path);
  db.exec('PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON');
  const transaction = operation => {
    db.exec('BEGIN IMMEDIATE');
    try {
      const result = operation();
      db.exec('COMMIT');
      return result;
    } catch (error) {
      db.exec('ROLLBACK');
      throw error;
    }
  };
  db.exec('CREATE TABLE IF NOT EXISTS local_migrations(name TEXT PRIMARY KEY)');
  transaction(() => {
    const recorded = db.prepare('SELECT 1 FROM local_migrations WHERE name=?');
    const mark = db.prepare('INSERT INTO local_migrations(name) VALUES (?)');
    for (const name of readdirSync(migrations).sort()) {
      if (!name.endsWith('.sql') || recorded.get(name)) continue;
      db.exec(readFileSync(new URL(name, migrations), 'utf8'));
      mark.run(name);
    }
  });

  function prepare(sql) {
    const stmt = db.prepare(sql);
    function withBindings(args) {
      const run = () => {
        const { changes, lastInsertRowid } = stmt.run(...args);
        return { success: true, results: [], meta: { changes: Number(changes), last_row_id: Number(lastInsertRowid) } };
      };
      return {
        bind: (...values) => withBindings(values.map(binding)),
        async first(column) {
          const row = rowValue(stmt.get(...args));
          return (column === undefined ? row : row?.[column]) ?? null;
        },
        all: async () => ({ results: stmt.all(...args).map(rowValue) }),
        run: async () => run(),
        [execute]: run,
      };
    }
    return withBindings([]);
  }
  return { prepare, batch: async statements => transaction(() => statements.map(stmt => stmt[execute]())), close: () => db.close() };
}
