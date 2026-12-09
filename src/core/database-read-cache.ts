import type Database from "better-sqlite3";

type Revision = { local: number; external: number };
const revisions = new WeakMap<
  Database.Database,
  Database.Statement<[], Revision>
>();

export function databaseRevision(db: Database.Database): Revision {
  let statement = revisions.get(db);
  if (!statement) {
    statement = db.prepare(
      "SELECT total_changes() AS local, data_version AS external FROM pragma_data_version",
    );
    revisions.set(db, statement);
  }
  return statement.get()!;
}

/** Reuse one synchronous database read until this connection or another one writes. */
export class DatabaseReadCache<K, V> {
  private last?: Revision & { key: K; value: V };

  constructor(private readonly db: Database.Database) {}

  get(key: K, read: () => V): V {
    // A value observed inside a transaction may subsequently be rolled back.
    if (this.db.inTransaction) return read();
    const { local, external } = databaseRevision(this.db);
    const last = this.last;
    if (
      last &&
      Object.is(last.key, key) &&
      last.local === local &&
      last.external === external
    )
      return last.value;
    const value = read();
    this.last = { key, local, external, value };
    return value;
  }
}
