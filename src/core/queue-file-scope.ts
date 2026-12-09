import { directoryPath } from "../directory-path.js";
import type { Catalog } from "./catalog.js";

/** Scope predicates shared by local catalogue-backed source queues. */
export function queueFileScope(
  catalog: Catalog,
  scope: { rootId: string; relativePath: string; recursive: boolean },
) {
  catalog.getRoot(scope.rootId);
  const directory = directoryPath(scope.relativePath);
  const normalized = "replace(f.relative_path,char(92),'/')";
  let where = "f.root_id=@root AND f.missing=0";
  const bindings: Record<string, string> = { root: scope.rootId };
  if (directory) {
    bindings.prefix = directory + "/";
    where += " AND substr(" + normalized + ",1,length(@prefix))=@prefix";
  }
  if (!scope.recursive) {
    const start = directory ? "length(@prefix)+1" : "1";
    where += " AND instr(substr(" + normalized + "," + start + "),'/')=0";
  }
  return { where, bindings };
}
